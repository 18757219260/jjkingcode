"""Owned session inputs, run outputs and immutable results behind one browser.

This module organizes files and snapshots. It does not implement domain
calculations, choose a Skill or execute a script.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import codecs
import datetime as dt
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import stat
import uuid

from pydantic import ValidationError

from jjkingcode.common.media import MediaError
from . import db
from .artifact_preview import TEXT_BYTES
from .attachment_routes import get_attachments
from .file_paths import asset_name, asset_parts, safe_filename
from .file_protocol import BrowserDocument, BrowserEntry, BrowserListing
from .protocol import FileReference
from .run_requests import relative_path
from .uploads import CHUNK_BYTES, UploadService
from .workspace import Workspace, _NOISE_DIRS

MAX_REFERENCES = 10
MAX_INPUT_BYTES = 256 * 1024 * 1024
MAX_SESSION_INPUTS = 1000
_RUN_FILES_ROOT = "run_files"
_RUN_FILES_ALIASES = frozenset({"run_files", "skill_outputs"})
_PROJECT_MENTION_RE = re.compile(
    r'@"([^"\r\n]+)"|(?:^|[\s,，;；(（\[【])@([^\s@"\'<>|?*，。；：！？)）\]】]+)'
)


def _extract_project_mentions(content: object) -> list[str]:
    texts: list[str] = []
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif isinstance(block, str):
                texts.append(block)
    found: list[str] = []
    for text in texts:
        for match in _PROJECT_MENTION_RE.finditer(text):
            raw = (match.group(1) or match.group(2) or "").strip()
            raw = raw.rstrip(".,;:!?)]}") if not match.group(1) else raw
            while raw.startswith("./"):
                raw = raw[2:]
            raw = raw.replace("\\", "/").strip("/")
            if raw:
                found.append(raw)
    return found


class SessionFiles:
    def __init__(self, workspace: Workspace | None = None):
        self.workspace = workspace or Workspace()
        self.uploads = UploadService(workspace=self.workspace)

    def ensure(self, uid: int, sid: str):
        try:
            return self.workspace.ensure_session(uid, sid)
        except OSError as exc:
            raise MediaError("会话文件目录不可用", code="workspace_unavailable", status=503) from exc

    def describe(self, uid: int, reference: FileReference) -> dict:
        if reference.kind == "data":
            source = self.uploads.asset(uid, reference.id).model_dump()
        else:
            source = self.workspace.artifact(uid, reference.id)
        if source["sha256"] != reference.sha256:
            raise MediaError("文件版本与引用时不同，请重新核对", code="input_version_conflict", status=409)
        if source["size_bytes"] <= 0:
            raise MediaError("空文件不能作为任务输入", status=422)
        return source

    def open_reference_file(self, uid: int, reference: FileReference):
        metadata = self.describe(uid, reference)
        if reference.kind == "data":
            actual, source = self.uploads.open_asset(uid, reference.id)
            actual_sha256 = actual.sha256
        else:
            actual, source = self.workspace.open_artifact(uid, reference.id)
            actual_sha256 = actual["sha256"]
        if actual_sha256 != reference.sha256:
            source.close()
            raise MediaError("文件版本已变化", code="input_version_conflict", status=409)
        return metadata, source

    @contextmanager
    def open_reference(self, uid: int, reference: FileReference):
        metadata, source = self.open_reference_file(uid, reference)
        try:
            yield metadata, source
        finally:
            source.close()

    def references(self, uid: int, references, *, max_bytes=MAX_INPUT_BYTES) -> list[tuple[FileReference, dict]]:
        if not isinstance(references, list) or len(references) > MAX_REFERENCES:
            raise MediaError("每条消息最多引用10个资料或工件", status=400)
        selected, seen, total = [], set(), 0
        for value in references:
            try:
                reference = value if isinstance(value, FileReference) else FileReference.model_validate(value)
            except ValidationError as exc:
                raise MediaError("文件引用格式无效", code="invalid_file_reference", status=400) from exc
            metadata = self.describe(uid, reference)
            key = (reference.kind, reference.id)
            if key in seen:
                continue
            seen.add(key)
            total += metadata["size_bytes"]
            if total > max_bytes:
                raise MediaError("引用文件与附件合计超过256 MiB，请缩小选择", code="input_too_large", status=413)
            selected.append((reference, metadata))
        return selected

    def pin(self, uid: int, sid: str, reference: FileReference, *, cancelled=None) -> dict:
        root = self.ensure(uid, sid)
        # Share the upload quota lock while allocating another immutable copy.
        with self.uploads._lock(0, "quota"), self.workspace._lock(uid, "session_" + sid):
            metadata = self.describe(uid, reference)
            if reference.kind == "data" and metadata.get("scope") == "input" and metadata["session_id"] == sid:
                existing = metadata
            else:
                existing = db.repo.find_session_input(uid, sid, reference.model_dump())
            if existing is not None:
                with self.open_reference(uid, FileReference(kind="data", id=existing["id"], sha256=reference.sha256)) as (_, source):
                    os.fchmod(source.fileno(), 0o400)
                return {**existing, "path": str(root / "skill_inputs" / asset_name(existing["id"], existing["filename"], "input"))}
            if callable(cancelled) and cancelled():
                raise MediaError("任务已停止，未创建文件输入", code="input_cancelled", status=409)
            usage = db.repo.session_input_usage(uid, sid)
            if usage["files"] >= MAX_SESSION_INPUTS or db.repo.data_asset_usage(uid) + metadata["size_bytes"] > self.uploads.user_asset_bytes:
                raise MediaError("会话输入或用户资料存储配额不足", code="input_quota", status=413)
            identifier = uuid.uuid4().hex
            name = asset_name(identifier, metadata["filename"], "input")
            _, directory = self.workspace._directory(asset_parts(uid, sid, "input"))
            temporary = ".input-" + uuid.uuid4().hex
            linked = registered = False
            try:
                if hasattr(os, "fstatvfs"):
                    disk = os.fstatvfs(directory)
                    reserved = 2 * sum(item["bytes"] for item in db.repo.upload_usage().values())
                    if disk.f_bavail * disk.f_frsize < metadata["size_bytes"] + reserved + 16 * 1024 * 1024:
                        raise MediaError("输入快照磁盘空间不足", code="input_quota", status=507)
                with self.open_reference(uid, reference) as (_, source):
                    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                         | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory)
                    checksum, total = hashlib.sha256(), 0
                    with os.fdopen(descriptor, "wb") as output:
                        while data := source.read(CHUNK_BYTES):
                            if callable(cancelled) and cancelled():
                                raise MediaError("任务已停止，未完成文件输入", code="input_cancelled", status=409)
                            total += len(data)
                            if total > metadata["size_bytes"]:
                                raise MediaError("输入文件大小已变化", code="input_version_conflict", status=409)
                            checksum.update(data)
                            output.write(data)
                        if total != metadata["size_bytes"] or checksum.hexdigest() != reference.sha256:
                            raise MediaError("输入文件版本已变化", code="input_version_conflict", status=409)
                        output.flush()
                        os.fchmod(output.fileno(), 0o400)
                        os.fsync(output.fileno())
                    os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                    linked = True
                    os.unlink(temporary, dir_fd=directory)
                    os.fsync(directory)
                try:
                    result = db.repo.create_data_asset(uid, asset_id=identifier, session_id=sid, filename=metadata["filename"],
                        content_type=metadata["content_type"], size_bytes=metadata["size_bytes"], sha256=reference.sha256, scope="input",
                        metadata={"source_kind": reference.kind, "source_id": reference.id, "source_sha256": reference.sha256})
                except Exception:
                    os.unlink(name, dir_fd=directory)
                    linked = False
                    raise
                registered = True
                return {**result, "path": str(root / "skill_inputs" / name)}
            finally:
                if linked and not registered:
                    os.unlink(name, dir_fd=directory)
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
                os.fsync(directory)
                os.close(directory)

    def pin_all(self, uid: int, sid: str, references, *, cancelled=None) -> list[dict]:
        return [self.pin(uid, sid, reference, cancelled=cancelled) for reference, _ in self.references(uid, references)]

    @staticmethod
    def _resolve_run_inputs_prefix(directory: int) -> str | None:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            ws_fd = os.open("jjkingcode_workspace", flags, dir_fd=directory)
        except OSError:
            ws_fd = None
        if ws_fd is not None:
            try:
                os.stat("inputs", dir_fd=ws_fd, follow_symlinks=False)
                return "jjkingcode_workspace/inputs"
            except OSError:
                pass
            finally:
                os.close(ws_fd)
        try:
            os.stat("inputs", dir_fd=directory, follow_symlinks=False)
            return "inputs"
        except OSError:
            return None

    def _run_has_input_files(self, uid: int, sid: str, run_id: str) -> bool:
        storage = db.repo.run_storage(uid, run_id)
        if storage is None or storage["session_id"] != sid or storage["layout"] == "project":
            return False
        try:
            _, directory = self.workspace._run_directory(uid, sid, run_id)
        except (FileNotFoundError, MediaError):
            return False
        inputs_fd = None
        try:
            inputs_fd = os.open(
                "inputs",
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory,
            )
            with os.scandir(inputs_fd) as listing:
                for item in listing:
                    try:
                        info = item.stat(follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                            return True
                    except OSError:
                        continue
            return False
        except OSError:
            return False
        finally:
            if inputs_fd is not None:
                os.close(inputs_fd)
            os.close(directory)

    @staticmethod
    def _entry(asset: dict, *, scope: str) -> BrowserEntry:
        path = asset["id"] if scope == "upload" else "skill_inputs/" + asset_name(asset["id"], asset["filename"], "input")
        return BrowserEntry(name=asset["filename"], path=path, kind="file", size_bytes=asset["size_bytes"],
            source="upload" if scope == "upload" else "input", content_type=asset["content_type"],
            reference=FileReference(kind="data", id=asset["id"], sha256=asset["sha256"]))

    def list(self, uid: int, sid: str, *, space="session", path="", flat: bool = False) -> BrowserListing:
        self.ensure(uid, sid)
        path = relative_path(path, directory=True)
        entries, truncated = [], False
        if space == "uploads":
            if path:
                raise MediaError("上传池使用资产标识，不接受物理目录", status=404)
            assets = db.repo.list_data_assets(uid, scope="upload", limit=501)
            combined = [(asset["created_at"], self._entry(asset, scope="upload")) for asset in assets]
            attachments = get_attachments().list_files(str(uid))
            active_sessions = db.repo.owned_session_ids(uid, [item["session_id"] for item in attachments])
            for attachment in attachments:
                try:
                    created = dt.datetime.fromisoformat(attachment["created_at"]).timestamp()
                except (ValueError, TypeError):
                    created = 0
                source_sid = attachment["session_id"] if attachment["session_id"] in active_sessions else None
                combined.append((created, BrowserEntry(name=attachment["filename"], path="attachments/" + attachment["id"],
                    kind="file", size_bytes=attachment["size"], source="attachment", content_type=attachment["content_type"],
                    attachment_id=attachment["id"], session_id=source_sid)))
            combined.sort(key=lambda item: item[0], reverse=True)
            entries = [entry for _, entry in combined[:500]]
            truncated = len(combined) > 500
        elif space != "session":
            raise MediaError("无效文件空间", status=400)
        elif not path:
            entries = [BrowserEntry(name=role, path=role, kind="directory", source="folder")
                       for role in ("skill_inputs", _RUN_FILES_ROOT, "artifacts")]
            entries.append(BrowserEntry(name="messages.jsonl", path="messages.jsonl", kind="file", source="history", content_type="application/x-ndjson"))
        elif path == "skill_inputs":
            assets = db.repo.list_data_assets(uid, sid, scope="input", limit=501)
            pinned_entries = [
                self._entry(asset, scope="input")
                for asset in assets[:499]
                if not (
                    isinstance(asset.get("metadata"), dict)
                    and asset["metadata"].get("purpose") == "map_packet"
                    and asset["metadata"].get("role") == "packet"
                )
            ]
            pinned_source_ids = {
                (asset.get("metadata") or {}).get("source_id")
                for asset in assets
                if isinstance(asset.get("metadata"), dict) and (asset.get("metadata") or {}).get("source_id")
            }
            extra_combined = []
            for attachment in get_attachments().list_files(str(uid)):
                if attachment["session_id"] != sid:
                    continue
                try:
                    created = dt.datetime.fromisoformat(attachment["created_at"]).timestamp()
                except (ValueError, TypeError):
                    created = 0
                extra_combined.append((created, BrowserEntry(
                    name=attachment["filename"], path="skill_inputs/attachment/" + attachment["id"],
                    kind="file", size_bytes=attachment["size"], source="attachment",
                    content_type=attachment["content_type"], attachment_id=attachment["id"], session_id=sid,
                )))
            for asset in db.repo.list_data_assets(uid, sid, scope="upload", limit=501):
                if asset["id"] in pinned_source_ids:
                    continue
                extra_combined.append((asset["created_at"], BrowserEntry(
                    name=asset["filename"], path="skill_inputs/upload/" + asset["id"],
                    kind="file", size_bytes=asset["size_bytes"], source="upload",
                    content_type=asset["content_type"],
                    reference=FileReference(kind="data", id=asset["id"], sha256=asset["sha256"]),
                )))
            extra_combined.extend(self._session_project_input_entries(uid, sid))
            extra_combined.sort(key=lambda item: item[0], reverse=True)
            combined_entries = [*pinned_entries, *(entry for _, entry in extra_combined)]
            entries = combined_entries[:500]
            truncated = len(assets) > 499 or len(combined_entries) > 500
        elif path == "skill_inputs/attachments":
            runs = [run for run in self._run_index(uid, sid) if self._run_has_input_files(uid, sid, run["id"])]
            entries = [BrowserEntry(name=run["title"] + " · " + run["id"][:8], path="skill_inputs/attachments/" + run["id"],
                kind="directory", source="run", run_id=run["id"]) for run in runs[:500]]
            truncated = len(runs) > 500
        elif path.startswith("skill_inputs/attachments/"):
            parts = path.split("/")
            run = self.workspace.owned_run(uid, parts[2])
            if run["session_id"] != sid:
                raise MediaError("任务不属于当前会话", status=404)
            _, directory = self.workspace._run_directory(uid, sid, parts[2])
            try:
                prefix = self._resolve_run_inputs_prefix(directory)
            finally:
                os.close(directory)
            if prefix:
                relative = "/".join([prefix, *parts[3:]])
                listing = self.workspace.list_files(uid, parts[2], relative)
                entries = [BrowserEntry(name=entry["name"], path="skill_inputs/attachments/" + parts[2] + "/" + entry["path"][len(prefix) + 1:],
                    kind=entry["kind"], source="run", run_id=parts[2], size_bytes=entry["size_bytes"])
                    for entry in listing["entries"] if entry["readable"]]
                truncated = listing["truncated"]
        elif path in _RUN_FILES_ALIASES:
            runs = self._run_index(uid, sid)
            rids = [run["id"] for run in runs]
            layouts = db.repo.list_run_layouts(uid, sid, rids)
            checkpoints = db.repo.list_turn_checkpoints_by_runs(sid, rids)
            if flat:
                published_by_run: dict[str, set[tuple[str, int]]] = {}
                for art in self._artifact_index(uid, sid):
                    art_rid = art.get("run_id")
                    if art_rid:
                        published_by_run.setdefault(art_rid, set()).add((art["filename"], art["size_bytes"]))
                seen_rel: set[str] = set()
                flat_entries: list[BrowserEntry] = []
                for run in runs:
                    files = self._run_intermediate_files(
                        uid,
                        sid,
                        run,
                        layout=layouts.get(run["id"]),
                        checkpoint=checkpoints.get(run["id"]),
                        checkpoint_loaded=True,
                    )
                    published_set = published_by_run.get(run["id"], set())
                    for item in files:
                        rel = item["path"]
                        if rel in seen_rel:
                            continue
                        if (Path(rel).name, item["size_bytes"]) in published_set:
                            continue
                        seen_rel.add(rel)
                        flat_entries.append(BrowserEntry(
                            name=rel,
                            path=f"{path}/{run['id']}/{rel}",
                            kind="file",
                            size_bytes=item["size_bytes"],
                            source="run",
                            run_id=run["id"],
                            editable=run["editable"],
                        ))
                        if len(flat_entries) > 500:
                            break
                    if len(flat_entries) > 500:
                        break
                entries = flat_entries[:500]
                truncated = len(flat_entries) > 500
            else:
                matching_runs = [
                    run for run in runs
                    if self._run_intermediate_files(
                        uid,
                        sid,
                        run,
                        layout=layouts.get(run["id"]),
                        checkpoint=checkpoints.get(run["id"]),
                        checkpoint_loaded=True,
                    )
                ]
                entries = [BrowserEntry(name=run["title"] + " · " + run["id"][:8], path=f"{path}/{run['id']}",
                           kind="directory", source="run", run_id=run["id"], editable=run["editable"]) for run in matching_runs[:500]]
                truncated = len(matching_runs) > 500
        elif "/" in path and path.split("/", 1)[0] in _RUN_FILES_ALIASES:
            parts = path.split("/")
            prefix = parts[0]
            rid = parts[1]
            subpath = "/".join(parts[2:])
            run = self.workspace.owned_run(uid, rid)
            if run["session_id"] != sid:
                raise MediaError("任务不属于当前会话", status=404)
            files = self._run_intermediate_files(uid, sid, run)
            entries, truncated = self._virtual_dir_entries(files, subpath, prefix=prefix, rid=rid, editable=run["editable"])
        elif path == "artifacts":
            artifacts = self._artifact_index(uid, sid)
            entries = [BrowserEntry(name=asset["filename"], path="artifacts/" + asset["id"] + "_" + safe_filename(asset["filename"]),
                kind="file", size_bytes=asset["size_bytes"], source="artifact", content_type=asset["content_type"],
                artifact_id=asset["id"], reference=FileReference(kind="artifact", id=asset["id"], sha256=asset["sha256"])) for asset in artifacts[:500]]
            truncated = len(artifacts) > 500
        else:
            raise MediaError("目录不存在", status=404)
        return BrowserListing(space=space, session_id=sid, path=path, entries=entries, truncated=truncated)

    def _run_index(self, uid, sid):
        rows = []
        while len(rows) <= 500:
            page = db.repo.list_runs(uid, sid, limit=100, offset=len(rows))
            rows.extend(page)
            if len(page) < 100:
                break
        return rows

    def _run_intermediate_files(
        self,
        uid: int,
        sid: str,
        run: dict,
        *,
        layout: str | None = None,
        checkpoint: dict | None = None,
        checkpoint_loaded: bool = False,
    ) -> list[dict]:
        rid = run["id"]
        if layout is None:
            storage = db.repo.run_storage(uid, rid)
            if storage is None or storage["session_id"] != sid:
                return []
            layout = storage["layout"]

        if layout == "project":
            cp = checkpoint if checkpoint_loaded else db.repo.get_turn_checkpoint_by_run(sid, rid)
            if cp is None:
                return []
            try:
                root = self.workspace._run_workspace_path(uid, sid, rid).resolve()
            except (MediaError, OSError):
                return []
            if not root.is_dir():
                return []

            collected: list[dict] = []
            seen: set[str] = set()
            for item in cp.get("file_changes") or []:
                if not isinstance(item, dict):
                    continue
                if item.get("kind") not in {"created", "modified"} or item.get("after_exists") is not True:
                    continue
                raw_path = item.get("path")
                if not isinstance(raw_path, str) or not raw_path.strip():
                    continue
                try:
                    rel = self.workspace._file_path(uid, sid, rid, raw_path.replace("\\", "/"))
                except MediaError:
                    continue
                parts = Path(rel).parts
                if (
                    not parts
                    or parts[0] == "inputs"
                    or parts[:2] == ("jjkingcode_workspace", "inputs")
                    or any(part in _NOISE_DIRS for part in parts)
                ):
                    continue
                if rel in seen:
                    continue
                cur = root
                symlink_found = False
                for part in parts:
                    cur = cur / part
                    try:
                        if cur.is_symlink():
                            symlink_found = True
                            break
                    except OSError:
                        symlink_found = True
                        break
                if symlink_found:
                    continue
                try:
                    info = cur.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
                    continue
                seen.add(rel)
                collected.append({"path": rel, "size_bytes": info.st_size})
                if len(collected) >= 500:
                    break
            collected.sort(key=lambda row: row["path"])
            return collected

        if layout in {"session", "legacy"}:
            collected = []
            seen: set[str] = set()
            queue = deque([""])
            visited_dirs: set[str] = set()
            while queue and len(collected) < 500:
                current_dir = queue.popleft()
                if current_dir in visited_dirs:
                    continue
                visited_dirs.add(current_dir)
                try:
                    listing = self.workspace.list_files(uid, rid, current_dir)
                except MediaError:
                    continue
                for entry in listing["entries"]:
                    if len(collected) >= 500:
                        break
                    name = entry["name"]
                    if (current_dir == "" and name == "inputs") or name in _NOISE_DIRS or not entry["readable"]:
                        continue
                    if entry["kind"] == "directory":
                        queue.append(entry["path"])
                    elif entry["kind"] == "file":
                        rel = entry["path"]
                        if rel in seen:
                            continue
                        seen.add(rel)
                        collected.append({"path": rel, "size_bytes": entry["size_bytes"]})
            collected.sort(key=lambda row: row["path"])
            return collected

        return []

    @staticmethod
    def _virtual_dir_entries(
        files: list[dict],
        subpath: str,
        *,
        prefix: str,
        rid: str,
        editable: bool,
    ) -> tuple[list[BrowserEntry], bool]:
        sub = subpath.strip("/")
        dirs: set[str] = set()
        direct: list[tuple[str, int | None]] = []
        if sub:
            needle = sub + "/"
            for item in files:
                if not item["path"].startswith(needle):
                    continue
                rest = item["path"][len(needle):]
                if "/" in rest:
                    dirs.add(rest.split("/", 1)[0])
                else:
                    direct.append((rest, item["size_bytes"]))
            if not dirs and not direct:
                raise MediaError("目录不存在", status=404)
        else:
            for item in files:
                rest = item["path"]
                if "/" in rest:
                    dirs.add(rest.split("/", 1)[0])
                else:
                    direct.append((rest, item["size_bytes"]))

        base_prefix = f"{prefix}/{rid}/{sub}/" if sub else f"{prefix}/{rid}/"
        entries: list[BrowserEntry] = [
            BrowserEntry(
                name=name,
                path=base_prefix + name,
                kind="directory",
                size_bytes=None,
                source="run",
                run_id=rid,
                editable=editable,
            )
            for name in sorted(dirs)
        ]
        entries.extend(
            BrowserEntry(
                name=name,
                path=base_prefix + name,
                kind="file",
                size_bytes=size_bytes,
                source="run",
                run_id=rid,
                editable=editable,
            )
            for name, size_bytes in sorted(direct, key=lambda row: row[0])
        )
        return entries[:500], len(entries) > 500

    def _session_project_input_entries(self, uid: int, sid: str) -> list[tuple[float, BrowserEntry]]:
        from .project_files import ProjectFiles

        session = db.repo.get_session(sid, uid)
        project_id = session.get("project_id") if isinstance(session, dict) else None
        if not project_id:
            return []
        try:
            _, root = ProjectFiles._project_root(project_id)
        except MediaError:
            return []

        mentions: dict[str, tuple[float, Path]] = {}
        try:
            messages = db.repo.get_messages(sid)
        except Exception:
            messages = []
        for idx, message in enumerate(messages):
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            ts_raw = message.get("timestamp")
            try:
                ts = float(ts_raw) if ts_raw is not None else 0.0
            except (TypeError, ValueError):
                ts = 0.0
            score = ts + idx * 1e-6
            for candidate in _extract_project_mentions(message.get("content")):
                try:
                    rel, target = ProjectFiles._safe_target(root, candidate)
                except (MediaError, OSError):
                    continue
                is_gdb_dir = target.is_dir() and target.name.lower().endswith(".gdb")
                if not (target.is_file() or is_gdb_dir):
                    continue
                prev = mentions.get(rel)
                if prev is None or score >= prev[0]:
                    mentions[rel] = (score, target)

        results: list[tuple[float, BrowserEntry]] = []
        for rel, (score, target) in mentions.items():
            try:
                size_bytes = target.stat().st_size if target.is_file() else None
            except OSError:
                continue
            ctype = mimetypes.guess_type(target.name)[0] or ""
            results.append((score, BrowserEntry(
                name=rel,
                path=f"skill_inputs/project/{rel}",
                kind="file",
                size_bytes=size_bytes,
                source="project",
                content_type=ctype,
                project_id=project_id,
                project_path=rel,
            )))
        return results

    def _artifact_index(self, uid, sid):
        rows = []
        while len(rows) <= 500:
            page = db.repo.list_artifacts(uid, session_id=sid, limit=100, offset=len(rows))
            rows.extend(page)
            if len(page) < 100:
                break
        return rows

    def resolve(self, uid: int, sid: str, space: str, path: str):
        self.ensure(uid, sid)
        path = relative_path(path)
        parts = path.split("/")
        if space == "uploads":
            if len(parts) == 2 and parts[0] == "attachments":
                attachment = get_attachments().metadata(str(uid), parts[1])["attachment"]
                return "attachment", attachment
            asset = self.uploads.asset(uid, path).model_dump()
            if asset["scope"] != "upload":
                raise MediaError("文件不属于上传池", status=404)
            return "reference", FileReference(kind="data", id=asset["id"], sha256=asset["sha256"])
        if space != "session":
            raise MediaError("无效文件空间", status=400)
        if path == "messages.jsonl":
            return "history", None
        if len(parts) == 3 and parts[:2] == ["skill_inputs", "attachment"]:
            attachment = get_attachments().metadata(str(uid), parts[2])["attachment"]
            if attachment["session_id"] != sid:
                raise MediaError("附件不属于当前会话", status=404)
            return "attachment", attachment
        if len(parts) == 3 and parts[:2] == ["skill_inputs", "upload"]:
            asset = self.uploads.asset(uid, parts[2]).model_dump()
            if asset["scope"] != "upload" or asset["session_id"] != sid:
                raise MediaError("上传文件不属于当前会话", status=404)
            return "reference", FileReference(kind="data", id=asset["id"], sha256=asset["sha256"])
        if len(parts) >= 3 and parts[:2] == ["skill_inputs", "project"]:
            from .project_files import ProjectFiles

            session = db.repo.get_session(sid, uid)
            project_id = session.get("project_id") if isinstance(session, dict) else None
            if not project_id:
                raise MediaError("当前会话未关联项目目录", status=404)
            _, root = ProjectFiles._project_root(project_id)
            rel, target = ProjectFiles._safe_target(root, "/".join(parts[2:]))
            referenced = {entry.project_path for _, entry in self._session_project_input_entries(uid, sid)}
            if rel not in referenced:
                raise MediaError("该项目文件未在当前对话引用", status=404)
            return "project", (project_id, rel, target)
        if len(parts) >= 4 and parts[:2] == ["skill_inputs", "attachments"]:
            run = self.workspace.owned_run(uid, parts[2])
            if run["session_id"] != sid:
                raise MediaError("任务不属于当前会话", status=404)
            _, directory = self.workspace._run_directory(uid, sid, parts[2])
            try:
                prefix = self._resolve_run_inputs_prefix(directory) or "inputs"
            finally:
                os.close(directory)
            return "run", (parts[2], f"{prefix}/" + "/".join(parts[3:]))
        if len(parts) == 2 and parts[0] == "skill_inputs":
            asset = self.uploads.asset(uid, parts[1].split("_", 1)[0]).model_dump()
            if asset["scope"] != "input" or asset["session_id"] != sid or asset_name(asset["id"], asset["filename"], "input") != parts[1]:
                raise MediaError("会话输入不存在", status=404)
            return "reference", FileReference(kind="data", id=asset["id"], sha256=asset["sha256"])
        if len(parts) == 2 and parts[0] == "artifacts":
            asset = self.workspace.artifact(uid, parts[1].split("_", 1)[0])
            if asset["session_id"] != sid or asset["id"] + "_" + safe_filename(asset["filename"]) != parts[1]:
                raise MediaError("会话工件不存在", status=404)
            return "reference", FileReference(kind="artifact", id=asset["id"], sha256=asset["sha256"])
        if len(parts) >= 3 and parts[0] in _RUN_FILES_ALIASES:
            run = self.workspace.owned_run(uid, parts[1])
            if run["session_id"] != sid:
                raise MediaError("任务不属于当前会话", status=404)
            rel = "/".join(parts[2:])
            storage = db.repo.run_storage(uid, parts[1])
            if storage and storage["layout"] == "project":
                rel_norm = self.workspace._file_path(uid, sid, parts[1], rel)
                allowed = {
                    item["path"]
                    for item in self._run_intermediate_files(uid, sid, run, layout="project")
                }
                if rel_norm not in allowed:
                    raise MediaError("该文件不属于此次任务生成的中间文件", status=404)
            return "run", (parts[1], rel)
        raise MediaError("文件不存在", status=404)

    @staticmethod
    def history(uid, sid):
        if db.repo.get_session(sid, uid) is None:
            raise MediaError("会话不存在", status=404)
        for message in db.repo.get_messages(sid):
            yield (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")

    @staticmethod
    def document(name, data: bytes, *, truncated=False, sha256=None):
        try:
            if b"\0" in data:
                raise UnicodeError
            text = codecs.getincrementaldecoder("utf-8")().decode(data, final=not truncated)
        except UnicodeError:
            return BrowserDocument(name=name, text=None, truncated=truncated, sha256=sha256,
                reason="该文件暂不支持在线预览，请下载查看。")
        return BrowserDocument(name=name, text=text, truncated=truncated, sha256=sha256,
            reason="文件较大，当前仅预览前 256 KB，下载可查看完整内容。" if truncated else "")

    def read(self, uid, sid, *, space="session", path="") -> BrowserDocument:
        kind, value = self.resolve(uid, sid, space, path)
        if kind == "history":
            data = bytearray()
            for line in self.history(uid, sid):
                data.extend(line[:max(0, TEXT_BYTES + 1 - len(data))])
                if len(data) > TEXT_BYTES:
                    break
            return self.document("messages.jsonl", bytes(data[:TEXT_BYTES]), truncated=len(data) > TEXT_BYTES)
        if kind == "attachment":
            result = get_attachments().read(str(uid), value["id"])
            data = result["data"]
            return self.document(value["filename"], data[:TEXT_BYTES], truncated=len(data) > TEXT_BYTES,
                                 sha256=hashlib.sha256(data).hexdigest())
        if kind == "run":
            file = self.workspace.read_file(uid, value[0], value[1], binary=True)
            return self.document(value[1].split("/")[-1], file["data"][:TEXT_BYTES],
                truncated=file["size_bytes"] > TEXT_BYTES, sha256=file["sha256"])
        if kind == "project":
            _, rel, target = value
            if target.is_dir():
                return BrowserDocument(name=rel, text=None, truncated=False, sha256=None,
                    reason="该地理数据库暂不支持文本预览，可在地图中打开。")
            digest = hashlib.sha256()
            head = bytearray()
            total_size = 0
            with target.open("rb") as fh:
                while chunk := fh.read(CHUNK_BYTES):
                    total_size += len(chunk)
                    digest.update(chunk)
                    if len(head) < TEXT_BYTES + 1:
                        head.extend(chunk[:TEXT_BYTES + 1 - len(head)])
            return self.document(rel, bytes(head[:TEXT_BYTES]), truncated=total_size > TEXT_BYTES, sha256=digest.hexdigest())
        with self.open_reference(uid, value) as (metadata, source):
            data = source.read(TEXT_BYTES + 1)
            return self.document(metadata["filename"], data[:TEXT_BYTES], truncated=len(data) > TEXT_BYTES, sha256=metadata["sha256"])

    def import_file(self, uid, sid, rid, reference, path):
        self.ensure(uid, sid)
        run = self.workspace.owned_run(uid, rid)
        if run["session_id"] != sid:
            raise MediaError("目标任务不属于当前会话", status=404)
        with self.open_reference(uid, reference) as (metadata, source):
            return self.workspace.import_file(uid, rid, path, source, metadata["size_bytes"], reference.sha256)
