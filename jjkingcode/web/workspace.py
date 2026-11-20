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
from .run_requests import content_hash, relative_path


TEXT_EDIT_BYTES = 1024 * 1024
SNAPSHOT_BYTES = 64 * 1024 * 1024
SNAPSHOT_FILES = 1000
_CREDENTIAL_NAMES = {".env", ".netrc", ".pgpass", ".ssh", ".aws", ".gnupg", ".kube",
                     ".docker", ".git", "id_rsa", "id_ed25519", "id_dsa", "credentials", "secrets.json"}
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
    if config.get("_command_surface") != "web" or not isinstance(uid, int) or isinstance(uid, bool) or uid < 1 \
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
        self.max_bytes = min(max(int(max_bytes), 1), 512 * 1024 * 1024)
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
        for role in ("skill_inputs", "skill_outputs", "artifacts"):
            _, fd = self._directory(("sessions", str(uid), sid, role), create=True)
            os.close(fd)
        return self.base / "sessions" / str(uid) / sid

    def _run_parts(self, uid: int, sid: str, rid: str) -> tuple[str, ...]:
        storage = db.repo.run_storage(uid, rid)
        if storage is None or storage["session_id"] != sid:
            raise MediaError("任务不存在", code="run_not_found", status=404)
        if storage["layout"] == "session":
            return ("sessions", str(uid), sid, "skill_outputs", rid)
        if storage["layout"] == "legacy":
            return ("workspaces", str(uid), sid, rid)
        raise MediaError("任务目录版本不支持", code="workspace_unavailable", status=409)

    def _run_directory(self, uid: int, sid: str, rid: str, *, create=False):
        return self._directory(self._run_parts(uid, sid, rid), create=create)

    def run_path(self, uid: int, rid: str) -> Path:
        run = self.owned_run(uid, rid)
        return self.base.joinpath(*self._run_parts(uid, run["session_id"], rid))

    def begin(self, uid: int, sid: str, title: str, skill_name: str | None = None, **request_context) -> dict:
        rid = uuid.uuid4().hex
        request_context.setdefault("workspace_layout", "session")
        try:
            run = db.repo.create_run(uid, sid, rid, public_text(title), skill_name, **request_context)
        except ValueError as exc:
            raise MediaError(str(exc), code="run_request_conflict", status=409) from exc
        if run.get("_existing"):
            return run
        try:
            self.ensure_session(uid, sid)
            path, fd = self._run_directory(uid, sid, rid, create=True)
            os.close(fd)
        except OSError as exc:
            db.repo.append_run_event(uid, rid, "run_status", {"state": "failed"}, status="failed")
            raise MediaError("无法创建私有任务工作目录", code="workspace_unavailable", status=503) from exc
        return {**run, "workspace": str(path)}

    def configure(self, config: dict, run: dict) -> None:
        config["_web_run_id"] = run["id"]
        config["_worktree_cwd"] = run["workspace"]
        config["allowed_root"] = run["workspace"]
        from jjkingcode.skill.loader import load_skills
        config["_readonly_roots"] = list(dict.fromkeys(
            str(Path(skill.file_path).resolve().parent)
            for skill in load_skills() if skill.file_path and not skill.file_path.startswith("<")
        ))
        uid = config.get("_authenticated_user_id")
        if isinstance(uid, int) and not isinstance(uid, bool):
            root = self.ensure_session(uid, run["session_id"])
            config["_readonly_roots"].append(str(root / "skill_inputs"))
        from jjkingcode.tools.bwrap import bwrap_configuration
        config["_bwrap_runner"] = bwrap_configuration()

    def stage_inputs(self, config: dict, attachments: list[dict]) -> list[dict]:
        uid, sid, rid = identity(config)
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
        root = self.base.joinpath(*self._run_parts(uid, sid, rid))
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

    def publish(self, config: dict, file_path: str, title: str = "") -> dict:
        uid, sid, rid = identity(config)
        run = self.owned_run(uid, rid)
        if run["session_id"] != sid or run["status"] not in {"running", "waiting_approval"}:
            raise MediaError("当前任务不能发布工件", code="run_not_active", status=409)
        cancel_check = config.get("_cancel_check")
        if callable(cancel_check) and cancel_check():
            raise MediaError("任务正在停止，不再发布新工件", code="run_stopping", status=409)
        data = self._source(uid, sid, rid, file_path)
        artifact, created = self._publish_bytes(uid, rid, file_path, data, title, cancelled=cancel_check)
        if created:
            from jjkingcode.core import runtime
            callback = runtime.get_ctx(config).on_artifact
            if callback is not None:
                callback({**artifact, "tool_call_id": config.get("_tool_call_id", "")})
        return {"status": "published", **artifact}

    def _artifact_directory(self, uid: int, sid: str, layout: str, *, create=False):
        if layout == "session":
            parts = ("sessions", str(uid), sid, "artifacts")
        elif layout == "legacy":
            parts = ("artifacts",)
        else:
            raise MediaError("工件存储版本不支持", code="artifact_unavailable", status=409)
        return self._directory(parts, create=create)

    def _publish_bytes(self, uid: int, rid: str, file_path: str, data: bytes,
                       title: str = "", *, allow_finished=False, cancelled=None):
        filename = re.sub(r"[\x00-\x1f\x7f]", "_", Path(file_path).name)[:240]
        content_type, kind, metadata = artifact_preview.describe(filename, data)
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
                metadata=metadata, allow_finished=allow_finished, storage_layout=storage["layout"], resources=rows)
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

    def restore_inputs(self, uid: int, target: dict, manifest: list[dict], *, snapshot_run_id: str) -> None:
        source = self.owned_run(uid, snapshot_run_id)
        if source["session_id"] != target["session_id"] or not isinstance(manifest, list) or not 1 <= len(manifest) <= SNAPSHOT_FILES:
            raise MediaError("执行输入快照不可用", status=409)
        try:
            _, fd = self._directory(("snapshots", str(uid), source["session_id"], snapshot_run_id))
        except OSError as exc:
            raise MediaError("原始输入快照目录不可用，请从工作文件明确发起新运行", code="input_snapshot_unavailable", status=409) from exc
        manager = MediaManager(self.base / "snapshots", SNAPSHOT_BYTES)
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
                    descriptor = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                         | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=target_fd)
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
