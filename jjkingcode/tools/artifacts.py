"""Publish outputs from the current authenticated Web workspace, for any Skill."""
from __future__ import annotations

import json
import re

from jjkingcode.common.media import MediaError
from jjkingcode.tools.registry import ToolDef, ToolOutcome, register_tool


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
            code = exc.code if isinstance(exc.code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", exc.code) else "artifact_unavailable"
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
        schema = PublicationRequest.model_json_schema()
    except ImportError:
        pass
    register_tool(ToolDef(
        name="PublishArtifact",
        schema={
            "name": "PublishArtifact",
            "description": (
                "Publish completed output files from the current Web run workspace. "
                "Provide either one relative file_path with optional title, or items (1-20 files) with an optional collection title. "
                "Each item has file_path, optional title, group (display heading only), and actions ['preview','download'] or a subset. "
                "Use optional scope_key (e.g. project:q2) to file results within the current project. "
                "Provenance may contain public input labels, input_versions and processing parameters only; never include secrets or private URLs. "
                "Batch items inherit scope_key and provenance unless overridden. "
                "Array order controls presentation; each item represents an actual file. "
                "Single-file success returns status=published and a real id; batch returns version=1, status=published|partial|error, "
                "artifacts [{index,id,actions}] and errors [{index,code}]. Indices refer to items; keep successes and retry only failed items. "
                "The server limits actions to available preview/download capabilities, offering download for unsupported previews. "
                "Supports CSV, text/JSON, PNG/JPEG, safe static HTML, GeoJSON, "
                "and chart JSON: {type:'chart',chart_type:'line'|'bar'|'scatter',title:'...',"
                "x:[...],series:[{name:'...',values:[...]}]}. "
                "Also supports declarative .viz JSON, e.g. {kind:'viz.gis.map',version:1,payload:{layers:"
                "[{id:'points',type:'vector',source:{type:'file',file_path:'points.geojson'}}]}}. "
                "Write dependencies inside this run first; publication freezes them with hashes. "
                "Use viz.chart for the chart payload above; no executable options or arbitrary URLs. "
                "PDF page text and XLSX tables are bounded local previews. GeoTIFF/TIFF files can be published as raster assets with Rasterio metadata, Leaflet XYZ rendering, and raw/scale-offset pixel lookup; rasterio is optional, unknown CRS is never guessed, and AMap does not overlay raster tiles. "
                "For a .viz raster layer, copy map_rendering from Read's raster report into rendering to reproduce its resolved gray or RGB display (including float rasters). Use the same self-contained TIFF; legacy rgb still requires integer bands. "
                "Report successful publication using the returned real artifact ids. "
                "Publishing is separate from a Skill's business record persistence."
            ),
            "input_schema": schema,
        },
        func=_publish_artifact, read_only=False, concurrent_safe=False,
        cacheable=False, invalidates_cache=True,
    ))


register_artifact_tools()
