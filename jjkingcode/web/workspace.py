"""Owned workspaces and immutable outputs for native Web Agent runs.

These directories organize trusted agent workspace execution; they are not an OS sandbox.
Skill business data and daemon jobs are deliberately not managed here.
"""
from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path
import re
import stat
import threading
import uuid
from weakref import WeakValueDictionary

from jjkingcode.common.media import MediaError, MediaManager
from . import artifact_preview, db
from .gis_constants import MAX_RASTER_CACHE_BYTES
from .run_requests import content_hash, relative_path


TEXT_EDIT_BYTES = 1024 * 1024
SNAPSHOT_BYTES = 64 * 1024 * 1024
SNAPSHOT_FILES = 1000
PROJECT_WORKSPACE_DIR = "jjkingcode_workspace"
PROJECT_INPUTS_REL = f"{PROJECT_WORKSPACE_DIR}/inputs"
PROJECT_OUTPUTS_REL = f"{PROJECT_WORKSPACE_DIR}/outputs"
_CREDENTIAL_NAMES = {".env", ".netrc", ".pgpass", ".ssh", ".aws", ".gnupg", ".kube",
                     ".docker", ".git", "id_rsa", "id_ed25519", "id_dsa", "credentials", "secrets.json"}
_NOISE_DIRS = frozenset({
    ".git", ".jjkingcode", "node_modules", ".venv", "venv", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox",
    ".cache", ".next", ".nuxt",
})
_lock_guard = threading.Lock()
_locks = WeakValueDictionary()


class _RunLock:
    def __init__(self):
        self.lock = threading.RLock()

    def __enter__(self):
        self.lock.acquire()
        return self

    def __exit__(self, *_):
        self.lock.release()


_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,160}$")
_EVENT_FIELDS = {
    "tool_start": {"name", "tool_call_id", "skill_name"},
    "tool_end": {"name", "tool_call_id", "permitted"},
    "tool_stopped": {"name", "tool_call_id"},
    "permission_request": {"request_id"},
    "permission_response": {"request_id", "granted"},
    "artifact_ready": {"artifact_id", "filename", "kind", "size_bytes", "tool_call_id"},
    "run_status": {"state", "message"},
    "run_warning": {"message"},
    "process_exit": {"tool_call_id", "exit_code", "reason", "termination_confirmed", "output_truncated"},
}


def public_text(value: object, limit: int = 200) -> str:
    text = str(value) if isinstance(value, (str, int, float)) else ""
    text = re.sub(r"(?i)(?:bearer\s+)[A-Za-z0-9._~+/-]+=*", "Bearer [hidden]", text)
    text = re.sub(r"(?i)((?:api[-_ ]?key|password|secret|access[-_ ]?token|authorization|cookie)\s*[:=]\s*)[^\s,;]+", r"\1[hidden]", text)
    text = re.sub(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}\b", "[hidden]", text)
    return " ".join(text.split())[:limit]


def identity(config: dict) -> tuple[int, str, str]:
    uid, sid, rid = (config.get(key) for key in ("_authenticated_user_id", "_session_id", "_web_run_id"))
    if config.get("_command_surface") != "web" or not isinstance(uid, int) or isinstance(uid, bool) or uid != 1 \
            or not isinstance(sid, str) or not _SAFE_ID.fullmatch(sid) \
            or not isinstance(rid, str) or not _SAFE_ID.fullmatch(rid):
        raise MediaError("工件发布需要服务端绑定的当前网页任务", code="run_context_required", status=403)
    return uid, sid, rid


class Workspace:
    def __init__(self, *, max_bytes: int | None = None):
        if max_bytes is None:
            try:
                max_bytes = int(os.environ.get("JJKINGCODE_ARTIFACT_MAX_BYTES", 64 * 1024 * 1024))
            except ValueError:
                max_bytes = 64 * 1024 * 1024
        self.max_bytes = min(max(int(max_bytes), 1), MAX_RASTER_CACHE_BYTES)
        self.base = db.repo.data_directory() / "platform"
        self.storage = MediaManager(self.base / "artifacts", self.max_bytes)

    def _directory(self, parts: tuple[str, ...], *, create: bool = False) -> tuple[Path, int]:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.base.parent, flags)
        path = self.base.parent
        try:
            for name in ("platform", *parts):
                if not _SAFE_ID.fullmatch(name):
                    raise MediaError("无效的工作目录标识", status=400)
                if create:
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
                path /= name
            if create:
                os.fchmod(fd, 0o700)
            return path, fd
        except Exception:
            os.close(fd)
            raise

    def ensure_session(self, uid: int, sid: str) -> Path:
        if db.repo.get_session(sid, uid) is None:
            raise MediaError("会话不存在", code="session_not_found", status=404)
        for role in ("skill_inputs", "run_files", "artifacts"):
            _, fd = self._directory(("sessions", str(uid), sid, role), create=True)
            os.close(fd)
        return self.base / "sessions" / str(uid) / sid

    def _run_parts(self, uid: int, sid: str, rid: str) -> tuple[str, ...]:
        storage = db.repo.run_storage(uid, rid)
        if storage is None or storage["session_id"] != sid:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        if storage["layout"] == "session":
            legacy = self.base / "sessions" / str(uid) / sid / "skill_outputs" / rid
            current = self.base / "sessions" / str(uid) / sid / "run_files" / rid
            if legacy.exists() and not current.exists():
                return ("sessions", str(uid), sid, "skill_outputs", rid)
            return ("sessions", str(uid), sid, "run_files", rid)
        if storage["layout"] == "legacy":
            return ("workspaces", str(uid), sid, rid)
        raise MediaError("任务目录版本不支持", code="workspace_unavailable", status=409)

    def _run_workspace_path(self, uid: int, sid: str, rid: str) -> Path:
        storage = db.repo.run_storage(uid, rid)
        if storage is None or storage["session_id"] != sid:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        if storage["layout"] == "project":
            return Path(storage["project_path"])
        return self.base.joinpath(*self._run_parts(uid, sid, rid))

    def _run_directory(self, uid: int, sid: str, rid: str, *, create=False):
        storage = db.repo.run_storage(uid, rid)
        if storage is None or storage["session_id"] != sid:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        if storage["layout"] == "project":
            root = Path(storage["project_path"])
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            try:
                fd = os.open(str(root), flags)
            except OSError as exc:
                raise MediaError("项目目录不存在或无法访问", code="workspace_unavailable", status=409) from exc
            return root, fd
        return self._directory(self._run_parts(uid, sid, rid), create=create)

    def run_path(self, uid: int, rid: str) -> Path:
        run = self.owned_run(uid, rid)
        return self._run_workspace_path(uid, run["session_id"], rid)

    def begin(self, uid: int, sid: str, title: str, skill_name: str | None = None, **request_context) -> dict:
        sess = db.repo.get_session(sid, uid)
        if sess is None:
            raise MediaError("会话不存在", code="session_not_found", status=404)
        layout = request_context.get("workspace_layout") or ("session" if request_context.get("kind") == "command" else "project")
        project_path = Path(sess["project_path"])
        if layout == "project" and not project_path.is_dir():
            raise MediaError("项目目录不存在或无法访问", code="workspace_unavailable", status=409)
        rid = uuid.uuid4().hex
        request_context.setdefault("workspace_layout", layout)
        try:
            run = db.repo.create_run(uid, sid, rid, public_text(title), skill_name, **request_context)
        except ValueError as exc:
            raise MediaError(str(exc), code="run_request_conflict", status=409) from exc
        if run.get("_existing"):
            return run
        if layout == "project":
            db.repo.touch_project(sess["project_id"])
            return {**run, "workspace": str(project_path), "project_id": sess["project_id"], "workspace_layout": layout}
        try:
            self.ensure_session(uid, sid)
            path, fd = self._run_directory(uid, sid, rid, create=True)
            os.close(fd)
        except OSError as exc:
            db.repo.append_run_event(uid, rid, "run_status", {"state": "failed"}, status="failed")
            raise MediaError("无法创建私有任务工作目录", code="workspace_unavailable", status=503) from exc
        return {**run, "workspace": str(path), "project_id": sess["project_id"], "workspace_layout": layout}

    def configure(self, config: dict, run: dict) -> None:
        config["_web_run_id"] = run["id"]
        config["_single_user_local"] = True
        if run.get("project_id"):
            config["_project_id"] = run["project_id"]
        config["_workspace_layout"] = run.get("workspace_layout") or "project"
        config["_project_root"] = run["workspace"]
        config["_worktree_cwd"] = run["workspace"]
        config["allowed_root"] = run["workspace"]
        from jjkingcode.skill.loader import load_skills
        skill_inputs_dir = self.base / "sessions" / str(config.get("_authenticated_user_id", 1)) / run["session_id"] / "skill_inputs"
        config["_readonly_roots"] = list(dict.fromkeys([
            *(str(Path(skill.file_path).resolve().parent)
              for skill in load_skills(project_root=run["workspace"])
              if skill.file_path and not skill.file_path.startswith("<")),
            str(skill_inputs_dir),
        ]))
        from jjkingcode.tools.bwrap import bwrap_configuration
        config["_bwrap_runner"] = bwrap_configuration()

    @staticmethod
    def _open_project_subdir(root: Path, *segments: str) -> tuple[Path, int]:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        cur_fd = os.open(str(root), flags)
        cur_path = root
        try:
            for seg in segments:
                try:
                    os.mkdir(seg, mode=0o755, dir_fd=cur_fd)
                except FileExistsError:
                    pass
                next_fd = os.open(seg, flags | getattr(os, "O_NOFOLLOW", 0), dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = next_fd
                cur_path = cur_path / seg
            return cur_path, cur_fd
        except Exception:
            os.close(cur_fd)
            raise

    @staticmethod
    def _safe_project_input_name(raw_name: str) -> str:
        name = Path(raw_name).name
        safe_base = re.sub(r"[\\/:*?\"<>|\x00-\x1f\x7f]", "_", name).strip() or "input"
        if len(safe_base) > 100:
            stem = Path(safe_base).stem[:80]
            suffix = Path(safe_base).suffix[:20]
            safe_base = f"{stem}{suffix}"
        return safe_base

    @staticmethod
    def _existing_file_sha256(directory_fd: int, filename: str) -> str | None:
        try:
            st = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not (stat.S_ISREG(st.st_mode) and st.st_nlink == 1):
            return None
        fd = os.open(filename, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as handle:
            while chunk := handle.read(512 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def ensure_project_outputs_dir(self, config: dict) -> str | None:
        project_root = config.get("_project_root")
        if not project_root or config.get("_workspace_layout", "project") != "project":
            return None
        _, fd = self._open_project_subdir(Path(project_root), PROJECT_WORKSPACE_DIR, "outputs")
        os.close(fd)
        return PROJECT_OUTPUTS_REL

    def mirror_pinned_inputs(self, config: dict, pinned_assets: list[dict]) -> list[str]:
        project_root = config.get("_project_root")
        if not project_root or config.get("_workspace_layout", "project") != "project" or not pinned_assets:
            return []
        _, directory_fd = self._open_project_subdir(Path(project_root), PROJECT_WORKSPACE_DIR, "inputs")
        mirrored: list[str] = []
        try:
            for asset in pinned_assets:
                meta = asset.get("metadata")
                if isinstance(meta, dict) and meta.get("purpose") == "map_packet" and meta.get("role") == "packet":
                    continue
                safe_base = self._safe_project_input_name(asset["filename"])
                expected_sha = asset.get("sha256")
                candidate = safe_base
                existing_sha = self._existing_file_sha256(directory_fd, candidate)
                if existing_sha is not None:
                    if existing_sha == expected_sha:
                        mirrored.append(f"{PROJECT_INPUTS_REL}/{candidate}")
                        continue
                    stem = Path(safe_base).stem[:70]
                    suffix = Path(safe_base).suffix[:20]
                    candidate = f"{stem}_{asset['id'][:6]}{suffix}"
                    alt_sha = self._existing_file_sha256(directory_fd, candidate)
                    if alt_sha is not None and alt_sha == expected_sha:
                        mirrored.append(f"{PROJECT_INPUTS_REL}/{candidate}")
                        continue
                src_path = Path(asset["path"])
                tmp_name = f".mirror-{uuid.uuid4().hex}.tmp"
                try:
                    out_fd = os.open(
                        tmp_name,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                        0o644,
                        dir_fd=directory_fd,
                    )
                    with src_path.open("rb") as src, os.fdopen(out_fd, "wb") as dst:
                        while chunk := src.read(512 * 1024):
                            dst.write(chunk)
                        dst.flush()
                        os.fsync(dst.fileno())
                    os.replace(tmp_name, candidate, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                    mirrored.append(f"{PROJECT_INPUTS_REL}/{candidate}")
                finally:
                    try:
                        os.unlink(tmp_name, dir_fd=directory_fd)
                    except FileNotFoundError:
                        pass
        finally:
            os.close(directory_fd)
        return mirrored

    def stage_inputs(self, config: dict, attachments: list[dict]) -> list[dict]:
        uid, sid, rid = identity(config)
        project_root = config.get("_project_root")
        if project_root and config.get("_workspace_layout", "project") == "project":
            inputs_root, directory_fd = self._open_project_subdir(Path(project_root), PROJECT_WORKSPACE_DIR, "inputs")
            manager = MediaManager(inputs_root)
            files = []
            try:
                for item in attachments:
                    attachment = item["attachment"]
                    safe_base = self._safe_project_input_name(attachment["filename"])
                    expected_sha = hashlib.sha256(item["data"]).hexdigest()
                    candidate = safe_base
                    existing_sha = self._existing_file_sha256(directory_fd, candidate)
                    if existing_sha == expected_sha:
                        files.append({"attachment_id": attachment["id"], "path": f"{PROJECT_INPUTS_REL}/{candidate}",
                                      "content_type": attachment["content_type"]})
                        continue
                    try:
                        os.stat(candidate, dir_fd=directory_fd, follow_symlinks=False)
                        exists = True
                    except FileNotFoundError:
                        exists = False
                    if exists or existing_sha is not None:
                        stem = Path(safe_base).stem[:70]
                        suffix = Path(safe_base).suffix[:20]
                        candidate = f"{stem}_{attachment['id'][:6]}{suffix}"
                        alt_sha = self._existing_file_sha256(directory_fd, candidate)
                        if alt_sha == expected_sha:
                            files.append({"attachment_id": attachment["id"], "path": f"{PROJECT_INPUTS_REL}/{candidate}",
                                          "content_type": attachment["content_type"]})
                            continue
                        try:
                            os.stat(candidate, dir_fd=directory_fd, follow_symlinks=False)
                            candidate = f"{stem}_{attachment['id'][:6]}_{rid[:6]}{suffix}"
                            try:
                                os.stat(candidate, dir_fd=directory_fd, follow_symlinks=False)
                                candidate = f"{stem}_{attachment['id'][:6]}_{uuid.uuid4().hex[:6]}{suffix}"
                            except FileNotFoundError:
                                pass
                        except FileNotFoundError:
                            pass
                    manager.write(candidate, item["data"], directory_fd=directory_fd)
                    files.append({"attachment_id": attachment["id"], "path": f"{PROJECT_INPUTS_REL}/{candidate}",
                                  "content_type": attachment["content_type"]})
            finally:
                os.close(directory_fd)
            return files

        _, fd = self._run_directory(uid, sid, rid)
        try:
            try:
                os.mkdir("inputs", mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
        finally:
            os.close(fd)
        root, directory_fd = self._directory((*self._run_parts(uid, sid, rid), "inputs"))
        manager = MediaManager(root)
        files = []
        try:
            for item in attachments:
                attachment = item["attachment"]
                filename = re.sub(r"[^\w.\-]", "_", attachment["filename"])[-100:] or "input"
                name = attachment["id"] + "_" + filename
                manager.write(name, item["data"], directory_fd=directory_fd)
                files.append({"attachment_id": attachment["id"], "path": "inputs/" + name,
                              "content_type": attachment["content_type"]})
        finally:
            os.close(directory_fd)
        return files

    def event(self, uid: int, rid: str, event_type: str, data: dict, *, status=None):
        fields = _EVENT_FIELDS.get(event_type)
        if fields is None:
            return None
        # Persist structure, not arbitrary tool inputs/results, thinking or credentials.
        safe = {}
        for key in fields:
            if key not in data:
                continue
            value = data[key]
            if isinstance(value, (bool, int)):
                safe[key] = value
            elif isinstance(value, str):
                safe[key] = public_text(value, 240)
        return db.repo.append_run_event(uid, rid, event_type, safe, status=status)

    def owned_run(self, uid: int, rid: str) -> dict:
        run = db.repo.get_run_info(uid, rid)
        if run is None:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        return run

    def get_run(self, uid: int, rid: str, *, after=0):
        run = db.repo.get_run(uid, rid, after=after)
        if run is None:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        run["artifacts"] = db.repo.list_artifacts(uid, run_id=rid, limit=100)
        if run.get("kind") == "command":
            request = db.repo.get_run_request(uid, rid) or {}
            run["execution"] = {key: request.get(key) for key in ("path", "runtime", "timeout")}
            run["input_manifest"] = [{key: item.get(key) for key in ("path", "kind", "size_bytes", "sha256")}
                                     for item in request.get("manifest", [])]
        return run

    def _lock(self, uid: int, rid: str):
        key = (str(self.base), uid, rid)
        with _lock_guard:
            lock = _locks.get(key)
            if lock is None:
                lock = _RunLock()
                _locks[key] = lock
            return lock

    def _file_path(self, uid: int, sid: str, rid: str, value: str, *, directory=False) -> str:
        relative = relative_path(value, directory=directory)
        if any(part.lower() in _CREDENTIAL_NAMES or part.lower().startswith(".env.")
               for part in Path(relative).parts):
            raise MediaError("凭据、版本库或平台内部文件不可作为工作文件访问", code="workspace_path_denied", status=403)
        from jjkingcode.tools.security import _check_path_allowed
        root = self._run_workspace_path(uid, sid, rid)
        if _check_path_allowed(str(root / relative), {"allowed_root": str(root)}):
            raise MediaError("工作文件路径不可访问", code="workspace_path_denied", status=403)
        return relative

    @contextmanager
    def _file_parent(self, uid: int, sid: str, rid: str, relative: str, *, create=False):
        relative = self._file_path(uid, sid, rid, relative)
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            _, fd = self._run_directory(uid, sid, rid)
        except OSError as exc:
            raise MediaError("任务工作目录不可用", code="workspace_unavailable", status=410) from exc
        try:
            path = Path(relative)
            for part in path.parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd, path.name
        except OSError as exc:
            raise MediaError("工作文件不存在或路径不安全", code="artifact_path_denied", status=403) from exc
        finally:
            os.close(fd)

    def _read_file(self, uid: int, sid: str, rid: str, relative: str, *, limit: int, allow_empty=True) -> bytes:
        with self._file_parent(uid, sid, rid, relative) as (fd, name):
            source_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
            with os.fdopen(source_fd, "rb") as source:
                before = os.fstat(source.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise MediaError("只允许访问普通文件，不接受链接或设备", code="artifact_path_denied", status=403)
                if before.st_size > limit or not allow_empty and before.st_size == 0:
                    raise MediaError("文件为空或超过配置的大小限制", code="artifact_too_large", status=413)
                data = source.read(limit + 1)
                after = os.fstat(source.fileno())
                if len(data) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != \
                        (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise MediaError("文件仍在变化，请等待写入完成", code="artifact_changed", status=409)
                return data

    def _source(self, uid: int, sid: str, rid: str, relative: str) -> bytes:
        return self._read_file(uid, sid, rid, relative, limit=self.max_bytes, allow_empty=False)

    def publish(self, config: dict, file_path: str, title: str = "", *, review_metadata=None,
                scope_key: str | None = None, provenance: dict | None = None) -> dict:
        uid, sid, rid = identity(config)
        run = self.owned_run(uid, rid)
        if run["session_id"] != sid or run["status"] not in {"running", "waiting_approval"}:
            raise MediaError("当前任务不能发布工件", code="run_not_active", status=409)
        cancel_check = config.get("_cancel_check")
        if callable(cancel_check) and cancel_check():
            raise MediaError("任务正在停止，不再发布新工件", code="run_stopping", status=409)
        data = self._source(uid, sid, rid, file_path)
        review = review_metadata(data) if review_metadata is not None else None
        artifact, created = self._publish_bytes(uid, rid, file_path, data, title, cancelled=cancel_check,
                                               review=review, scope_key=scope_key, provenance=provenance)
        if created:
            from jjkingcode.core import runtime
            callback = runtime.get_ctx(config).on_artifact
            if callback is not None:
                callback({**artifact, "tool_call_id": config.get("_tool_call_id", "")})
        return {"status": "published", **artifact}

    def _artifact_directory(self, uid: int, sid: str, layout: str, *, create=False):
        if layout in {"session", "project"}:
            parts = ("sessions", str(uid), sid, "artifacts")
        elif layout == "legacy":
            parts = ("artifacts",)
        else:
            raise MediaError("工件存储版本不支持", code="artifact_unavailable", status=409)
        return self._directory(parts, create=create)

    def _publish_bytes(self, uid: int, rid: str, file_path: str, data: bytes,
                       title: str = "", *, allow_finished=False, cancelled=None, review=None,
                       scope_key=None, provenance=None):
        filename = re.sub(r"[\x00-\x1f\x7f]", "_", Path(file_path).name)[:240]
        content_type, kind, metadata = artifact_preview.describe(filename, data)
        if provenance:
            metadata['provenance'] = provenance
        if review is not None:
            if kind != "workbook":
                raise MediaError("审阅成果必须是有效XLSX", code="invalid_workbook_review", status=409)
            metadata["workbook_review"] = review
        resources = []
        if kind == "viz":
            from .viz_service import VizService
            prepared = VizService(self).prepare(uid, rid, data)
            resources = prepared.resources
            metadata.update(_viz_document=prepared.document, bundle_sha256=prepared.bundle_sha256,
                            resource_count=len(resources))
        if title:
            metadata["title"] = public_text(title)
        if allow_finished:
            metadata["origin"] = "user_publish"
        artifact_id = uuid.uuid4().hex
        storage_name = artifact_id + ".bin"
        storage = db.repo.run_storage(uid, rid)
        if storage is None:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        _, storage_fd = self._artifact_directory(uid, storage["session_id"], storage["layout"], create=True)
        staged, keep = [], False
        try:
            total = len(data) + sum(item["size_bytes"] for item in resources)
            if total > self.max_bytes:
                raise MediaError("可视化及依赖合计超过单工件上限", code="artifact_too_large", status=413)
            if hasattr(os, "fstatvfs"):
                disk = os.fstatvfs(storage_fd)
                if disk.f_bavail * disk.f_frsize < total + 16 * 1024 * 1024:
                    raise MediaError("发布工件磁盘空间不足", code="artifact_storage_full", status=507)
            self.storage.write(storage_name, data, directory_fd=storage_fd)
            staged.append(storage_name)
            rows = []
            for resource in resources:
                name = resource["asset_id"] + ".bin"
                self.storage.write(name, resource["data"], directory_fd=storage_fd)
                staged.append(name)
                rows.append({key: resource[key] for key in ("asset_id", "filename", "content_type", "kind", "size_bytes", "sha256")})
                rows[-1]["storage_name"] = name
            os.fsync(storage_fd)
            if callable(cancelled) and cancelled():
                raise MediaError("任务正在停止，未发布工件", code="run_stopping", status=409)
            artifact = db.repo.create_artifact(uid, rid, artifact_id=artifact_id, filename=filename,
                content_type=content_type, kind=kind, size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), storage_name=storage_name,
                metadata=metadata, allow_finished=allow_finished, storage_layout=storage["layout"],
                resources=rows, scope_key=scope_key)
            keep = artifact["id"] == artifact_id
        finally:
            try:
                if not keep:
                    for name in staged:
                        try:
                            os.unlink(name, dir_fd=storage_fd)
                        except FileNotFoundError:
                            pass
                    os.fsync(storage_fd)
            finally:
                os.close(storage_fd)
        return artifact, keep

    def list_files(self, uid: int, rid: str, directory: str = "") -> dict:
        run = self.owned_run(uid, rid)
        directory = self._file_path(uid, run["session_id"], rid, directory, directory=True)
        probe = directory + "/.listing" if directory else ".listing"
        entries = []
        with self._file_parent(uid, run["session_id"], rid, probe) as (fd, _):
            with os.scandir(fd) as listing:
                for item in listing:
                    if item.name in _NOISE_DIRS:
                        continue
                    if len(entries) >= 500:
                        return {"path": directory, "entries": sorted(entries, key=lambda row: (row["kind"] != "directory", row["name"])),
                                "truncated": True, "editable": run["editable"]}
                    path = directory + "/" + item.name if directory else item.name
                    try:
                        info = item.stat(follow_symlinks=False)
                        kind = "directory" if stat.S_ISDIR(info.st_mode) else "file"
                        readable = stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                        self._file_path(uid, run["session_id"], rid, path, directory=kind == "directory")
                    except (OSError, MediaError):
                        info, kind, readable = None, "unavailable", False
                    entries.append({"name": item.name, "path": path, "kind": kind,
                                    "size_bytes": info.st_size if info and kind == "file" else None,
                                    "readable": readable})
        return {"path": directory, "entries": sorted(entries, key=lambda row: (row["kind"] != "directory", row["name"])),
                "truncated": False, "editable": run["editable"]}

    def read_file(self, uid: int, rid: str, path: str, *, binary=False, max_bytes: int | None = None) -> dict:
        run = self.owned_run(uid, rid)
        path = self._file_path(uid, run["session_id"], rid, path)
        limit = self.max_bytes if max_bytes is None else min(self.max_bytes, max_bytes)
        if type(limit) is not int or limit < 1:
            raise ValueError('read limit must be a positive integer')
        data = self._read_file(uid, run["session_id"], rid, path, limit=limit)
        result = {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        if binary:
            return {**result, "data": data}
        text = None
        if len(data) <= TEXT_EDIT_BYTES and b"\0" not in data:
            try:
                text = data.decode("utf-8")
            except UnicodeError:
                pass
        return {**result, "text": text, "editable": run["editable"] and text is not None,
                "reason": "" if text is not None else "仅支持1 MiB以内的UTF-8文本编辑；此文件可下载或发布。"}

    def save_file(self, uid: int, rid: str, path: str, text: str, expected_sha256: str | None) -> dict:
        expected_sha256 = content_hash(expected_sha256, optional=True)
        if not isinstance(text, str) or "\0" in text:
            raise MediaError("文件内容须为无NUL字符的UTF-8文本", status=400)
        try:
            data = text.encode("utf-8")
        except UnicodeError as exc:
            raise MediaError("文件内容不是有效UTF-8文本", status=400) from exc
        if len(data) > TEXT_EDIT_BYTES:
            raise MediaError("可编辑文本不能超过1 MiB", status=413)
        with self._lock(uid, rid):
            run = self.owned_run(uid, rid)
            if not run["editable"]:
                raise MediaError("运行中或停止未确认的工作目录只读；请在新任务副本中编辑", code="workspace_readonly", status=409)
            path = self._file_path(uid, run["session_id"], rid, path)
            with self._file_parent(uid, run["session_id"], rid, path, create=True) as (fd, name):
                try:
                    os.stat(name, dir_fd=fd, follow_symlinks=False)
                    exists = True
                except FileNotFoundError:
                    exists = False
                if exists:
                    current = self._read_file(uid, run["session_id"], rid, path, limit=TEXT_EDIT_BYTES)
                    try:
                        current.decode("utf-8")
                    except UnicodeError as exc:
                        raise MediaError("二进制文件不可通过文本编辑器覆盖", status=415) from exc
                    if b"\0" in current:
                        raise MediaError("二进制文件不可通过文本编辑器覆盖", status=415)
                    if hashlib.sha256(current).hexdigest() != expected_sha256:
                        raise MediaError("文件已被修改，请重新读取并合并；未覆盖当前版本", code="file_version_conflict", status=409)
                elif expected_sha256 is not None:
                    raise MediaError("原文件已不存在，请重新读取", code="file_version_conflict", status=409)
                temporary = ".save-" + uuid.uuid4().hex
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                     | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=fd)
                try:
                    with os.fdopen(descriptor, "wb") as target:
                        target.write(data)
                        target.flush()
                        os.fsync(target.fileno())
                    if exists:
                        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                    else:
                        try:
                            os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                        except FileExistsError as exc:
                            raise MediaError("目标已被创建，未覆盖", code="file_version_conflict", status=409) from exc
                    os.fsync(fd)
                finally:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except FileNotFoundError:
                        pass
        return {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data), "saved": True}

    def import_file(self, uid: int, rid: str, path: str, source, size_bytes: int, sha256: str) -> dict:
        content_hash(sha256)
        if not 0 < size_bytes <= self.max_bytes:
            raise MediaError("文件超过当前任务工作区的复制上限，请改为引用读取", status=413)
        with self._lock(uid, rid):
            run = self.owned_run(uid, rid)
            if not run["editable"]:
                raise MediaError("只能将文件复制到已结束且停止已确认的任务", code="workspace_readonly", status=409)
            path = self._file_path(uid, run["session_id"], rid, path)
            with self._file_parent(uid, run["session_id"], rid, path, create=True) as (directory, name):
                temporary = ".import-" + uuid.uuid4().hex
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                     | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory)
                try:
                    checksum, total = hashlib.sha256(), 0
                    with os.fdopen(descriptor, "wb") as output:
                        while data := source.read(512 * 1024):
                            total += len(data)
                            if total > size_bytes:
                                raise MediaError("源文件大小已变化", code="input_version_conflict", status=409)
                            checksum.update(data)
                            output.write(data)
                        if total != size_bytes or checksum.hexdigest() != sha256:
                            raise MediaError("源文件版本已变化，未复制", code="input_version_conflict", status=409)
                        output.flush()
                        os.fsync(output.fileno())
                    try:
                        os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                    except FileExistsError as exc:
                        raise MediaError("目标文件已存在，未覆盖；请另选名称", code="file_version_conflict", status=409) from exc
                    os.fsync(directory)
                finally:
                    os.unlink(temporary, dir_fd=directory)
                    os.fsync(directory)
        return {"path": path, "sha256": sha256, "size_bytes": size_bytes, "saved": True}

    def publish_file(self, uid: int, rid: str, path: str, expected_sha256: str, title="") -> dict:
        content_hash(expected_sha256)
        with self._lock(uid, rid):
            run = self.owned_run(uid, rid)
            if not run["editable"]:
                raise MediaError("请等待任务结束并确认进程停止后再发布", code="workspace_readonly", status=409)
            data = self._source(uid, run["session_id"], rid, path)
            if hashlib.sha256(data).hexdigest() != expected_sha256:
                raise MediaError("文件版本已变化，请重新读取后发布", code="file_version_conflict", status=409)
            artifact, _ = self._publish_bytes(uid, rid, path, data, title, allow_finished=True)
        return {"status": "published", **artifact}

    def _expand_inputs(self, uid: int, sid: str, rid: str, paths: list[str]) -> list[tuple[str, str]]:
        found = {}
        pending = list(paths)
        visited = set()
        while pending:
            path = self._file_path(uid, sid, rid, pending.pop())
            if path in visited:
                continue
            visited.add(path)
            if len(visited) > SNAPSHOT_FILES * 2:
                raise MediaError("输入目录项过多，请缩小选择范围", status=413)
            with self._file_parent(uid, sid, rid, path) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    found[path] = "directory"
                    child = os.open(name, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                    | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                    try:
                        with os.scandir(child) as listing:
                            for entry in listing:
                                if len(pending) + len(visited) > SNAPSHOT_FILES * 2:
                                    raise MediaError("输入目录项过多，请缩小选择范围", status=413)
                                pending.append(path + "/" + entry.name)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    found[path] = "file"
                else:
                    raise MediaError("输入包含链接或非普通文件，未创建执行快照", code="artifact_path_denied", status=403)
                if len(found) > SNAPSHOT_FILES:
                    raise MediaError("输入快照最多1000个文件或目录", status=413)
        return sorted(found.items())

    def freeze_interaction_inputs(self, uid: int, rid: str, inputs: list[dict]) -> dict | None:
        """Freeze only declared media inputs; data/map references are already versioned."""
        selected = [item for item in inputs if item.get('attachment_id')]
        if not selected:
            return None
        with self._lock(uid, rid):
            source = self.owned_run(uid, rid)
            sid = source['session_id']
            if source['status'] != 'running' or len(selected) > SNAPSHOT_FILES:
                raise MediaError('来源任务已停止或输入过多', code='input_snapshot_unavailable', status=409)
            contents, total = [], 0
            for item in selected:
                path = self._file_path(uid, sid, rid, item['path'])
                data = self._read_file(uid, sid, rid, path, limit=min(self.max_bytes, SNAPSHOT_BYTES))
                total += len(data)
                if total > SNAPSHOT_BYTES:
                    raise MediaError('交互原附件快照超过64 MiB', status=413)
                contents.append((item, path, data))
            for _, path, data in contents:
                if self._read_file(uid, sid, rid, path, limit=min(self.max_bytes, SNAPSHOT_BYTES)) != data:
                    raise MediaError('交互输入仍在变化', code='input_snapshot_changed', status=409)
            _, fd = self._directory(('snapshots', str(uid), sid, rid), create=True)
            manager = MediaManager(self.base / 'snapshots', SNAPSHOT_BYTES)
            manifest, files = [], []
            try:
                for item, path, data in contents:
                    name = uuid.uuid4().hex + '.bin' if data else None
                    if name:
                        manager.write(name, data, directory_fd=fd)
                    version = {'path': path, 'kind': 'file', 'size_bytes': len(data),
                               'sha256': hashlib.sha256(data).hexdigest()}
                    manifest.append({**version, 'storage_name': name})
                    files.append({**version, 'attachment_id': item['attachment_id'],
                                  'content_type': item.get('content_type', 'application/octet-stream')})
            finally:
                os.close(fd)
            return {'source_run_id': rid, 'manifest': manifest, 'files': files}

    def snapshot_inputs(self, uid: int, source_rid: str, target: dict, paths: list[str],
                        entry: str, expected_sha256: str) -> list[dict]:
        with self._lock(uid, source_rid):
            source = self.owned_run(uid, source_rid)
            if source["session_id"] != target["session_id"] or source["status"] not in {"completed", "failed", "cancelled", "interrupted"}:
                raise MediaError("只能复制同一会话中已结束或中断任务的输入", status=409)
            sid = source["session_id"]
            selected = self._expand_inputs(uid, sid, source_rid, paths)
            contents, total = {}, 0
            for path, kind in selected:
                data = self._read_file(uid, sid, source_rid, path, limit=min(self.max_bytes, SNAPSHOT_BYTES)) if kind == "file" else None
                total += len(data) if data is not None else 0
                if total > SNAPSHOT_BYTES:
                    raise MediaError("执行输入快照合计不能超过64 MiB", status=413)
                contents[path] = data
            if not isinstance(contents.get(entry), bytes) or hashlib.sha256(contents[entry]).hexdigest() != expected_sha256:
                raise MediaError("入口文件版本已变化，请重新读取后运行", code="file_version_conflict", status=409)
            if selected != self._expand_inputs(uid, sid, source_rid, paths) or any(
                    self._read_file(uid, sid, source_rid, path, limit=min(self.max_bytes, SNAPSHOT_BYTES)) != data
                    for path, data in contents.items() if data is not None):
                raise MediaError("复制期间输入发生变化，未启动执行", code="file_version_conflict", status=409)
            _, fd = self._directory(("snapshots", str(uid), sid, target["id"]), create=True)
            manager = MediaManager(self.base / "snapshots", SNAPSHOT_BYTES)
            manifest = []
            try:
                for path, data in contents.items():
                    name = uuid.uuid4().hex + ".bin" if data else None
                    if name:
                        manager.write(name, data, directory_fd=fd)
                    manifest.append({"path": path, "kind": "directory" if data is None else "file",
                                     "size_bytes": len(data) if data is not None else 0,
                                     "sha256": hashlib.sha256(data or b"").hexdigest(), "storage_name": name})
            finally:
                os.close(fd)
        self.restore_inputs(uid, target, manifest, snapshot_run_id=target["id"])
        return manifest

    def read_frozen_file(self, uid, source_id, item):
        """Read a trusted manifest entry, never from its mutable working copy."""
        source = self.owned_run(uid, source_id)
        if item.get('kind') != 'file' or not 0 <= item['size_bytes'] <= SNAPSHOT_BYTES:
            raise MediaError('冻结输入文件不可用', code='input_snapshot_unavailable', status=409)
        try:
            _, fd = self._directory(('snapshots', str(uid), source['session_id'], source_id))
            try:
                manager = MediaManager(self.base / 'snapshots', SNAPSHOT_BYTES)
                data = manager.read(item['storage_name'], directory_fd=fd) if item['storage_name'] else b''
            finally:
                os.close(fd)
        except OSError as exc:
            raise MediaError('原始输入快照不可用', code='input_snapshot_unavailable', status=409) from exc
        if len(data) != item['size_bytes'] or hashlib.sha256(data).hexdigest() != item['sha256']:
            raise MediaError('执行输入快照校验失败', code='input_snapshot_changed', status=409)
        return data

    def fork_inputs(self, uid, target, manifest, source_id, path, replace):
        """Freeze a derived input set with exactly one file rewritten."""
        source = self.owned_run(uid, source_id)
        sid, rid = target['session_id'], target['id']
        if source['session_id'] != sid or len(manifest) > SNAPSHOT_FILES \
                or sum(item['path'] == path and item['kind'] == 'file' for item in manifest) != 1:
            raise MediaError('无法派生所选择的输入文件', code='input_snapshot_unavailable', status=409)
        _, fd = self._directory(('snapshots', str(uid), sid, rid), create=True)
        manager = MediaManager(self.base / 'snapshots', SNAPSHOT_BYTES)
        derived, total = [], 0
        try:
            for item in manifest:
                if item['kind'] == 'directory':
                    derived.append(item.copy())
                    continue
                data = self.read_frozen_file(uid, source_id, item)
                if item['path'] == path:
                    data = replace(data)
                total += len(data)
                if total > SNAPSHOT_BYTES:
                    raise MediaError('修改后快照超过64 MiB', code='document_too_large', status=413)
                name = uuid.uuid4().hex + '.bin' if data else None
                if name:
                    manager.write(name, data, directory_fd=fd)
                derived.append({**item, 'storage_name': name, 'size_bytes': len(data),
                                'sha256': hashlib.sha256(data).hexdigest()})
        except Exception:
            for item in derived:
                if item['storage_name']:
                    os.unlink(item['storage_name'], dir_fd=fd)
            raise
        finally:
            os.close(fd)
        self.restore_inputs(uid, target, derived, snapshot_run_id=rid)
        return derived

    def restore_inputs(self, uid: int, target: dict, manifest: list[dict], *, snapshot_run_id: str) -> None:
        source = self.owned_run(uid, snapshot_run_id)
        if source["session_id"] != target["session_id"] or not isinstance(manifest, list) or not 1 <= len(manifest) <= SNAPSHOT_FILES:
            raise MediaError("执行输入快照不可用", status=409)
        try:
            _, fd = self._directory(("snapshots", str(uid), source["session_id"], snapshot_run_id))
        except OSError as exc:
            raise MediaError("原始输入快照目录不可用，请从工作文件明确发起新运行", code="input_snapshot_unavailable", status=409) from exc
        manager = MediaManager(self.base / "snapshots", SNAPSHOT_BYTES)
        target_storage = db.repo.run_storage(uid, target["id"]) or {}
        allow_overwrite = target_storage.get("layout") == "project"
        try:
            total = 0
            for item in manifest:
                if not isinstance(item, dict) or item.get("kind") not in {"file", "directory"}:
                    raise MediaError("执行输入清单无效", code="input_snapshot_changed", status=409)
                path = self._file_path(uid, target["session_id"], target["id"], item["path"])
                if item["kind"] == "directory":
                    with self._file_parent(uid, target["session_id"], target["id"], path + "/.directory", create=True):
                        pass
                    continue
                data = manager.read(item["storage_name"], directory_fd=fd) if item["storage_name"] else b""
                total += len(data)
                if total > SNAPSHOT_BYTES or len(data) != item["size_bytes"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise MediaError("执行输入快照校验失败", code="input_snapshot_changed", status=409)
                with self._file_parent(uid, target["session_id"], target["id"], path, create=True) as (target_fd, name):
                    try:
                        descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                             | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=target_fd)
                    except FileExistsError:
                        if not allow_overwrite:
                            raise
                        existing_fd = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                              | getattr(os, "O_NONBLOCK", 0), dir_fd=target_fd)
                        try:
                            info = os.fstat(existing_fd)
                            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                                raise MediaError("目标路径不是普通文件", code="artifact_path_denied", status=403)
                            existing = os.read(existing_fd, SNAPSHOT_BYTES + 1)
                        finally:
                            os.close(existing_fd)
                        if existing == data:
                            continue
                        tmp_name = f".restore_{uuid.uuid4().hex}.tmp"
                        tmp_desc = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                           | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=target_fd)
                        try:
                            with os.fdopen(tmp_desc, "wb") as output:
                                output.write(data)
                                output.flush()
                                os.fsync(output.fileno())
                            os.replace(tmp_name, name, src_dir_fd=target_fd, dst_dir_fd=target_fd)
                        except Exception:
                            try:
                                os.unlink(tmp_name, dir_fd=target_fd)
                            except OSError:
                                pass
                            raise
                        continue
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(data)
                        output.flush()
                        os.fsync(output.fileno())
        finally:
            os.close(fd)

    def open_artifact(self, uid: int, artifact_id: str):
        artifact = db.repo.get_artifact(uid, artifact_id, internal=True)
        if artifact is None:
            raise MediaError("工件不存在", code="artifact_not_found", status=404)
        return self._open_snapshot(uid, artifact)

    def open_resource(self, uid: int, artifact_id: str, resource_id: str):
        resource = db.repo.get_artifact_resource(uid, artifact_id, resource_id)
        if resource is None:
            raise MediaError("工件资源不存在", code="artifact_not_found", status=404)
        return self._open_snapshot(uid, resource)

    def _open_snapshot(self, uid: int, artifact: dict):
        name = artifact.pop("storage_name")
        self.storage._path(name)
        source = None
        try:
            _, directory = self._artifact_directory(uid, artifact["session_id"], artifact.pop("storage_layout", "legacy"))
            try:
                descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                     | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
            finally:
                os.close(directory)
            source = os.fdopen(descriptor, "rb")
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 < before.st_size <= self.max_bytes \
                    or before.st_size != artifact["size_bytes"]:
                raise MediaError("工件文件大小或类型无效", code="artifact_changed", status=409)
            checksum = hashlib.sha256()
            while data := source.read(512 * 1024):
                checksum.update(data)
            after = os.fstat(source.fileno())
            if checksum.hexdigest() != artifact["sha256"] or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != \
                    (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise MediaError("工件快照校验失败", code="artifact_changed", status=409)
            source.seek(0)
            return artifact, source
        except Exception as exc:
            if source is not None:
                source.close()
            if isinstance(exc, OSError):
                raise MediaError("工件文件不可用", code="artifact_unavailable", status=410) from exc
            raise

    def artifact(self, uid: int, artifact_id: str, *, read=False) -> dict:
        if read:
            artifact, source = self.open_artifact(uid, artifact_id)
            with source:
                data = source.read(self.max_bytes + 1)
            if len(data) != artifact["size_bytes"] or hashlib.sha256(data).hexdigest() != artifact["sha256"]:
                raise MediaError("工件快照校验失败", code="artifact_changed", status=409)
            return {**artifact, "data": data}
        artifact = db.repo.get_artifact(uid, artifact_id)
        if artifact is None:
            raise MediaError("工件不存在", code="artifact_not_found", status=404)
        return artifact

    def preview(self, uid: int, artifact_id: str) -> dict:
        from .preview_service import PreviewService
        return PreviewService(self).artifact(uid, artifact_id)
