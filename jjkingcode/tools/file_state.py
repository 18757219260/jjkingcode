"""Session-local read observations and atomic mutation of native text files."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from jjkingcode.core import runtime

_MAX_EDIT_BYTES = 4 * 1024 * 1024
_MAX_OBSERVATIONS = 1024
_UTF8_BOM = b'\xef\xbb\xbf'
_BREAK = re.compile(r'\r\n|\r|\n')
_observations_lock = threading.Lock()
_path_locks = tuple(threading.Lock() for _ in range(64))


class FileEditError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _conflict():
    return FileEditError('file_version_conflict',
                         'File changed since the last Read. Re-read the file and merge your changes. Nothing was overwritten.')


@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    modified: int
    changed: int

    @classmethod
    def from_stat(cls, info):
        return cls(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class ReadObservation:
    stamp: FileStamp
    start: int
    length: int
    digest: bytes

    def matches(self, stamp: FileStamp, content: bytes) -> bool:
        return self.stamp == stamp and hashlib.sha256(content[self.start:self.start + self.length]).digest() == self.digest


def remember_read(path: str, config: dict, observation: ReadObservation | None) -> None:
    """Keep no file contents: only the opened file's stamp and preview digest."""
    records = runtime.get_ctx(config).file_read_versions
    with _observations_lock:
        records.pop(path, None)
        if observation is not None:
            records[path] = observation
            if len(records) > _MAX_OBSERVATIONS:
                records.pop(next(iter(records)))


def _last_read(path: str, config: dict) -> ReadObservation | None:
    records = runtime.get_ctx(config).file_read_versions
    with _observations_lock:
        return records.get(path)


def normalize_lines(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _uniform_break(text: str) -> str | None:
    """Return the line separator, '' for no breaks or None for mixed styles."""
    if '\r' not in text:
        return '\n' if '\n' in text else ''
    if '\n' not in text:
        return '\r'
    pairs = text.count('\r\n')
    return '\r\n' if pairs == text.count('\r') == text.count('\n') else None


def replacement_text(old: str | None, new: str) -> str:
    """Whole-file Write normalizes to a uniform existing newline style."""
    if len(new) > _MAX_EDIT_BYTES:
        raise FileEditError('file_too_large_to_edit', 'Native text editing is limited to 4 MiB.')
    if old is None:
        return new
    style = _uniform_break(old)
    if style is None:
        raise FileEditError('mixed_line_endings', 'File uses mixed line endings. Use targeted Edit to preserve them.')
    return normalize_lines(new).replace('\n', style) if style else new


def edit_text(content: str, old_string: str, new_string: str, replace_all: bool) -> str:
    """Match line endings portably without rewriting bytes outside a match."""
    if not old_string:
        raise FileEditError('edit_invalid_args', 'old_string cannot be empty.')
    if max(len(old_string), len(new_string)) > _MAX_EDIT_BYTES:
        raise FileEditError('file_too_large_to_edit', 'Native text editing is limited to 4 MiB.')
    def validate_matches(found, ambiguous):
        if not found:
            raise FileEditError('edit_not_found', 'old_string not found. Match the exact file text, including whitespace.')
        if ambiguous:
            raise FileEditError('edit_ambiguous', 'old_string matches more than once. Provide more context or use replace_all=true.')

    old_string = normalize_lines(old_string)
    new_string = normalize_lines(new_string)
    style = _uniform_break(content) if '\n' in old_string or '\n' in new_string else ''
    if style is not None:
        needle = old_string.replace('\n', style or '\n')
        replacement = new_string.replace('\n', style or '\n')
        matches = content.count(needle)
        validate_matches(matches, not replace_all and matches > 1)
        if len(content) + matches * (len(replacement) - len(needle)) > _MAX_EDIT_BYTES:
            raise FileEditError('file_too_large_to_edit', 'Native text editing is limited to 4 MiB.')
        return content.replace(needle, replacement)

    pattern = re.compile(r'(?:\r\n|\r(?!\n)|(?<!\r)\n)'.join(map(re.escape, old_string.split('\n'))))
    first = pattern.search(content)
    validate_matches(first, first and not replace_all and pattern.search(content, first.end()))
    pieces = new_string.split('\n')
    default_break = next_break = _BREAK.search(content) if len(pieces) > 1 else None
    remaining = _MAX_EDIT_BYTES - len(content)

    def replace(match):
        nonlocal remaining, next_break
        value = pieces[0]
        if len(pieces) > 1:
            styles = _BREAK.findall(match.group())
            if next_break is not None and next_break.start() < match.end():
                next_break = _BREAK.search(content, match.end())
            fallback = (next_break or default_break).group() if next_break or default_break else '\n'
            value += ''.join((styles[min(i, len(styles) - 1)] if styles else fallback) + piece
                             for i, piece in enumerate(pieces[1:]))
        remaining -= len(value) - len(match.group())
        if remaining < 0:
            raise FileEditError('file_too_large_to_edit', 'Native text editing is limited to 4 MiB.')
        return value

    return pattern.sub(replace, content, count=0 if replace_all else 1)


@contextmanager
def _open_parent(path: Path, create: bool):
    """Use descriptor-relative operations without following redirected ancestors on POSIX."""
    if os.name != 'posix':
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        yield None
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:-1]:
            try:
                child = os.open(component, flags, dir_fd=parent)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(component, dir_fd=parent)
                except FileExistsError:
                    pass
                child = os.open(component, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        yield parent
    finally:
        os.close(parent)


def _destination_stamp(target, parent):
    try:
        info = os.stat(target, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise FileEditError('unsupported_file_type', 'Only ordinary UTF-8 text files can be edited.')
    return FileStamp.from_stat(info)


def _load_bytes(target, parent, stamp, *, max_bytes: int = _MAX_EDIT_BYTES):
    # O_RDWR retains the old requirement that the existing file be writable.
    flags = os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(target, flags, dir_fd=parent), 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or FileStamp.from_stat(info) != stamp:
            raise _conflict()
        data = source.read(max_bytes + 1)
        if FileStamp.from_stat(os.fstat(source.fileno())) != stamp:
            raise _conflict()
    return data, stat.S_IMODE(info.st_mode) & 0o777


def _decode(data: bytes) -> tuple[str, bytes]:
    bom = _UTF8_BOM if data.startswith(_UTF8_BOM) else b''
    try:
        if b'\0' in data:
            raise ValueError
        return data[len(bom):].decode('utf-8'), bom
    except (UnicodeError, ValueError) as exc:
        raise FileEditError('unsupported_file_encoding', 'This file is not supported UTF-8 text; it was not modified.') from exc


def _verify_destination(path, target, parent, expected):
    if parent is not None:
        try:
            active = os.stat(path.parent, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise _conflict() from exc
        pinned = os.fstat(parent)
        if not stat.S_ISDIR(active.st_mode) or (active.st_dev, active.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise _conflict()
    if _destination_stamp(target, parent) != expected:
        raise _conflict()


def _commit(path: Path, target, parent, expected, data, mode, config):
    temp = f'.jjk-{uuid.uuid4().hex}.tmp'
    temporary = temp if parent is not None else path.with_name(temp)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    descriptor = os.open(temporary, flags, 0o600 if mode is not None else 0o666, dir_fd=parent)
    keep_temp = True
    try:
        with os.fdopen(descriptor, 'wb') as destination:
            destination.write(data)
            if mode is not None:
                if parent is not None:
                    os.fchmod(destination.fileno(), mode)
                else:
                    os.chmod(temporary, mode)
            destination.flush()
            os.fsync(destination.fileno())
            _verify_destination(path, target, parent, expected)
            prepare = (config or {}).get('_prepare_native_file_checkpoint')
            finish_checkpoint = prepare(str(path), expected is not None) if prepare else None
            if prepare:
                _verify_destination(path, target, parent, expected)
            if expected is None:
                # Publish a new file without replacing a late-arriving file.
                try:
                    if parent is None:
                        os.link(temporary, target)
                    else:
                        os.link(temporary, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                except FileExistsError as exc:
                    raise _conflict() from exc
                os.unlink(temporary, dir_fd=parent)
            else:
                os.replace(temporary, target, src_dir_fd=parent, dst_dir_fd=parent)
            keep_temp = False
            if finish_checkpoint:
                finish_checkpoint()
            stamp = FileStamp.from_stat(os.fstat(destination.fileno()))
        if parent is not None:
            try:
                os.fsync(parent)
            except OSError:
                pass  # atomic publication already succeeded
        return stamp
    finally:
        if keep_temp:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass


def canonical_path(file_path: str) -> Path:
    """Resolve existing ancestor symlinks while keeping the final filename intact."""
    raw = Path(file_path).absolute()
    missing: list[str] = []
    probe = raw.parent
    while not probe.exists() and probe != probe.parent:
        missing.append(probe.name)
        probe = probe.parent
    parent = probe.resolve()
    for part in reversed(missing):
        parent = parent / part
    return parent / raw.name


def mutate_text(
    file_path: str,
    config: dict,
    transform,
    *,
    create: bool,
    require_read: bool = True,
    max_bytes: int = _MAX_EDIT_BYTES,
) -> tuple[str | None, str]:
    """Transform the verified session snapshot and publish it atomically."""
    if not isinstance(config, dict):
        raise FileEditError('file_session_required', 'Native text editing requires a session configuration.')
    size_limit_msg = (
        'Native text editing is limited to 4 MiB.'
        if max_bytes == _MAX_EDIT_BYTES
        else f'Native text editing is limited to {max_bytes // (1024 * 1024)} MiB.'
    )
    path = canonical_path(file_path)
    key = str(path)
    with _path_locks[hash(key) % len(_path_locks)], _open_parent(path, create) as parent:
        target = path.name if parent is not None else path
        current = _destination_stamp(target, parent)
        observed = _last_read(key, config)
        if observed is not None and (current is None or current != observed.stamp):
            raise _conflict()
        if current is None:
            if not create:
                raise FileEditError('file_not_found', f'File not found: {file_path}')
            previous, bom, mode = None, b'', None
        else:
            if current.size > max_bytes:
                raise FileEditError('file_too_large_to_edit', size_limit_msg)
            if require_read and observed is None:
                raise FileEditError('file_read_required', "Read the current text before overwriting it. For CSV/GeoJSON, use Read mode='raw'.")
            data, mode = _load_bytes(target, parent, current, max_bytes=max_bytes)
            if observed is not None and not observed.matches(current, data):
                raise _conflict()
            previous, bom = _decode(data)
        result = transform(previous)
        if result == previous:
            return previous, result
        if '\0' in result or '�' in result and (previous is None or '�' not in previous):
            raise FileEditError('unsupported_file_encoding', 'The replacement contains NUL or lossy replacement characters.')
        encoded = bom + result.encode('utf-8')
        if len(encoded) > max_bytes:
            raise FileEditError('file_too_large_to_edit', size_limit_msg)
        stamp = _commit(path, target, parent, current, encoded, mode, config)
        remember_read(key, config, ReadObservation(stamp, 0, len(encoded), hashlib.sha256(encoded).digest()))
        return previous, result
