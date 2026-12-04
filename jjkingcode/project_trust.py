"""Operator approvals for project extensions. Discovery never executes code."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_STAT_CACHE_LOCK = threading.Lock()
_STAT_CACHE_MAX = 64

_CONFIG_LIMIT = 1024 * 1024
_PLUGIN_BYTES = 16 * 1024 * 1024
_PLUGIN_ENTRIES = 2048
_NAME = re.compile(r'[\w.-]{1,128}\Z')
_SHA256 = re.compile(r'[0-9a-f]{64}\Z')


def _valid_name(name) -> bool:
    return isinstance(name, str) and name not in {'.', '..'} and _NAME.fullmatch(name) is not None


def workspace_root(start: Path | None = None) -> Path:
    """Prefer the nearest Git root. Plain directories use the nearest project marker."""
    start = (start or Path.cwd()).expanduser().resolve(strict=True)
    if not start.is_dir():
        raise ValueError('Workspace must be a directory')
    fallback = None
    home = Path.home().resolve()
    for parent in (start, *start.parents):
        if (parent / '.git').exists():
            return parent
        if fallback is None and ((parent / '.mcp.json').is_file() or
                                 (parent != home and (parent / '.jjkingcode' / 'plugins.json').is_file())):
            fallback = parent
    return fallback or start


def confined_path(root: Path, path: Path) -> Path:
    """Require a lexical child of root without symlink components, even if missing."""
    target = path if path.is_absolute() else root / path
    relative = target.relative_to(root)
    if not relative.parts or '..' in relative.parts:
        raise ValueError('Path must be inside the workspace')
    current = root
    for component in relative.parts:
        current = current / component
        if current.is_symlink():
            raise ValueError('Project extension paths cannot be symlinks')
    return target


def _read_regular(path: Path, limit: int, *, private=False) -> tuple[bytes, int]:
    if path.is_symlink():
        raise ValueError('Symlinks are not allowed')
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
             | getattr(os, 'O_BINARY', 0))
    with os.fdopen(os.open(path, flags), 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('Not a bounded regular file')
        if private and os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError('Approval must be owned by the local user and private')
        data = source.read(limit + 1)
        after = os.fstat(source.fileno())
        if len(data) > limit or (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('File changed or exceeded its size limit')
        return data, stat.S_IMODE(info.st_mode)


def _records(root: Path, path: Path, key: str) -> dict:
    try:
        raw, _ = _read_regular(confined_path(root, path), _CONFIG_LIMIT)
        data = json.loads(raw)
        records = data.get(key, {}) if isinstance(data, dict) else {}
        if not isinstance(records, dict):
            return {}
        return {name: record for name, record in records.items()
                if _valid_name(name) and isinstance(record, dict)}
    except (OSError, ValueError, UnicodeError):
        return {}


def project_mcp_records(root: Path) -> dict:
    return _records(root, Path('.mcp.json'), 'mcpServers')


def project_plugin_records(root: Path) -> dict:
    if root == Path.home().resolve():
        return {}  # ~/.jjkingcode/plugins.json is the user registry
    return _records(root, Path('.jjkingcode/plugins.json'), 'plugins')


def plugin_directory(root: Path, record: dict) -> Path:
    directory = confined_path(root, Path(record['install_dir']))
    if not directory.relative_to(root / '.jjkingcode' / 'plugins').parts:
        raise ValueError('Plugin must have an installation subdirectory')
    return directory


def _digest(*values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class Approval:
    root: Path
    kind: str
    name: str
    fingerprint: str

    @property
    def key(self) -> str:
        return _digest(str(self.root), self.kind, self.name)

    def approved(self) -> bool:
        return _approved_digest(self.root, self.kind, self.name) == self.fingerprint

    def current(self) -> bool:
        """Revalidate long-lived registrations before they make another call."""
        if not self.approved():
            return False
        try:
            if workspace_root() != self.root:
                return False
            if self.kind == 'mcp':
                record = project_mcp_records(self.root).get(self.name)
                current = mcp_approval(self.root, self.name, record) if record else None
                return self == current
            if _plugin_stat_unchanged(self):
                return True
            snapshot = plugin_snapshot(self.root, self.name, require_approval=True)
            return self == (snapshot.approval if snapshot is not None else None)
        except (OSError, TypeError, ValueError):
            return False


def mcp_approval(root: Path, name: str, record: dict) -> Approval:
    if not valid_mcp_record(record):
        raise ValueError('Malformed MCP server configuration')
    return Approval(root, 'mcp', name, _digest('mcp', name, record))


def valid_mcp_record(record: dict) -> bool:
    if not isinstance(record, dict):
        return False
    transport = record.get('type', 'stdio')
    if transport == 'stdio':
        command, args = record.get('command'), record.get('args', [])
        if not isinstance(command, str) or not command.strip() or not isinstance(args, list) or not all(
                isinstance(arg, str) for arg in args):
            return False
    elif transport in ('http', 'sse'):
        url = record.get('url')
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            return False
    else:
        return False
    for field in ('env', 'headers'):
        mapping = record.get(field, {})
        if not isinstance(mapping, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
            return False
    timeout = record.get('timeout', 30)
    return type(timeout) is int and timeout > 0 and type(record.get('disabled', False)) is bool


@dataclass(frozen=True)
class PluginSnapshot:
    approval: Approval
    files: tuple[tuple[str, bytes, int], ...]
    directories: tuple[str, ...]


def _raise_walk_error(error):
    raise error


def plugin_snapshot(root: Path, name: str, *, require_approval: bool) -> PluginSnapshot | None:
    record = project_plugin_records(root).get(name)
    if not record or record.get('enabled', True) is not True:
        return None
    expected = _approved_digest(root, 'plugin', name) if require_approval else None
    if require_approval and expected is None:
        return None  # unapproved metadata does not grant access to the plugin tree
    try:
        base = plugin_directory(root, record)
        if not base.is_dir():
            return None
        files, directories, manifest = [], [], []
        remaining = _PLUGIN_BYTES
        for folder, children, names in os.walk(base, followlinks=False, onerror=_raise_walk_error):
            current = Path(folder)
            if current == base and '.git' in children:
                children.remove('.git')  # VCS metadata is never loaded into the snapshot
            children.sort()
            if len(files) + len(directories) + len(children) + len(names) > _PLUGIN_ENTRIES:
                raise ValueError('Plugin has too many files')
            for child in children:
                directories.append(confined_path(root, current / child).relative_to(base).as_posix())
            for filename in sorted(names):
                if current == base and filename == '.git':
                    continue
                path = confined_path(root, current / filename)
                data, mode = _read_regular(path, remaining)
                relative = path.relative_to(base).as_posix()
                remaining -= len(data)
                files.append((relative, data, mode & 0o111))
                manifest.append((relative, hashlib.sha256(data).hexdigest(), mode & 0o111))
        fingerprint = _digest('plugin', name, base.relative_to(root).as_posix(), record, manifest, directories)
        if require_approval and fingerprint != expected:
            return None
        approval = Approval(root, 'plugin', name, fingerprint)
        if require_approval and os.name == 'posix':
            _record_plugin_stat_cache(approval, root, base)
        return PluginSnapshot(approval, tuple(files), tuple(directories))
    except (KeyError, OSError, TypeError, ValueError):
        return None


@dataclass(frozen=True)
class _PluginStatSnapshot:
    captured_ns: int
    max_ctime_ns: int
    config_path: Path
    config_stat: tuple[int, ...]
    dir_entries: tuple[tuple[Path, tuple[int, ...], tuple[str, ...]], ...]
    file_stats: tuple[tuple[Path, tuple[int, ...]], ...]


_PLUGIN_STAT_CACHE: dict[Approval, _PluginStatSnapshot] = {}


def _stat_key(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _record_plugin_stat_cache(approval: Approval, root: Path, base: Path) -> None:
    try:
        cfg_path = root / '.jjkingcode' / 'plugins.json'
        cfg_info = os.lstat(cfg_path)
        cfg_stat = _stat_key(cfg_info)
        max_ctime = cfg_info.st_ctime_ns
        dir_entries: list[tuple[Path, tuple[int, ...], tuple[str, ...]]] = []
        file_stats: list[tuple[Path, tuple[int, ...]]] = []
        for folder, children, names in os.walk(base, followlinks=False, onerror=_raise_walk_error):
            current = Path(folder)
            if current == base and '.git' in children:
                children.remove('.git')
            cur_info = os.lstat(current)
            max_ctime = max(max_ctime, cur_info.st_ctime_ns)
            dir_entries.append((current, _stat_key(cur_info), tuple(sorted([*children, *names]))))
            for filename in names:
                if current == base and filename == '.git':
                    continue
                fpath = current / filename
                st = os.lstat(fpath)
                if not stat.S_ISREG(st.st_mode):
                    return
                max_ctime = max(max_ctime, st.st_ctime_ns)
                file_stats.append((fpath, _stat_key(st)))
        entry = _PluginStatSnapshot(
            captured_ns=time.time_ns(),
            max_ctime_ns=max_ctime,
            config_path=cfg_path,
            config_stat=cfg_stat,
            dir_entries=tuple(dir_entries),
            file_stats=tuple(file_stats),
        )
        with _STAT_CACHE_LOCK:
            _PLUGIN_STAT_CACHE.pop(approval, None)
            _PLUGIN_STAT_CACHE[approval] = entry
            if len(_PLUGIN_STAT_CACHE) > _STAT_CACHE_MAX:
                _PLUGIN_STAT_CACHE.pop(next(iter(_PLUGIN_STAT_CACHE)))
    except OSError:
        pass


def _plugin_stat_unchanged(approval: Approval) -> bool:
    if os.name != 'posix':
        return False
    with _STAT_CACHE_LOCK:
        cached = _PLUGIN_STAT_CACHE.get(approval)
    if cached is None:
        return False
    # Require >= 1s elapsed since the latest file/dir ctime (and clean gap before capture)
    # to defeat same-jiffy / utime races without livelocking on repeated <1s reads.
    now_ns = time.time_ns()
    if now_ns - cached.max_ctime_ns < 1_000_000_000:
        return False
    cutoff_ns = max(cached.captured_ns - 100_000_000, cached.max_ctime_ns + 1)
    try:
        cfg_st = os.lstat(cached.config_path)
        if _stat_key(cfg_st) != cached.config_stat or (
            cfg_st.st_ctime_ns > cached.max_ctime_ns and cfg_st.st_ctime_ns >= now_ns - 100_000_000
        ) or cfg_st.st_ctime_ns >= cutoff_ns and cached.max_ctime_ns >= cached.captured_ns - 100_000_000:
            return False
        for dpath, dstat, expected_names in cached.dir_entries:
            cur_st = os.lstat(dpath)
            if not stat.S_ISDIR(cur_st.st_mode) or _stat_key(cur_st) != dstat or cur_st.st_ctime_ns > cached.max_ctime_ns:
                return False
            names = tuple(sorted(
                entry.name for entry in os.scandir(dpath)
                if not (dpath == cached.dir_entries[0][0] and entry.name == '.git')
            ))
            if names != expected_names:
                return False
        for fpath, fstat in cached.file_stats:
            cur_st = os.lstat(fpath)
            if not stat.S_ISREG(cur_st.st_mode) or _stat_key(cur_st) != fstat or cur_st.st_ctime_ns > cached.max_ctime_ns:
                return False
        return True
    except OSError:
        with _STAT_CACHE_LOCK:
            _PLUGIN_STAT_CACHE.pop(approval, None)
        return False


def _trust_dir() -> Path:
    return Path.home() / '.jjkingcode' / 'project-trust'


def _approval_file(root, kind, name) -> Path:
    directory = _trust_dir()
    if directory.is_symlink():
        raise ValueError('Approval directory may not be a symlink')
    if directory.exists() and os.name == 'posix':
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('Approval directory must be private (0700)')
    return directory / (_digest(str(root), kind, name) + '.sha256')


def _approved_digest(root, kind, name) -> str | None:
    try:
        raw, _ = _read_regular(_approval_file(root, kind, name), 65, private=True)
        value = raw.decode('ascii').strip()
        return value if _SHA256.fullmatch(value) else None
    except (OSError, UnicodeError, ValueError):
        return None


def _record_approval(approval: Approval) -> None:
    path = _approval_file(approval.root, approval.kind, approval.name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(prefix='.approval-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(approval.fingerprint + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _preview(root, kind, name) -> Approval | None:
    if kind == 'plugin':
        snapshot = plugin_snapshot(root, name, require_approval=False)
        return snapshot.approval if snapshot else None
    raw = project_mcp_records(root).get(name)
    if valid_mcp_record(raw) and not raw.get('disabled'):
        return mcp_approval(root, name, raw)
    return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Inspect and approve local workspace extension versions.')
    parser.add_argument('--workspace', type=Path, default=None)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('status', help='Print fingerprints only; never import or connect')
    for action in ('approve', 'revoke'):
        command = actions.add_parser(action)
        command.add_argument('kind', choices=('mcp', 'plugin'))
        command.add_argument('name')
        if action == 'approve':
            command.add_argument('fingerprint')
    args = parser.parse_args(argv)
    try:
        root = workspace_root(args.workspace)
        print(f'Workspace: {root}')
        if args.action == 'status':
            for kind, records in (('mcp', project_mcp_records(root)), ('plugin', project_plugin_records(root))):
                for name in sorted(records):
                    candidate = _preview(root, kind, name)
                    if candidate:
                        state = 'approved' if candidate.approved() else 'pending'
                        print(f'{kind} {name} [{state}] {candidate.fingerprint}')
                    else:
                        print(f'{kind} {name} [blocked: disabled, invalid or outside workspace]')
            return 0
        if not sys.stdin.isatty() or not _valid_name(args.name):
            raise ValueError('A local interactive terminal and a valid name are required')
        if args.action == 'approve':
            candidate = _preview(root, args.kind, args.name)
            if not candidate or candidate.fingerprint != args.fingerprint:
                raise ValueError('Fingerprint does not match the current version; inspect status again')
            print('Review the local configuration and code before approving. This is not a sandbox.')
            if input(f'Type approve to trust {args.kind} {args.name}: ').strip() != 'approve':
                return 2
            if _preview(root, args.kind, args.name) != candidate:
                raise ValueError('Extension changed during confirmation; no approval was saved')
            _record_approval(candidate)
            print('Approval saved. Restart the application or reload MCP for changes to take effect.')
        else:
            if input(f'Type revoke to remove trust for {args.kind} {args.name}: ').strip() != 'revoke':
                return 2
            _approval_file(root, args.kind, args.name).unlink(missing_ok=True)
            print('Approval removed. Restart the application or reload MCP to clear existing registrations.')
        return 0
    except (OSError, ValueError, EOFError, KeyboardInterrupt) as exc:
        print(f'Project trust: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
