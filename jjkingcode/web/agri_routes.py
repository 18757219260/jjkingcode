"""农事 Skill 的薄 Web 接入：认证上下文与只读领域看板。"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
from pathlib import Path
import re
import sys
import threading
from urllib.parse import parse_qs, unquote

from jjkingcode.common.media import MediaError
from jjkingcode.skill import loader
from .attachments import AttachmentStore
from .attachment_routes import get_attachments
from .responses import RouteResponse, json_response as _json_response, error as _error, valid_id as _valid_id, failure as _failure


_import_lock = threading.RLock()


def _installed_skill(name: str):
    """只使用 loader 已发现的安装路径；不搜索仓库，也不复制 Skill 源码。"""
    skill = next((item for item in loader.load_skills() if item.name == name), None)
    if skill is None or not skill.file_path or skill.file_path.startswith("<"):
        raise ImportError(f"Skill {name} is not installed")
    directory = Path(skill.file_path).resolve().parent
    initializer = directory / "__init__.py"
    if not initializer.is_file():
        raise ImportError(f"Skill {name} does not provide its Python entry point")
    module_name = "_installed_skill_" + hashlib.sha256(str(directory).encode()).hexdigest()[:16]
    with _import_lock:
        if module_name not in sys.modules:
            spec = importlib.util.spec_from_file_location(module_name, initializer,
                submodule_search_locations=[str(directory)])
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                sys.modules.pop(module_name, None)
                raise
        return sys.modules[module_name]


def get_backend():
    """获取农事领域核心模块：优先标准直接导入，回退到技能加载器路径。"""
    try:
        import agri_structed
        for child in ("schema", "validation", "storage", "agent_tools"):
            importlib.import_module("agri_structed." + child)
        return agri_structed
    except ImportError:
        module = _installed_skill("agri-structed")
        for child in ("schema", "validation", "storage", "agent_tools"):
            importlib.import_module(module.__name__ + "." + child)
        return module


def register_skill_tools() -> bool:
    try:
        backend = get_backend()
    except (ImportError, OSError):
        return False

    def sources(uid, sid, identifiers):
        try:
            return get_attachments().sources(uid, sid, identifiers)
        except MediaError as exc:
            raise backend.validation.RecordError(exc.message, code=exc.code, status=exc.status, details=exc.details) from exc

    backend.agent_tools.register(attachment_sources=sources)
    return True


def _safe_skill_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"https?://\S+|(?:/home/|/Users/|[A-Za-z]:\\)\S+", "", value)
    text = re.sub(r"(?i)(api[-_ ]?key|token|secret)\s*[:=]\s*\S+", r"\1: [已隐藏]", text)
    text = re.sub(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{12,}\b|\bAIza[A-Za-z0-9_-]{20,}", "[已隐藏]", text)
    return " ".join(text.split())[:limit]


def _skill_summaries() -> dict:
    items = []
    for skill in loader.load_skills():
        name = _safe_skill_text(skill.name, 80)
        description = _safe_skill_text(skill.description, 240)
        if name and re.search(r"agri|农事|农业|水稻|小麦|施肥|灌溉", name + description, re.I):
            items.append({"name": name, "description": description, "status": "available"})
    return {"status": "available" if items else "not_ready", "items": items}


def _mcp_connection_status() -> dict:
    module = sys.modules.get("jjkingcode.mcp_client.tools")
    getter = getattr(module, "get_connect_errors", None) if module else None
    if not callable(getter):
        return {"status": "unknown", "errors_count": None, "message": "未发现可安全读取的缓存状态；本页面不会初始化或连接 MCP。"}
    try:
        errors = getter()
        count = sum(bool(value) for value in errors.values()) if isinstance(errors, dict) else 0
    except Exception:
        return {"status": "unknown", "errors_count": None, "message": "缓存状态读取失败；本页面不会初始化或连接 MCP。"}
    return {"status": "unknown", "errors_count": count, "message": f"连接状态未知；缓存连接错误 {count} 项，不代表已连接。"}


def route(method: str, path: str, query: str, body: object, uid: int, *, get_session_config) -> RouteResponse:
    """农事 HTTP 仅查询；写入由 Skill 工具经过逐次审批后执行。"""
    parts = path.rstrip("/").split("/")
    if parts[:3] != ["", "api", "agri"] or method.upper() != "GET":
        return _error(404, "接口不存在；请在聊天中使用农事 Skill。")
    tail = [unquote(value) for value in parts[3:]]
    values = parse_qs(query)
    try:
        if tail == ["capabilities"]:
            sid = values.get("session_id", [None])[0]
            config = get_session_config(uid, sid) if sid else None
            if sid and config is None:
                return _error(404, "对话不存在")
            ready = register_skill_tools()
            model = bool(config and config.get("model"))
            capabilities = [
                {"id": "structured_record", "name": "农事 Skill 记录", "available": ready,
                 "description": "Skill 提取、校验和预览；明确确认后写入 SQLite。" if ready else "agri structed Skill 未安装或依赖未就绪。"},
                {"id": "text_extraction", "name": "通用 Agent 对话", "available": ready and model,
                 "description": "由当前对话模型调度已安装农事 Skill；未配置模型时不可自动提取。"},
                *AttachmentStore.capabilities(config),
            ]
            return _json_response({"capabilities": capabilities, "skills": _skill_summaries(), "mcp_status": _mcp_connection_status()})
        if tail not in (["context"], ["records"]) and not (len(tail) in (2, 3) and tail[0] == "records"):
            return _error(404, "接口不存在")
        store = get_backend().storage.SQLiteStore()
        if tail == ["context"]:
            return _json_response(store.context(str(uid)))
        if tail == ["records"]:
            return _json_response({"records": store.list_records(str(uid), values.get("plot_id", [None])[0], values.get("season_id", [None])[0])})
        rid = _valid_id(tail[1])
        if not rid:
            return _error(404, "记录不存在")
        if len(tail) == 2:
            return _json_response(store.get_record(str(uid), rid))
        if tail[2] == "export":
            return _json_response(store.get_record(str(uid), rid), headers=f'Content-Disposition: attachment; filename="agri-record-{rid}.json"\r\n')
        return _error(404, "接口不存在")
    except Exception as exc:
        return _failure(exc)
