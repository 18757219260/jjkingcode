"""Versioned, non-secret inputs for owned Web runs and explicit re-execution."""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
import re
import shlex
import shutil
import sys

from jjkingcode.common.media import MediaError


_KEY = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_HASH = re.compile(r"^[a-f0-9]{64}$")
RUNTIMES = {"python": {".py"}, "node": {".js", ".mjs", ".cjs"}, "shell": {".sh"}}


def request_key(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise MediaError("request_key 须为8至128位字母、数字、下划线或短横线", status=400)
    return value


def relative_path(value: object, *, directory: bool = False) -> str:
    if directory and value in ("", "."):
        return ""
    if not isinstance(value, str) or not value or len(value) > 1024 or "\\" in value \
            or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise MediaError("请提供工作目录内的相对路径", status=400)
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")) \
            or len(path.parts) > 16:
        raise MediaError("路径不得包含绝对位置、空段或上级目录", code="workspace_path_denied", status=403)
    return path.as_posix()


def content_hash(value: object, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise MediaError("请先读取文件并提供其 SHA-256 版本", status=400)
    return value


def digest(value: dict) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def attachment_versions(attachments: list[dict]) -> list[dict]:
    result = []
    for item in attachments:
        attachment = item.get("attachment", item)
        result.append({"id": attachment["id"], "version": digest({
            "text": attachment.get("text", ""), "status": attachment.get("status"),
            "metadata": attachment.get("metadata", {}),
            "data_sha256": hashlib.sha256(item["data"]).hexdigest() if isinstance(item.get("data"), bytes) else None,
        })})
    return result


def agent_request(prompt: str, skill_name: str | None, attachments: list[dict], file_refs: list[dict] | None = None,
                  map_context: dict | None = None) -> dict:
    request = {"version": 1, "kind": "agent", "prompt": prompt,
               "skill_name": skill_name, "attachments": attachment_versions(attachments)}
    if file_refs:
        request.update(version=2, file_refs=file_refs)
    if map_context is not None:
        request.update(version=3, map_context=map_context)
    return request


def command_request(value: object) -> dict:
    allowed = {"path", "runtime", "args", "include_paths", "sha256", "timeout", "request_key", "review_file"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise MediaError("运行只接受入口、运行时、参数、输入路径、文件版本和超时", status=400)
    path = relative_path(value.get("path"))
    runtime = value.get("runtime")
    if not isinstance(runtime, str) or runtime not in RUNTIMES or PurePosixPath(path).suffix.lower() not in RUNTIMES[runtime]:
        raise MediaError("运行时与脚本扩展名不匹配", status=400)
    args = value.get("args", [])
    if not isinstance(args, list) or len(args) > 64 or any(
        not isinstance(arg, str) or "\0" in arg or len(arg) > 4096 for arg in args
    ) or sum(len(arg) for arg in args) > 16384:
        raise MediaError("args 须为最多64项的有限文本数组", status=400)
    includes = value.get("include_paths", [path])
    if not isinstance(includes, list) or not 1 <= len(includes) <= 100:
        raise MediaError("请选择1至100项输入文件或目录", status=400)
    includes = list(dict.fromkeys([path, *(relative_path(item) for item in includes)]))
    timeout = value.get("timeout", 300)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 3600:
        raise MediaError("运行超时须为1至3600秒的整数", status=400)
    result = {"version": 1, "kind": "command", "path": path, "runtime": runtime,
              "args": args, "include_paths": includes, "sha256": content_hash(value.get("sha256")),
              "timeout": timeout}
    if "review_file" in value:
        declaration = relative_path(value["review_file"])
        if PurePosixPath(declaration).suffix.lower() != '.json':
            raise MediaError('可审阅结果声明必须是JSON文件', status=400)
        result['review_file'] = declaration
        result['include_paths'] = list(dict.fromkeys([*includes, declaration]))
    return result


def runtime_catalog() -> list[dict]:
    return [{"name": name, "available": name == "python" or bool(shutil.which(
        "node" if name == "node" else "sh")), "extensions": sorted(suffixes)}
        for name, suffixes in RUNTIMES.items()]


def execution_command(spec: dict) -> str:
    name = spec["runtime"]
    executable = sys.executable if name == "python" else shutil.which("node" if name == "node" else "sh")
    if not executable:
        raise MediaError("所选运行时未安装；平台不会自动安装", code="runtime_unavailable", status=409)
    # All arguments, including option-shaped filenames, remain literal argv values.
    entry = "./" + relative_path(spec["path"])
    return shlex.join([executable, *(["-u"] if name == "python" else []), entry, *spec["args"]])
