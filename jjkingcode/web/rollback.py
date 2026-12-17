"""Web turn checkpoints, file/data diffing, agri undo orchestration, and rollback."""
from __future__ import annotations

from collections.abc import Callable
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import threading
import time
import uuid

from jjkingcode.common.media import MediaError
from jjkingcode.domains.agri_structed.drafts import DraftStore, expired
from jjkingcode.domains.agri_structed.storage import SQLiteStore
from . import db
from .workspace import _CREDENTIAL_NAMES

MAX_DIFF_TEXT_BYTES = 2 * 1024 * 1024
MAX_SCAN_FILES = 20_000
MAX_PRE_BASH_SECONDS = 3.0

SKIP_DIRS = frozenset({
    ".git", ".jjkingcode", "node_modules", ".venv", "venv", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox",
    "dist", "build", ".next", ".nuxt", ".cache", "target",
})
SKIP_NAMES = frozenset(_CREDENTIAL_NAMES)


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is not None:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return default


def _max_file_bytes() -> int:
    return _int_env("JJKINGCODE_CHECKPOINT_MAX_FILE_BYTES", 20 * 1024 * 1024)


def _max_total_bytes() -> int:
    return _int_env("JJKINGCODE_CHECKPOINT_MAX_TOTAL_BYTES", 200 * 1024 * 1024)


def checkpoints_dir(session_id: str) -> Path:
    return db.repo.data_directory() / "checkpoints" / session_id


def _blobs_dir(session_id: str) -> Path:
    path = checkpoints_dir(session_id) / "blobs"
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
        path.chmod(0o700)
    except OSError:
        pass
    return path


def _stat_cache_path(session_id: str) -> Path:
    return checkpoints_dir(session_id) / "stat_cache.json"


def _atomic_write_bytes(target: Path, data: bytes, *, mode: int = 0o600) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".rb-tmp-{uuid.uuid4().hex}"
    fd = os.open(
        str(tmp),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp), str(target))
        try:
            os.chmod(str(target), mode)
        except OSError:
            pass
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _load_stat_cache(session_id: str) -> dict[str, dict]:
    path = _stat_cache_path(session_id)
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _save_stat_cache(session_id: str, cache: dict[str, dict]) -> None:
    path = _stat_cache_path(session_id)
    payload = json.dumps(cache, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    _atomic_write_bytes(path, payload)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _store_blob_from_file(bdir: Path, src: Path, *, limit: int) -> tuple[str, int]:
    """Hash and stage the same bytes in one pass; report newly stored bytes."""
    tmp = bdir / f".rb-tmp-{uuid.uuid4().hex}"
    fd = os.open(
        str(tmp),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    digest = hashlib.sha256()
    written = 0
    try:
        with os.fdopen(fd, "wb") as writer, src.open("rb") as reader:
            for chunk in iter(lambda: reader.read(65536), b""):
                written += len(chunk)
                if written > limit:
                    raise OSError("File grew beyond checkpoint limit")
                digest.update(chunk)
                writer.write(chunk)
        sha256 = digest.hexdigest()
        dst = bdir / sha256
        if dst.is_file():
            return sha256, 0
        os.replace(tmp, dst)
        return sha256, written
    finally:
        tmp.unlink(missing_ok=True)


def _blobs_total_size(bdir: Path) -> int:
    total = 0
    try:
        with os.scandir(bdir) as entries:
            for entry in entries:
                if entry.name.startswith(".rb-tmp-"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        total += st.st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _is_skipped_name(name: str) -> bool:
    return name in SKIP_NAMES or name.startswith(".save-") or name.startswith(".rb-tmp-")


def _file_stat_entry(st: os.stat_result, max_file_bytes: int) -> dict:
    return {
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "sha256": None,
        "unbacked_reason": "too_large" if st.st_size > max_file_bytes else None,
    }


def _scan_workspace_stats(root: Path) -> tuple[dict[str, dict], bool]:
    try:
        root_resolved = root.resolve()
    except OSError:
        return {}, False
    if not root_resolved.is_dir():
        return {}, False

    max_file_bytes = _max_file_bytes()
    manifest: dict[str, dict] = {}
    truncated = False
    scanned_files = 0
    stack: list[tuple[Path, str]] = [(root_resolved, "")]

    while stack and not truncated:
        cur_dir, prefix = stack.pop()
        try:
            with os.scandir(cur_dir) as entries:
                items = sorted(entries, key=lambda e: e.name)
        except OSError:
            continue
        for entry in items:
            name = entry.name
            if _is_skipped_name(name):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            rel = f"{prefix}/{name}" if prefix else name
            if stat.S_ISDIR(st.st_mode):
                if name in SKIP_DIRS:
                    continue
                stack.append((Path(entry.path), rel))
                continue
            if not stat.S_ISREG(st.st_mode):
                continue

            scanned_files += 1
            if scanned_files > MAX_SCAN_FILES:
                truncated = True
                break

            manifest[rel] = _file_stat_entry(st, max_file_bytes)

    return manifest, truncated


def _read_blob_bytes(session_id: str, sha256: str | None, *, limit: int) -> bytes | None:
    if not sha256:
        return None
    path = _blobs_dir(session_id) / sha256
    try:
        st = path.stat()
        if st.st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _read_file_bytes_limited(path: Path, *, limit: int) -> bytes | None:
    try:
        st = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _text_diff_stats(before_bytes: bytes | None, after_bytes: bytes | None) -> tuple[bool, int | None, int | None]:
    if before_bytes is not None and (len(before_bytes) > MAX_DIFF_TEXT_BYTES or b"\0" in before_bytes):
        return False, None, None
    if after_bytes is not None and (len(after_bytes) > MAX_DIFF_TEXT_BYTES or b"\0" in after_bytes):
        return False, None, None
    try:
        before_text = before_bytes.decode("utf-8") if before_bytes is not None else ""
        after_text = after_bytes.decode("utf-8") if after_bytes is not None else ""
    except UnicodeDecodeError:
        return False, None, None

    before_lines = before_text.splitlines()
    after_lines = after_text.splitlines()
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before_lines, after_lines).get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1
    return True, added, removed


def _read_current_agri_draft(session_id: str) -> dict | None:
    store = DraftStore()
    if not store.path.exists():
        return None
    try:
        draft = store.current(session_id)
        if draft is not None and expired(draft):
            return None
        return draft
    except Exception as exc:
        raise MediaError(
            f"农事草稿存储不可用：{exc}",
            code="agri_draft_unavailable",
            status=503,
        ) from exc


def _list_agri_commits_since(session_id: str, since_ts: float) -> list[str]:
    store = SQLiteStore()
    if not store.db_path.exists():
        return []
    try:
        rows = store.list_session_commits(
            session_id, since_ts=since_ts,
        )
        return [row.get("commit_id") or row.get("record_id") for row in rows]
    except Exception as exc:
        raise MediaError(
            f"农事存储不可用：{exc}",
            code="agri_storage_unavailable",
            status=503,
        ) from exc


class TurnCapture:
    """Captures workspace & agri state around a single user turn."""

    def __init__(
        self,
        checkpoint_id: int,
        session_id: str,
        workspace_root: str,
        workspace_layout: str,
        started_at: float,
    ) -> None:
        self.checkpoint_id = checkpoint_id
        self.session_id = session_id
        self.workspace_root = workspace_root
        self.workspace_layout = workspace_layout
        self.started_at = started_at
        self.pre_manifest: dict[str, dict] = {}
        self.pre_truncated = False
        self._bash_blobs_captured = False
        self._native_paths: set[str] = set()
        self._native_before: dict[str, dict | None] = {}
        self._capture_lock = threading.Lock()
        self._finalized = False

    def scan_pre_turn(self) -> None:
        if self.workspace_layout != "project" or not self.workspace_root:
            return
        root = Path(self.workspace_root)
        if not root.is_dir():
            return
        self.pre_manifest, self.pre_truncated = _scan_workspace_stats(root)

    def prepare_native_edit(self, file_path: str, exists: bool) -> Callable[[], None] | None:
        """Stage just this file, publishing its checkpoint only if the edit commits."""
        if self.workspace_layout != "project" or not self.workspace_root:
            return None
        with self._capture_lock:
            if self._finalized:
                return None
            try:
                root = Path(self.workspace_root).resolve()
                rel = Path(file_path).relative_to(root).as_posix()
                target = _safe_target_path(root, rel)
            except (OSError, ValueError):
                return None
            if rel in self._native_paths or any(part in SKIP_DIRS or _is_skipped_name(part) for part in Path(rel).parts):
                return None

            before = None
            if exists and not self._bash_blobs_captured:
                before = {"size": 0, "sha256": None, "unbacked_reason": "not_backed_up"}
                try:
                    st = target.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        limit = _max_file_bytes()
                        before = _file_stat_entry(st, limit)
                        if not before["unbacked_reason"]:
                            before["sha256"], _ = _store_blob_from_file(_blobs_dir(self.session_id), target, limit=limit)
                except OSError:
                    pass

        def committed() -> None:
            with self._capture_lock:
                if not self._finalized:
                    self._native_paths.add(rel)
                    if not self._bash_blobs_captured:
                        self._native_before.setdefault(rel, before)

        return committed

    def ensure_pre_bash_blobs(self) -> None:
        if self.workspace_layout != "project" or not self.workspace_root:
            return
        with self._capture_lock:
            if self._bash_blobs_captured or self._finalized:
                return
            root = Path(self.workspace_root)
            try:
                root_resolved = root.resolve()
            except OSError:
                return
            if not root_resolved.is_dir():
                return

            self._bash_blobs_captured = True
            for rel, before in self._native_before.items():
                if before is None:
                    self.pre_manifest.pop(rel, None)
                else:
                    self.pre_manifest[rel] = before

            stat_cache = _load_stat_cache(self.session_id)
            bdir = _blobs_dir(self.session_id)
            dir_bytes = _blobs_total_size(bdir)
            max_total_bytes = _max_total_bytes()
            deadline = time.monotonic() + MAX_PRE_BASH_SECONDS

            candidates = sorted(
                self.pre_manifest.items(),
                key=lambda item: (item[1].get("size", 0), item[0]),
            )
            cache_dirty = False
            for rel, entry in candidates:
                if rel in self._native_before or entry.get("unbacked_reason") == "too_large":
                    continue
                size = int(entry.get("size") or 0)
                mtime_ns = int(entry.get("mtime_ns") or 0)
                cached = stat_cache.get(rel)
                if (
                    isinstance(cached, dict)
                    and cached.get("size") == size
                    and cached.get("mtime_ns") == mtime_ns
                    and isinstance(cached.get("sha256"), str)
                    and (bdir / cached["sha256"]).is_file()
                ):
                    entry["sha256"] = cached["sha256"]
                    entry["unbacked_reason"] = None
                    continue

                if time.monotonic() >= deadline or (dir_bytes + size > max_total_bytes):
                    entry["unbacked_reason"] = "budget_exceeded"
                    continue

                src = root_resolved / rel
                try:
                    st = src.stat(follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
                        continue
                    sha, written = _store_blob_from_file(bdir, src, limit=size)
                    dir_bytes += written
                except OSError:
                    continue

                stat_cache[rel] = {"size": size, "mtime_ns": mtime_ns, "sha256": sha}
                cache_dirty = True
                entry["sha256"] = sha
                entry["unbacked_reason"] = None

            if cache_dirty:
                _save_stat_cache(self.session_id, stat_cache)

    def _turn_file_changes(self) -> tuple[list[dict], bool]:
        if self.workspace_layout != "project" or not self.workspace_root:
            return [], False
        root = Path(self.workspace_root).resolve()
        if not root.is_dir():
            return [], False
        max_file_bytes = _max_file_bytes()
        post: dict[str, dict] = {}
        if self._bash_blobs_captured:
            pre = self.pre_manifest
            post, post_truncated = _scan_workspace_stats(root)
            paths_to_check = (self._native_paths | pre.keys()) - post.keys() if post_truncated else self._native_paths - post.keys()
        else:
            # Observed project changes do not belong to a read-only chat. Only
            # native writes that actually committed can be undone here.
            pre = {rel: entry for rel, entry in self._native_before.items() if entry is not None}
            post_truncated = False
            paths_to_check = self._native_paths
        for rel in paths_to_check:
            try:
                target = _safe_target_path(root, rel)
                st = target.stat(follow_symlinks=False)
                if stat.S_ISREG(st.st_mode):
                    post[rel] = _file_stat_entry(st, max_file_bytes)
            except (OSError, ValueError):
                pass

        file_changes = []
        for rel in sorted(pre.keys() | post.keys()):
            before = pre.get(rel)
            after = post.get(rel)
            if before is None and self._bash_blobs_captured and self.pre_truncated and rel not in self._native_before:
                continue  # The scan cannot establish that the path did not exist.
            if before is not None and after is not None and rel not in self._native_paths:
                if (before["size"], before["mtime_ns"]) == (after["size"], after["mtime_ns"]):
                    continue
            after_sha = None
            if after is not None and after["size"] <= max_file_bytes:
                try:
                    after_sha = _hash_file(_safe_target_path(root, rel))
                except (OSError, ValueError):
                    pass
            before_sha = before.get("sha256") if before is not None else None
            if before_sha and before_sha == after_sha:
                continue
            file_changes.append({
                "path": rel,
                "kind": "created" if before is None else "deleted" if after is None else "modified",
                "before_exists": before is not None,
                "before_sha256": before_sha,
                "before_size": before["size"] if before is not None else 0,
                "before_unbacked_reason": (
                    before.get("unbacked_reason") or "not_backed_up" if before is not None and not before_sha else None
                ),
                "after_exists": after is not None,
                "after_sha256": after_sha,
                "after_size": after["size"] if after is not None else 0,
                "after_mtime_ns": after["mtime_ns"] if after is not None else None,
            })
        return file_changes, (self._bash_blobs_captured and self.pre_truncated) or post_truncated

    def finalize(self) -> None:
        with self._capture_lock:
            if self._finalized:
                return
            self._finalized = True
        file_changes, scan_truncated = self._turn_file_changes()
        agri_record_ids = _list_agri_commits_since(self.session_id, self.started_at)
        db.repo.finalize_turn_checkpoint(
            self.checkpoint_id,
            finished_at=time.time(),
            file_changes=file_changes,
            agri_record_ids=agri_record_ids,
            scan_truncated=scan_truncated,
        )


def begin_turn_capture(
    session_id: str,
    *,
    user_message_id: int,
    run_id: str | None,
    prompt_text: str,
    workspace_root: str,
    workspace_layout: str,
    started_at: float,
) -> TurnCapture:
    pre_draft = _read_current_agri_draft(session_id)
    pre_draft_json = json.dumps(pre_draft, ensure_ascii=False, allow_nan=False) if pre_draft is not None else None
    checkpoint_id = db.repo.create_turn_checkpoint(
        session_id,
        user_message_id=user_message_id,
        run_id=run_id,
        prompt_text=prompt_text,
        workspace_root=workspace_root,
        workspace_layout=workspace_layout,
        started_at=started_at,
        pre_draft_json=pre_draft_json,
    )
    return TurnCapture(
        checkpoint_id=checkpoint_id,
        session_id=session_id,
        workspace_root=workspace_root,
        workspace_layout=workspace_layout,
        started_at=started_at,
    )


def _safe_target_path(workspace_root: Path, rel_path: str) -> Path:
    if not rel_path or "\0" in rel_path or rel_path.startswith("/"):
        raise ValueError("invalid relative path")
    parts = Path(rel_path).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid relative path")
    root_resolved = workspace_root.resolve()
    cur = root_resolved
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("symlink encountered in path")
    resolved = cur.resolve()
    if resolved == root_resolved or root_resolved not in resolved.parents:
        raise ValueError("path escapes workspace root")
    return resolved


def _disk_state(workspace_root: Path, rel_path: str, max_file_bytes: int) -> dict:
    try:
        target = _safe_target_path(workspace_root, rel_path)
    except ValueError:
        return {"exists": True, "unsafe": True, "size": 0, "mtime_ns": None, "sha256": None, "path": None}
    try:
        st = target.stat(follow_symlinks=False)
    except FileNotFoundError:
        return {"exists": False, "unsafe": False, "size": 0, "mtime_ns": None, "sha256": None, "path": target}
    except OSError:
        return {"exists": True, "unsafe": True, "size": 0, "mtime_ns": None, "sha256": None, "path": target}
    if not stat.S_ISREG(st.st_mode):
        return {"exists": True, "unsafe": True, "size": 0, "mtime_ns": None, "sha256": None, "path": target}
    size = int(st.st_size)
    mtime_ns = int(st.st_mtime_ns)
    sha = None
    if size <= max_file_bytes:
        try:
            sha = _hash_file(target)
        except OSError:
            return {"exists": True, "unsafe": True, "size": size, "mtime_ns": mtime_ns, "sha256": None, "path": target}
    return {"exists": True, "unsafe": False, "size": size, "mtime_ns": mtime_ns, "sha256": sha, "path": target}


def _matches_before(disk: dict, entry: dict) -> bool:
    if disk.get("unsafe"):
        return False
    if not entry["before_exists"]:
        return not disk["exists"]
    if not disk["exists"]:
        return False
    if entry.get("before_sha256") is not None and disk.get("sha256") is not None:
        return disk["sha256"] == entry["before_sha256"]
    return False


def _matches_expected_after(disk: dict, entry: dict) -> bool:
    if disk.get("unsafe"):
        return False
    if not entry["after_exists"]:
        return not disk["exists"]
    if not disk["exists"]:
        return False
    if entry.get("after_sha256") is not None and disk.get("sha256") is not None:
        return disk["sha256"] == entry["after_sha256"]
    return disk.get("size") == entry.get("after_size") and disk.get("mtime_ns") == entry.get("after_mtime_ns")


def _unbacked_message(reason: str) -> str:
    if reason == "too_large":
        return "原文件超过大小上限未备份，无法自动恢复"
    if reason == "not_backed_up":
        return "该文件未经受控写工具备份，无法自动恢复"
    return "工作区快照超出总容量上限未备份，无法自动恢复"


def _aggregate_file_changes(
    session_id: str, workspace_root: Path, checkpoints: list[dict], *, line_stats: bool,
) -> list[dict]:
    if not workspace_root.is_dir():
        return []
    max_file_bytes = _max_file_bytes()
    aggregated: dict[str, dict] = {}
    for cp in checkpoints:
        if cp.get("workspace_layout") != "project":
            continue
        for change in cp.get("file_changes") or []:
            rel = change.get("path")
            if not isinstance(rel, str) or not rel:
                continue
            if rel not in aggregated:
                aggregated[rel] = {
                    "path": rel,
                    "before_exists": bool(change.get("before_exists")),
                    "before_sha256": change.get("before_sha256"),
                    "before_size": int(change.get("before_size") or 0),
                    "before_unbacked_reason": change.get("before_unbacked_reason"),
                    "after_exists": bool(change.get("after_exists")),
                    "after_sha256": change.get("after_sha256"),
                    "after_size": int(change.get("after_size") or 0),
                    "after_mtime_ns": change.get("after_mtime_ns"),
                }
            else:
                aggregated[rel]["after_exists"] = bool(change.get("after_exists"))
                aggregated[rel]["after_sha256"] = change.get("after_sha256")
                aggregated[rel]["after_size"] = int(change.get("after_size") or 0)
                aggregated[rel]["after_mtime_ns"] = change.get("after_mtime_ns")

    results: list[dict] = []
    for rel in sorted(aggregated):
        entry = aggregated[rel]
        disk = _disk_state(workspace_root, rel, max_file_bytes)
        if _matches_before(disk, entry):
            continue

        if entry.get("before_unbacked_reason"):
            status = "unrecoverable"
            conflict_reason = _unbacked_message(entry["before_unbacked_reason"])
        elif disk.get("unsafe"):
            status = "conflict"
            conflict_reason = "目标路径存在符号链接或非常规文件，无法自动修改"
        elif _matches_expected_after(disk, entry):
            status = "ready"
            conflict_reason = None
        else:
            status = "conflict"
            conflict_reason = "文件在之后被外部或其他对话修改"

        if not entry["before_exists"] and disk["exists"]:
            action = "delete"
        elif entry["before_exists"] and not disk["exists"]:
            action = "restore"
        else:
            action = "revert"

        is_text, added, removed = False, None, None
        if line_stats:
            before_bytes = (
                _read_blob_bytes(session_id, entry.get("before_sha256"), limit=MAX_DIFF_TEXT_BYTES)
                if entry["before_exists"] and not entry.get("before_unbacked_reason")
                else None
            )
            disk_bytes = (
                _read_file_bytes_limited(disk["path"], limit=MAX_DIFF_TEXT_BYTES)
                if disk["exists"] and not disk.get("unsafe") and disk.get("path") is not None
                else None
            )
            if (not entry["before_exists"] or before_bytes is not None) and (not disk["exists"] or disk_bytes is not None):
                is_text, added, removed = _text_diff_stats(before_bytes, disk_bytes)

        results.append({
            "path": rel,
            "action": action,
            "status": status,
            "conflict_reason": conflict_reason,
            "is_text": is_text,
            "added_lines": added,
            "removed_lines": removed,
            "before_exists": entry["before_exists"],
            "after_exists": disk["exists"],
            "_before_sha256": entry.get("before_sha256"),
        })
    return results


def _draft_change_summary(session, target_cp: dict | None) -> dict:
    if target_cp is None:
        return {"changed": False, "before_exists": False, "after_exists": False, "summary": ""}
    before_draft = target_cp.get("pre_draft")
    if before_draft is not None and expired(before_draft):
        before_draft = None
    after_draft = _read_current_agri_draft(session.session_id)
    before_id = before_draft.get("id") if isinstance(before_draft, dict) else None
    before_digest = before_draft.get("digest") if isinstance(before_draft, dict) else None
    after_id = after_draft.get("id") if isinstance(after_draft, dict) else None
    after_digest = after_draft.get("digest") if isinstance(after_draft, dict) else None

    changed = (before_id != after_id) or (before_digest != after_digest)
    if not changed:
        summary = ""
    elif before_draft is None and after_draft is not None:
        summary = "将清空本轮之后产生的待核对农事草稿"
    elif before_draft is not None and after_draft is None:
        summary = "将恢复此轮之前的待核对农事草稿"
    else:
        summary = "将把待核对农事草稿恢复为此轮之前的版本"
    return {
        "changed": changed,
        "before_exists": before_draft is not None,
        "after_exists": after_draft is not None,
        "summary": summary,
        "_before_draft": before_draft,
    }


def _collect_rollback_context(
    session,
    message_id: int,
    *,
    other_active: list[dict] | None = None,
    include_files: bool = True,
    line_stats: bool = True,
) -> dict:
    msg = db.repo.get_session_message(session.session_id, message_id)
    if msg is None:
        raise MediaError("消息不存在", code="message_not_found", status=404)
    if msg["role"] != "user":
        raise MediaError("只能从用户提问消息开始回滚", code="invalid_rollback_target", status=400)

    removed_messages, removed_turns = db.repo.count_messages_from(session.session_id, message_id)
    all_checkpoints = db.repo.list_turn_checkpoints(session.session_id)
    earlier_cps = [cp for cp in all_checkpoints if cp["user_message_id"] < message_id]
    affected_cps = [cp for cp in all_checkpoints if cp["user_message_id"] >= message_id]
    target_cp = next((cp for cp in affected_cps if cp["user_message_id"] == message_id), None)

    cutoff_ts = target_cp["started_at"] if target_cp is not None else msg["created_at"]
    explicit_run_ids = {cp["run_id"] for cp in affected_cps if cp.get("run_id")}
    earlier_run_ids = {cp["run_id"] for cp in earlier_cps if cp.get("run_id")}
    runs_to_delete, artifacts_to_delete = db.repo.list_runs_and_artifacts_from(
        session.session_id,
        cutoff_ts=cutoff_ts,
        explicit_run_ids=explicit_run_ids,
        earlier_run_ids=earlier_run_ids,
    )

    files = _aggregate_file_changes(
        session.session_id, Path(session.project_path), affected_cps, line_stats=line_stats,
    ) if include_files else []
    scan_truncated = any(bool(cp.get("scan_truncated")) for cp in affected_cps)

    explicit_record_ids = [
        rid
        for cp in affected_cps
        for rid in (cp.get("agri_record_ids") or [])
        if isinstance(rid, str) and rid
    ]
    store = SQLiteStore()
    if not store.db_path.exists():
        agri_commits = []
    else:
        try:
            agri_commits = store.preview_undo_commits(
                session.session_id,
                since_ts=cutoff_ts,
                record_ids=explicit_record_ids or None,
            )
        except Exception as exc:
            raise MediaError(
                f"农事存储不可用，无法预览回滚：{exc}",
                code="agri_storage_unavailable",
                status=503,
            ) from exc

    draft_change = _draft_change_summary(session, target_cp)

    restored_prompt = target_cp["prompt_text"] if target_cp is not None else msg["content"]
    if target_cp is None:
        in_mem = next(
            (m for m in session.get_messages() if m.get("db_id") == message_id),
            None,
        )
        if in_mem and isinstance(in_mem.get("content"), str):
            restored_prompt = in_mem["content"]

    if other_active is None:
        from .api import active_project_runs
        other_active = active_project_runs(session.project_id, exclude_session_id=session.session_id)

    return {
        "msg": msg,
        "target_cp": target_cp,
        "affected_cps": affected_cps,
        "cutoff_ts": cutoff_ts,
        "explicit_record_ids": [
            rid
            for cp in affected_cps
            for rid in (cp.get("agri_record_ids") or [])
            if isinstance(rid, str) and rid
        ],
        "removed_messages": removed_messages,
        "removed_turns": removed_turns,
        "restored_prompt": restored_prompt,
        "has_file_checkpoint": target_cp is not None,
        "scan_truncated": scan_truncated,
        "files": files,
        "agri_commits": agri_commits,
        "draft_change": draft_change,
        "runs_to_delete": runs_to_delete,
        "artifacts_to_delete": artifacts_to_delete,
        "other_active_sessions": other_active,
    }


def _public_preview(ctx: dict, session_id: str, message_id: int) -> dict:
    return {
        "session_id": session_id,
        "target_message_id": message_id,
        "restored_prompt": ctx["restored_prompt"],
        "removed_messages": ctx["removed_messages"],
        "removed_turns": ctx["removed_turns"],
        "has_file_checkpoint": ctx["has_file_checkpoint"],
        "scan_truncated": ctx["scan_truncated"],
        "files": [
            {k: v for k, v in item.items() if not k.startswith("_")}
            for item in ctx["files"]
        ],
        "agri_commits": ctx["agri_commits"],
        "draft_change": {
            k: v for k, v in ctx["draft_change"].items() if not k.startswith("_")
        },
        "artifacts": [
            {
                "id": art["id"],
                "run_id": art["run_id"],
                "filename": art["filename"],
                "kind": art["kind"],
                "size_bytes": art["size_bytes"],
            }
            for art in ctx["artifacts_to_delete"]
        ],
        "other_active_sessions": ctx["other_active_sessions"],
    }


def preview_rollback(session, message_id: int) -> dict:
    with session._turn_lock:
        if session._busy.is_set() or session._closing:
            raise MediaError("当前有任务正在运行，请先停止后再回滚", code="rollback_busy", status=409)
    ctx = _collect_rollback_context(session, message_id)
    return _public_preview(ctx, session.session_id, message_id)


def _prune_empty_dirs(root: Path, file_path: Path) -> None:
    root_resolved = root.resolve()
    inputs_dir = root_resolved / "inputs"
    cur = file_path.parent
    while cur != root_resolved and root_resolved in cur.parents:
        if cur == inputs_dir:
            break
        try:
            if any(cur.iterdir()):
                break
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _prune_unused_blobs(session_id: str) -> None:
    remaining_cps = db.repo.list_turn_checkpoints(session_id)
    referenced: set[str] = set()
    for cp in remaining_cps:
        for change in cp.get("file_changes") or []:
            sha = change.get("before_sha256")
            if isinstance(sha, str) and sha:
                referenced.add(sha)
    cache = _load_stat_cache(session_id)
    for entry in cache.values():
        if isinstance(entry, dict) and isinstance(entry.get("sha256"), str):
            referenced.add(entry["sha256"])

    bdir = checkpoints_dir(session_id) / "blobs"
    if not bdir.is_dir():
        return
    try:
        with os.scandir(bdir) as items:
            for item in items:
                if item.name not in referenced:
                    try:
                        Path(item.path).unlink()
                    except OSError:
                        pass
    except OSError:
        pass


def _cleanup_artifacts_and_run_dirs(session, runs: list[dict], artifacts: list[dict]) -> int:
    removed_artifacts = 0
    ws = session._workspace
    sid = session.session_id

    for art in artifacts:
        layout = art.get("storage_layout", "session")
        try:
            _, storage_fd = ws._artifact_directory(sid, layout, create=False)
        except OSError:
            storage_fd = None
        if storage_fd is not None:
            try:
                for name in [art["storage_name"], *(art.get("resource_storage_names") or [])]:
                    if not name:
                        continue
                    try:
                        os.unlink(name, dir_fd=storage_fd)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass
            finally:
                os.close(storage_fd)
        removed_artifacts += 1

    for run in runs:
        rid = run["id"]
        layout = run.get("workspace_layout")
        if layout == "session":
            shutil.rmtree(ws.base / "sessions" / sid / "run_files" / rid, ignore_errors=True)
            shutil.rmtree(ws.base / "sessions" / sid / "skill_outputs" / rid, ignore_errors=True)
        elif layout == "legacy":
            shutil.rmtree(ws.base / "workspaces" / sid / rid, ignore_errors=True)
        shutil.rmtree(ws.base / "snapshots" / sid / rid, ignore_errors=True)

    return removed_artifacts


def execute_rollback(
    session,
    *,
    message_id: int,
    revert_files: bool = True,
    revert_agri: bool = True,
    force_file_conflicts: bool = False,
) -> dict:
    from .api import active_project_runs
    other_active = active_project_runs(session.project_id, exclude_session_id=session.session_id)
    with session._turn_lock:
        if session._busy.is_set() or session._closing:
            raise MediaError("当前有任务正在运行，请先停止后再回滚", code="rollback_busy", status=409)

        ctx = _collect_rollback_context(
            session, message_id, other_active=other_active, include_files=revert_files, line_stats=False,
        )
        workspace_root = Path(session.project_path)
        rollback_op_id = f"rb:{session.session_id}:{message_id}"

        # 1. Read-only preflight: block locked seasons (409) & stage recoverable file bytes before any mutation
        if revert_agri:
            for item in ctx["agri_commits"]:
                if item.get("conflict_code") == "season_locked":
                    raise MediaError(
                        item.get("conflict_reason") or "目标回滚范围包含已封存作季，请先审计解封后再操作。",
                        code="season_locked",
                        status=409,
                    )

        reverted_files: list[str] = []
        skipped_files: list[dict] = []
        staged_file_ops: list[tuple[str, str, Path, bytes | None]] = []

        if ctx["files"]:
            bdir = _blobs_dir(session.session_id)
            for item in ctx["files"]:
                rel = item["path"]
                status = item["status"]
                if status == "unrecoverable":
                    skipped_files.append({"path": rel, "reason": item["conflict_reason"]})
                    continue
                if status == "conflict" and not force_file_conflicts:
                    skipped_files.append({"path": rel, "reason": item["conflict_reason"]})
                    continue
                try:
                    target = _safe_target_path(workspace_root, rel)
                except ValueError:
                    skipped_files.append({"path": rel, "reason": "目标路径不安全，已跳过"})
                    continue

                action = item["action"]
                if action == "delete":
                    staged_file_ops.append(("delete", rel, target, None))
                else:
                    sha = item.get("_before_sha256")
                    blob_path = bdir / sha if sha else None
                    if blob_path is None or not blob_path.is_file():
                        skipped_files.append({"path": rel, "reason": "备份文件缺失，无法恢复"})
                        continue
                    try:
                        data = blob_path.read_bytes()
                    except OSError as exc:
                        raise MediaError(
                            f"读取回滚备份文件失败（{rel}）：{exc}",
                            code="checkpoint_read_failed",
                            status=503,
                        ) from exc
                    if hashlib.sha256(data).hexdigest() != sha:
                        skipped_files.append({"path": rel, "reason": "备份校验失败，已跳过"})
                        continue
                    staged_file_ops.append(("write", rel, target, data))

        # 2. Agri compensation transaction first (idempotent via rollback_op_id; 409/503 aborts before file/chat edits)
        reverted_agri: list[dict] = []
        skipped_agri: list[dict] = []
        draft_restored = False

        if revert_agri and (ctx["agri_commits"] or ctx["explicit_record_ids"]):
            store = SQLiteStore()
            if store.db_path.exists():
                from jjkingcode.domains.agri_structed.validation import RecordError
                try:
                    import inspect
                    undo_kwargs: dict = {
                        "since_ts": ctx["cutoff_ts"],
                        "record_ids": ctx["explicit_record_ids"] or None,
                    }
                    if "rollback_op_id" in inspect.signature(store.undo_commits).parameters:
                        undo_kwargs["rollback_op_id"] = rollback_op_id
                    undo_res = store.undo_commits(session.session_id, **undo_kwargs)
                    reverted_agri = undo_res.get("reverted", [])
                    skipped_agri = undo_res.get("skipped", [])
                except RecordError as exc:
                    raise MediaError(
                        str(exc),
                        code=getattr(exc, "code", "agri_rollback_conflict"),
                        status=getattr(exc, "status", 409),
                    ) from exc
                except Exception as exc:
                    raise MediaError(
                        f"农事记录撤销失败，已阻断回滚：{exc}",
                        code="agri_storage_unavailable",
                        status=503,
                    ) from exc

        # 3. Restore staged workspace files & review draft (disk error raises 503 before chat truncation)
        if staged_file_ops:
            cache = _load_stat_cache(session.session_id)
            cache_dirty = False
            try:
                for op, rel, target, data in staged_file_ops:
                    if op == "delete":
                        if target.exists() and not target.is_symlink():
                            target.unlink()
                            _prune_empty_dirs(workspace_root, target)
                    else:
                        assert data is not None
                        _atomic_write_bytes(target, data, mode=0o644)
                    cache.pop(rel, None)
                    cache_dirty = True
                    reverted_files.append(rel)
            except OSError as exc:
                if cache_dirty:
                    try:
                        _save_stat_cache(session.session_id, cache)
                    except OSError:
                        pass
                raise MediaError(
                    f"工作区文件恢复失败，会话未截断，清理磁盘后可重试：{exc}",
                    code="file_restore_failed",
                    status=503,
                ) from exc
            if cache_dirty:
                _save_stat_cache(session.session_id, cache)

        if revert_agri and ctx["draft_change"]["changed"] and ctx["target_cp"] is not None:
            try:
                draft_restored = DraftStore().restore(
                    session.session_id,
                    ctx["draft_change"].get("_before_draft"),
                )
            except Exception as exc:
                raise MediaError(
                    f"农事草稿恢复失败，会话未截断：{exc}",
                    code="agri_draft_unavailable",
                    status=503,
                ) from exc

        # 4. Finally cleanup artifacts and truncate session messages
        removed_artifacts = _cleanup_artifacts_and_run_dirs(
            session, ctx["runs_to_delete"], ctx["artifacts_to_delete"],
        )
        run_ids_to_delete = [r["id"] for r in ctx["runs_to_delete"]]
        trunc_res = db.repo.truncate_session_from_message(
            session.session_id,
            message_id=message_id,
            run_ids_to_delete=run_ids_to_delete,
        )
        _prune_unused_blobs(session.session_id)

        session._reload_after_rollback()
        session._broadcast_rollback_snapshot(other_active=other_active)

        return {
            "ok": True,
            "session_id": session.session_id,
            "target_message_id": message_id,
            "restored_prompt": ctx["restored_prompt"],
            "removed_messages": trunc_res["removed_messages"],
            "reverted_files": reverted_files,
            "skipped_files": skipped_files,
            "reverted_agri": reverted_agri,
            "skipped_agri": skipped_agri,
            "draft_restored": draft_restored,
            "removed_artifacts": removed_artifacts,
        }


def cleanup_session_checkpoints(session_id: str) -> None:
    path = checkpoints_dir(session_id)
    if path.exists():
        shutil.rmtree(str(path), ignore_errors=True)
    try:
        from jjkingcode.checkpoint import store as cp_store
        cp_store.delete_session_checkpoints(session_id)
    except Exception:
        pass
