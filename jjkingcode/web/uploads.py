"""Owned resumable transfers; publishing never bypasses attachment review.

Every request carries one bounded chunk. Assembly streams those private chunks;
this does not turn the HTTP middleware into an unbounded streaming upload path.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid

from jjkingcode.common.media import MediaError, MediaManager
from . import db
from .attachment_routes import get_attachments
from .attachments import MAX_BYTES, attachment_size_limit, validate_attachment
from .file_paths import asset_name, asset_parts
from .run_requests import digest
from .upload_protocol import DataAssetInfo, UploadCreate, UploadedAttachment, UploadInfo, UploadReply
from .workspace import Workspace, _CREDENTIAL_NAMES

CHUNK_BYTES = 750 * 1024
UPLOAD_TTL = 30 * 60
ACTIVE_UPLOADS = 4
MEDIA_TEMP_BYTES = 256 * 1024 * 1024
DATA_TEMP_BYTES = 256 * 1024 * 1024
GLOBAL_TEMP_BYTES = 1024 * 1024 * 1024
_ACTIVE = {"uploading", "finalizing"}
_MANAGED_FILE = re.compile(r"^(?:part_[0-9]{4}|assemble_[a-f0-9]{32}|write_[a-f0-9]{32})$")
logger = logging.getLogger("jjkingcode.web.uploads")


def validate_data_name(filename: str, content_type: str) -> str:
    if not filename or len(filename) > 240 or Path(filename).name != filename or "\\" in filename \
            or filename in {".", ".."} or any(ord(char) < 32 or ord(char) == 127 for char in filename):
        raise MediaError("请提供不含目录的有效文件名", status=400)
    if filename.lower() in _CREDENTIAL_NAMES or filename.lower().startswith(".env."):
        raise MediaError("凭据和平台内部文件不能通过资料上传", code="upload_path_denied", status=403)
    if not content_type or len(content_type) > 160 or not content_type.isascii() \
            or any(ord(char) < 32 or ord(char) == 127 for char in content_type):
        raise MediaError("无效文件类型", status=400)
    mime = content_type.split(";", 1)[0].strip().lower()
    if not re.fullmatch(r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", mime):
        raise MediaError("无效文件类型", status=400)
    return mime


@contextmanager
def _regular_file(directory: int, name: str, limit: int):
    descriptor = None
    try:
        descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise MediaError("上传文件类型或大小无效", code="upload_file_invalid", status=409)
        source = os.fdopen(descriptor, "rb")
        descriptor = None
        try:
            yield source, info
        finally:
            source.close()
    except OSError as exc:
        raise MediaError("上传文件不可用，请核实状态后重试", code="upload_file_unavailable", status=409) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _signature(info):
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


class UploadService:
    def __init__(self, *, workspace: Workspace | None = None, max_data_bytes: int | None = None):
        self.workspace = workspace or Workspace()
        if max_data_bytes is None:
            try:
                max_data_bytes = int(os.environ.get("JJKINGCODE_DATA_UPLOAD_MAX_BYTES", 128 * 1024 * 1024))
            except ValueError:
                max_data_bytes = 128 * 1024 * 1024
        self.max_data_bytes = min(max(1, max_data_bytes), 512 * 1024 * 1024)
        self.data_temp_bytes = max(DATA_TEMP_BYTES, self.max_data_bytes * 2)
        self.global_temp_bytes = max(GLOBAL_TEMP_BYTES, self.data_temp_bytes * 2)
        self.user_asset_bytes = max(512 * 1024 * 1024, self.max_data_bytes * 4)

    def _lock(self, uid, identifier):
        return self.workspace._lock(uid, "upload_" + identifier)

    def _directory(self, uid, identifier, *, create=False):
        try:
            return self.workspace._directory(("uploads", str(uid), identifier), create=create)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise MediaError("上传目录不可访问", code="upload_path_denied", status=403) from exc

    def _discard_empty(self, uid, identifier):
        try:
            _, parent = self.workspace._directory(("uploads", str(uid)))
            try:
                os.rmdir(identifier, dir_fd=parent)
            finally:
                os.close(parent)
        except OSError:
            pass

    def _prepare_directory(self, uid, identifier, size, reserved):
        _, directory = self._directory(uid, identifier, create=True)
        try:
            if hasattr(os, "fstatvfs"):
                disk = os.fstatvfs(directory)
                if disk.f_bavail * disk.f_frsize < reserved + size + 16 * 1024 * 1024:
                    raise MediaError("服务端磁盘空间不足", code="upload_quota", status=507)
        except Exception:
            os.close(directory)
            self._discard_empty(uid, identifier)
            raise
        else:
            os.close(directory)

    def _owned(self, uid, identifier):
        row = db.repo.get_upload_intent(uid, identifier)
        if row is None:
            raise MediaError("上传任务不存在", code="upload_not_found", status=404)
        return row

    @staticmethod
    def public_asset(row):
        return DataAssetInfo.model_validate({key: value for key, value in row.items() if key != "user_id"})

    def _committed(self, row, *, assets_by_id: dict[str, dict] | None = None):
        if row["kind"] == "data":
            asset = assets_by_id.get(row["asset_id"]) if assets_by_id is not None else db.repo.get_data_asset(row["user_id"], row["asset_id"])
            if asset and any(asset[key] != row[key] for key in ("session_id", "filename", "content_type", "size_bytes")):
                raise MediaError("数据资产身份不一致", code="upload_conflict", status=409)
            if asset and row["sha256"] and asset["sha256"] != row["sha256"]:
                raise MediaError("数据资产校验不一致", code="upload_conflict", status=409)
            return asset
        try:
            attachment = get_attachments().metadata(str(row["user_id"]), row["asset_id"])["attachment"]
        except MediaError as exc:
            if exc.status == 404:
                return None
            raise
        if attachment["session_id"] != row["session_id"] or attachment["filename"] != row["filename"] \
                or attachment["size"] != row["size_bytes"]:
            raise MediaError("已提交附件身份不一致", code="upload_conflict", status=409)
        return attachment

    def _build_reply(self, row, parts: list[dict], *, assets_by_id: dict[str, dict] | None = None):
        visible = {key: row[key] for key in (
            "id", "session_id", "kind", "filename", "content_type", "size_bytes", "expected_sha256", "sha256", "chunk_hashes",
            "chunk_size", "chunk_count", "asset_id", "status", "created_at", "updated_at", "error")}
        visible.update(parts=parts, expires_at=row["updated_at"] + UPLOAD_TTL,
                       received_bytes=row["size_bytes"] if row["status"] == "completed" else sum(item["size_bytes"] for item in parts))
        reply = UploadReply(intent=UploadInfo.model_validate(visible))
        if row["status"] == "completed":
            committed = self._committed(row, assets_by_id=assets_by_id)
            if committed is None:
                raise MediaError("已完成上传的记录不可用，请联系管理员核实", code="upload_result_unavailable", status=410)
            if row["kind"] == "media":
                reply.attachment = UploadedAttachment.model_validate(committed)
            else:
                reply.asset = self.public_asset(committed)
        return reply

    def _reply(self, row, *, check_files=False):
        parts = db.repo.list_upload_parts(row["user_id"], row["id"])
        if check_files and row["status"] == "uploading" and parts:
            try:
                _, directory = self._directory(row["user_id"], row["id"])
            except FileNotFoundError:
                parts = []
            else:
                present = []
                try:
                    for part in parts:
                        try:
                            info = os.stat(f'part_{part["number"]:04d}', dir_fd=directory, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == part["size_bytes"]:
                            present.append(part)
                finally:
                    os.close(directory)
                parts = present
        return self._build_reply(row, parts)

    def _cleanup(self, row):
        try:
            _, directory = self._directory(row["user_id"], row["id"])
        except FileNotFoundError:
            db.repo.forget_upload_parts(row["user_id"], row["id"])
            return
        try:
            for name in os.listdir(directory):
                if _MANAGED_FILE.fullmatch(name):
                    os.unlink(name, dir_fd=directory)
            os.fsync(directory)
        finally:
            os.close(directory)
        self._discard_empty(row["user_id"], row["id"])
        db.repo.forget_upload_parts(row["user_id"], row["id"])

    def _recover(self, row):
        if row["status"] in _ACTIVE and self._committed(row) is not None:
            row = db.repo.update_upload_intent(row["user_id"], row["id"], status="completed", error="")
            self._cleanup(row)
        elif row["status"] in _ACTIVE and time.time() - row["updated_at"] > UPLOAD_TTL:
            self._cleanup(row)
            row = db.repo.update_upload_intent(row["user_id"], row["id"], status="expired", error="暂存已过期，请重新选择文件上传。")
        elif row["status"] == "finalizing":
            row = db.repo.update_upload_intent(row["user_id"], row["id"], status="uploading", error="上次校验中断，已保留已确认分块，请核实后重试。")
        return row

    def reap(self):
        for candidate in db.repo.stale_uploads(time.time() - UPLOAD_TTL):
            try:
                with self._lock(candidate["user_id"], candidate["id"]):
                    self._recover(self._owned(candidate["user_id"], candidate["id"]))
            except (MediaError, OSError):
                logger.warning("upload temporary cleanup incomplete")

    def create(self, uid: int, spec: UploadCreate):
        if spec.kind == "media":
            validate_attachment(spec.filename, spec.content_type, b"x")
            limit = attachment_size_limit(spec.filename, spec.content_type)
            if spec.size_bytes > limit:
                raise MediaError(f"聊天附件超过{limit // (1024 * 1024)} MiB，请改为资料文件上传", code="attachment_too_large", status=413)
            mime = spec.content_type.split(";", 1)[0].strip().lower()
        else:
            mime = validate_data_name(spec.filename, spec.content_type)
            if spec.size_bytes > self.max_data_bytes:
                raise MediaError("资料文件超过本服务上传上限", code="data_too_large", status=413)
        if spec.chunk_hashes and len(spec.chunk_hashes) != math.ceil(spec.size_bytes / CHUNK_BYTES):
            raise MediaError("分块指纹数量与文件大小不一致", code="upload_chunk_invalid", status=400)
        fingerprint = digest(spec.model_dump(exclude={"request_key"}))
        self.reap()
        with self._lock(0, "quota"):
            previous = db.repo.find_upload_request(uid, spec.request_key)
            if previous:
                if previous["request_digest"] != fingerprint:
                    raise MediaError("该上传编号已用于不同文件", code="upload_conflict", status=409)
                return self.status(uid, previous["id"])
            if spec.kind == "data" and spec.sha256:
                existing = db.repo.find_data_asset_by_hash(uid, spec.session_id, spec.filename, spec.size_bytes, spec.sha256)
                if existing and existing["content_type"] == mime:
                    values = {
                        "id": uuid.uuid4().hex, "session_id": spec.session_id, "request_key": spec.request_key,
                        "request_digest": fingerprint, "kind": "data", "filename": spec.filename,
                        "content_type": mime, "size_bytes": spec.size_bytes, "expected_sha256": spec.sha256,
                        "sha256": existing["sha256"], "chunk_hashes_json": json.dumps(spec.chunk_hashes),
                        "chunk_size": CHUNK_BYTES, "chunk_count": math.ceil(spec.size_bytes / CHUNK_BYTES),
                        "asset_id": existing["id"], "status": "completed", "error": "",
                    }
                    try:
                        row = db.repo.create_upload_intent(uid, values)
                    except ValueError as exc:
                        raise MediaError(str(exc), code="upload_conflict", status=409) from exc
                    return self._build_reply(row, [], assets_by_id={existing["id"]: existing})
            usage = db.repo.upload_usage(uid)
            if sum(item["count"] for item in usage.values()) >= ACTIVE_UPLOADS:
                raise MediaError("最多同时保留4个活动上传，请先完成或取消其他任务", code="upload_quota", status=429)
            reserved = usage.get(spec.kind, {}).get("bytes", 0)
            limit = MEDIA_TEMP_BYTES if spec.kind == "media" else self.data_temp_bytes
            # Parts and the assembled temporary file can coexist. Reserve both
            # before accepting a transfer, not just its on-the-wire byte count.
            if 2 * (reserved + spec.size_bytes) > limit:
                raise MediaError("用户暂存配额不足，请完成或取消其他上传", code="upload_quota", status=429)
            global_usage = db.repo.upload_usage()
            global_bytes = sum(item["bytes"] for item in global_usage.values())
            if 2 * (global_bytes + spec.size_bytes) > self.global_temp_bytes:
                raise MediaError("服务端上传暂存配额已满", code="upload_quota", status=429)
            if spec.kind == "data" and (db.repo.data_asset_usage(uid) + reserved + spec.size_bytes > self.user_asset_bytes
                    or db.repo.data_asset_usage() + global_bytes + spec.size_bytes > max(4 * 1024**3, self.user_asset_bytes * 4)):
                raise MediaError("资料存储配额不足", code="upload_quota", status=429)
            identifier = uuid.uuid4().hex
            self._prepare_directory(uid, identifier, 2 * spec.size_bytes, 2 * global_bytes)
            values = {"id": identifier, "session_id": spec.session_id, "request_key": spec.request_key,
                      "request_digest": fingerprint, "kind": spec.kind, "filename": spec.filename, "content_type": mime,
                      "size_bytes": spec.size_bytes, "expected_sha256": spec.sha256,
                      "chunk_hashes_json": json.dumps(spec.chunk_hashes), "chunk_size": CHUNK_BYTES,
                      "chunk_count": math.ceil(spec.size_bytes / CHUNK_BYTES),
                      "asset_id": str(uuid.uuid4()) if spec.kind == "media" else uuid.uuid4().hex}
            try:
                row = db.repo.create_upload_intent(uid, values)
            except ValueError as exc:
                self._discard_empty(uid, identifier)
                raise MediaError(str(exc), code="upload_conflict", status=409) from exc
            except Exception:
                self._discard_empty(uid, identifier)
                raise
            return self._reply(row)

    def status(self, uid, identifier):
        with self._lock(uid, identifier):
            return self._reply(self._recover(self._owned(uid, identifier)), check_files=True)

    def list(self, uid, sid=None):
        self.reap()
        rows = db.repo.list_upload_intents(uid, sid)
        if not rows:
            return []
        terminal_ids = [row["id"] for row in rows if row["status"] not in _ACTIVE]
        parts_map = db.repo.list_upload_parts_batch(uid, terminal_ids) if terminal_ids else {}
        data_asset_ids = [
            row["asset_id"] for row in rows
            if row["status"] == "completed" and row["kind"] == "data"
        ]
        assets_map = db.repo.get_data_assets_batch(uid, data_asset_ids) if data_asset_ids else {}
        intents = []
        for row in rows:
            if row["status"] in _ACTIVE:
                intents.append(self.status(uid, row["id"]).intent)
            else:
                intents.append(
                    self._build_reply(row, parts_map.get(row["id"], []), assets_by_id=assets_map).intent
                )
        return intents

    def put_part(self, uid, identifier, number, data: bytes, expected_sha256: str):
        with self._lock(uid, identifier):
            row = self._recover(self._owned(uid, identifier))
            if row["status"] != "uploading":
                raise MediaError("上传状态已变化，请核实最终结果", code="upload_state_changed", status=409)
            if not 0 <= number < row["chunk_count"]:
                raise MediaError("无效分块序号", status=400)
            expected_size = min(row["chunk_size"], row["size_bytes"] - number * row["chunk_size"])
            actual = hashlib.sha256(data).hexdigest()
            if row["chunk_hashes"] and actual != row["chunk_hashes"][number]:
                raise MediaError("文件内容与开始上传时的指纹不同，请新建上传", code="upload_source_changed", status=409)
            if len(data) != expected_size or actual != expected_sha256:
                raise MediaError("分块大小或SHA-256校验不一致", code="upload_chunk_invalid", status=422)
            parts = {part["number"]: part for part in db.repo.list_upload_parts(uid, identifier)}
            prior = parts.get(number)
            if prior and (prior["sha256"] != actual or prior["size_bytes"] != len(data)):
                raise MediaError("同一分块已上传不同内容", code="upload_conflict", status=409)
            _, directory = self._directory(uid, identifier, create=True)
            try:
                name = f"part_{number:04d}"
                manager = MediaManager(self.workspace.base / "uploads", CHUNK_BYTES)
                try:
                    manager.write(name, data, directory_fd=directory)
                except FileExistsError:
                    with _regular_file(directory, name, CHUNK_BYTES) as (source, _):
                        if source.read(CHUNK_BYTES + 1) != data:
                            raise MediaError("服务端分块已有不同内容", code="upload_conflict", status=409)
                os.fsync(directory)
            finally:
                os.close(directory)
            try:
                db.repo.save_upload_part(uid, identifier, number, len(data), actual)
            except ValueError as exc:
                raise MediaError(str(exc), code="upload_conflict", status=409) from exc
            return self._reply(self._owned(uid, identifier))

    def _assemble(self, row, directory):
        parts = db.repo.list_upload_parts(row["user_id"], row["id"])
        if [part["number"] for part in parts] != list(range(row["chunk_count"])):
            raise MediaError("分块尚未完整，请核实并补传", code="upload_missing_chunks", status=409)
        for name in os.listdir(directory):
            if re.fullmatch(r"assemble_[a-f0-9]{32}", name):
                os.unlink(name, dir_fd=directory)
        temporary = "assemble_" + uuid.uuid4().hex
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory)
        total, checksum = 0, hashlib.sha256()
        try:
            with os.fdopen(descriptor, "wb") as output:
                for part in parts:
                    with _regular_file(directory, f'part_{part["number"]:04d}', row["chunk_size"]) as (source, before):
                        data = source.read(row["chunk_size"] + 1)
                        if len(data) != part["size_bytes"] or hashlib.sha256(data).hexdigest() != part["sha256"] \
                                or _signature(before) != _signature(os.fstat(source.fileno())):
                            raise MediaError("分块在校验时发生变化，未发布文件", code="upload_chunk_invalid", status=409)
                    total += len(data)
                    checksum.update(data)
                    output.write(data)
                if total != row["size_bytes"] or row["expected_sha256"] and checksum.hexdigest() != row["expected_sha256"]:
                    raise MediaError("整文件大小或SHA-256不一致，未发布文件", code="upload_checksum_invalid", status=422)
                output.flush()
                os.fsync(output.fileno())
            return temporary, checksum.hexdigest()
        except Exception:
            os.unlink(temporary, dir_fd=directory)
            raise

    def _publish_data(self, row, directory, temporary, sha256):
        existing = db.repo.find_data_asset_by_hash(row["user_id"], row["session_id"], row["filename"], row["size_bytes"], sha256)
        if existing:
            try:
                os.unlink(temporary, dir_fd=directory)
            except OSError:
                pass
            row["asset_id"] = existing["id"]
            db.repo.update_upload_intent(row["user_id"], row["id"], asset_id=existing["id"])
            return

        _, target = self.workspace._directory(("data_assets", str(row["user_id"])), create=True)
        name = row["asset_id"] + ".bin"
        try:
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=target, follow_symlinks=False)
            except FileExistsError:
                with _regular_file(target, name, self.max_data_bytes) as (source, info):
                    checksum = hashlib.sha256()
                    while data := source.read(CHUNK_BYTES):
                        checksum.update(data)
                    if info.st_size != row["size_bytes"] or checksum.hexdigest() != sha256:
                        raise MediaError("数据资产内容冲突，未覆盖原件", code="upload_conflict", status=409)
            os.unlink(temporary, dir_fd=directory)
            os.fsync(target)
        finally:
            os.close(target)
        try:
            db.repo.create_data_asset(row["user_id"], asset_id=row["asset_id"], session_id=row["session_id"],
                filename=row["filename"], content_type=row["content_type"], size_bytes=row["size_bytes"], sha256=sha256)
        except ValueError as exc:
            raise MediaError(str(exc), code="upload_conflict", status=409) from exc

    def finalize(self, uid, identifier):
        with self._lock(uid, identifier):
            row = self._recover(self._owned(uid, identifier))
            if row["status"] == "completed":
                return self._reply(row)
            if row["status"] != "uploading":
                raise MediaError("该上传不能继续，请重新选择文件", code="upload_state_changed", status=409)
            try:
                _, directory = self._directory(uid, identifier)
            except FileNotFoundError as exc:
                raise MediaError("暂存分块不存在，请核实状态并补传", code="upload_missing_chunks", status=409) from exc
            temporary = None
            try:
                db.repo.update_upload_intent(uid, identifier, status="finalizing", error="")
                temporary, sha256 = self._assemble(row, directory)
                db.repo.update_upload_intent(uid, identifier, sha256=sha256)
                if row["kind"] == "media":
                    media_limit = attachment_size_limit(row["filename"], row["content_type"])
                    with _regular_file(directory, temporary, media_limit) as (source, _):
                        get_attachments().save(str(uid), row["session_id"], row["filename"], row["content_type"],
                                               source.read(media_limit + 1), _reserved_id=row["asset_id"])
                else:
                    self._publish_data(row, directory, temporary, sha256)
                    temporary = None
                row = db.repo.update_upload_intent(uid, identifier, status="completed", error="")
            except MediaError as exc:
                db.repo.update_upload_intent(uid, identifier, status="uploading", error=exc.message[:300])
                raise
            except Exception as exc:
                db.repo.update_upload_intent(uid, identifier, status="uploading", error="服务端校验或保存中断，请核实状态后重试。")
                raise MediaError("服务端校验或保存中断，请核实状态后重试。", code="upload_storage_unavailable", status=503) from exc
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary, dir_fd=directory)
                    except FileNotFoundError:
                        pass
                os.close(directory)
            if row["kind"] == "media":
                from jjkingcode.tools.registry import clear_tool_cache
                clear_tool_cache()
            self._cleanup(row)
            return self._reply(row)

    def cancel(self, uid, identifier):
        with self._lock(uid, identifier):
            row = self._recover(self._owned(uid, identifier))
            if row["status"] == "completed":
                return self._reply(row)
            self._cleanup(row)
            row = db.repo.update_upload_intent(uid, identifier, status="cancelled", error="")
            return self._reply(row)

    def asset(self, uid, identifier):
        row = db.repo.get_data_asset(uid, identifier)
        if row is None:
            raise MediaError("资料文件不存在", code="data_asset_not_found", status=404)
        return self.public_asset(row)

    def _unlink_asset_file(self, uid: int, row: dict) -> None:
        try:
            _, directory = self.workspace._directory(asset_parts(uid, row["session_id"], row["scope"]))
        except (FileNotFoundError, MediaError):
            return
        try:
            try:
                os.unlink(asset_name(row["id"], row["filename"], row["scope"]), dir_fd=directory)
            except FileNotFoundError:
                pass
        finally:
            os.close(directory)

    def delete_asset(self, uid: int, identifier: str) -> dict:
        with self._lock(0, "quota"):
            row = db.repo.get_data_asset(uid, identifier)
            if row is None:
                raise MediaError("资料文件不存在", code="data_asset_not_found", status=404)
            self._unlink_asset_file(uid, row)
            db.repo.delete_data_asset(uid, identifier)
            return {"ok": True, "id": identifier}

    def reclaim_session_assets(self, uid: int, session_ids: list[str]) -> int:
        if not session_ids:
            return 0
        with self._lock(0, "quota"):
            reclaimed = db.repo.reclaimable_session_assets(uid, session_ids)
        for row in reclaimed:
            self._unlink_asset_file(uid, row)
        return len(reclaimed)

    def open_asset(self, uid, identifier):
        row = self.asset(uid, identifier)
        try:
            _, directory = self.workspace._directory(asset_parts(uid, row.session_id, row.scope))
            try:
                descriptor = os.open(asset_name(identifier, row.filename, row.scope), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                     | getattr(os, "O_NONBLOCK", 0), dir_fd=directory)
            finally:
                os.close(directory)
        except OSError as exc:
            raise MediaError("资料文件不可用", code="data_asset_unavailable", status=410) from exc
        source = os.fdopen(descriptor, "rb")
        try:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != row.size_bytes:
                raise MediaError("资料文件已变化", code="data_asset_changed", status=409)
            checksum = hashlib.sha256()
            while data := source.read(CHUNK_BYTES):
                checksum.update(data)
            if checksum.hexdigest() != row.sha256 or _signature(before) != _signature(os.fstat(source.fileno())):
                raise MediaError("资料文件校验失败", code="data_asset_changed", status=409)
            source.seek(0)
            return row, source
        except Exception:
            source.close()
            raise


def reap_uploads():
    try:
        UploadService().reap()
    except Exception:
        logger.warning("upload cleanup temporarily unavailable")
