"""Publish outputs from the current authenticated Web workspace, for any Skill."""
from __future__ import annotations

import json
import re

from jjkingcode.common.media import MediaError
from jjkingcode.tools.registry import ToolDef, ToolOutcome, register_tool, tool_input_schema

_ERROR_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _publish_batch(request, config: dict) -> ToolOutcome:
    from jjkingcode.web.artifact_protocol import ArtifactPublication
    from jjkingcode.web.workspace import Workspace

    store = Workspace()
    artifacts, errors = [], []
    for index, item in enumerate(request.items):
        cancel = config.get("_cancel_check")
        if callable(cancel) and cancel():
            errors.extend({"index": remaining, "code": "not_executed"}
                          for remaining in range(index, len(request.items)))
            break
        try:
            published = store.publish(config, item.file_path, item.title,
                                      **(request.publish_options() | item.publish_options()))
            available = ["download"] if published["kind"] == "download" else ["preview", "download"]
            actions = [action for action in (item.actions or available) if action in available]
            artifacts.append({"index": index, "id": published["id"], "actions": actions or ["download"]})
        except MediaError as exc:
            code = exc.code if isinstance(exc.code, str) and _ERROR_CODE_RE.fullmatch(exc.code) else "artifact_unavailable"
            errors.append({"index": index, "code": code})
            if code in {"run_stopping", "run_not_active"}:
                errors.extend({"index": remaining, "code": "not_executed"}
                              for remaining in range(index + 1, len(request.items)))
                break
        except (OSError, ValueError):
            errors.append({"index": index, "code": "artifact_unavailable"})
    status = "partial" if artifacts and errors else "published" if artifacts else "error"
    result = ArtifactPublication(status=status, artifacts=artifacts, errors=errors)
    # Labels/order already live in the persisted tool inputs. Keep receipts below
    # the Web tool-card and model-context limits rather than duplicating them.
    content = json.dumps(result.model_dump(mode="json"), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return ToolOutcome(content, "error" if errors else "success",
                       "artifact_partial" if artifacts and errors else "artifact_unavailable" if errors else None)


def _publish_artifact(params: dict, config: dict) -> str:
    try:
        from jjkingcode.web.artifact_protocol import PublicationRequest
        try:
            request = PublicationRequest.model_validate(params)
        except ValueError as exc:
            from pydantic import ValidationError
            if isinstance(exc, ValidationError):
                for err in exc.errors():
                    inner = err.get("ctx", {}).get("error")
                    if isinstance(inner, MediaError):
                        raise inner
            if isinstance(getattr(exc, "__cause__", None), MediaError):
                raise exc.__cause__
            raise MediaError("请提供相对file_path和可选title，或1至20项items；每项包含file_path及可选title/group/actions", code="invalid_publication", status=400) from exc
        if request.items is not None:
            return _publish_batch(request, config)
        from jjkingcode.web.workspace import Workspace
        result = Workspace().publish(config, request.file_path, request.title, **request.publish_options())
    except MediaError as exc:
        result = {"status": "error", "error": exc.message, "code": exc.code}
        return ToolOutcome(json.dumps(result, ensure_ascii=False, allow_nan=False), "error", exc.code)
    except (OSError, ValueError):
        result = {"status": "error", "error": "结果发布失败，任务可能已经停止或文件不可用", "code": "artifact_unavailable"}
        return ToolOutcome(json.dumps(result, ensure_ascii=False, allow_nan=False), "error", "artifact_unavailable")
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


def register_artifact_tools() -> None:
    schema = {"type": "object", "properties": {
        "file_path": {"type": "string", "description": "Relative path to a fully written file inside this run's workspace."},
        "title": {"type": "string", "maxLength": 200},
    }, "required": ["file_path"], "additionalProperties": False}
    try:
        from jjkingcode.web.artifact_protocol import PublicationRequest
        schema = tool_input_schema(PublicationRequest)
    except ImportError:
        pass
    register_tool(ToolDef(
        name="PublishArtifact",
        schema={
            "name": "PublishArtifact",
            "description": (
                "Publish completed Web workspace files, not business records. Use relative file_path or 1–20 ordered items. "
                "Group is display-only. Items inherit project scope_key and provenance unless overridden. "
                "Only public input labels, input_versions and parameters; never secrets or private URLs. "
                "Report returned IDs. For partial batches match artifacts/errors by index and retry failures only. "
                "Preview/download actions depend on server support; download fallback. CSV, text/JSON, PNG/JPEG, safe HTML, GeoJSON "
                "and chart JSON: {type:'chart',chart_type:'line'|'bar'|'scatter',title:'...',"
                "x:[...],series:[{name:'...',values:[...]}]}. "
                "Also supports declarative .viz JSON, e.g. {kind:'viz.gis.map',version:1,payload:{layers:"
                "[{id:'points',type:'vector',source:{type:'file',file_path:'points.geojson'}}]}}. "
                "Write dependencies inside this run first; publication freezes them with hashes. "
                "Use viz.chart for the chart payload above; no executable options or arbitrary URLs. "
                "Bounded PDF/XLSX previews. GeoTIFF/TIFF: optional Rasterio metadata, Leaflet XYZ, raw/calibrated pixels. "
                "Never guess CRS; no AMap raster overlay. For .viz copy Read's map_rendering into rendering for the same "
                "self-contained TIFF (gray/RGB, including floats); legacy rgb needs integer bands."
            ),
            "input_schema": schema,
        },
        func=_publish_artifact, read_only=False, concurrent_safe=False,
        cacheable=False, invalidates_cache=True,
    ))


register_artifact_tools()
