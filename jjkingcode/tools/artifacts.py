"""Publish outputs from the current authenticated Web workspace, for any Skill."""
from __future__ import annotations

import json

from jjkingcode.common.media import MediaError
from jjkingcode.tools.registry import ToolDef, register_tool


def _publish_artifact(params: dict, config: dict) -> str:
    try:
        if not isinstance(params, dict) or set(params) - {"file_path", "title"}:
            raise MediaError("只接受 file_path 和可选 title；身份和任务由服务端提供", status=400)
        path, title = params.get("file_path"), params.get("title", "")
        if not isinstance(path, str) or not path or not isinstance(title, str) or len(title) > 200:
            raise MediaError("file_path 须为非空相对路径，title 不超过200字符", status=400)
        from pathlib import PurePosixPath, PureWindowsPath
        p = PurePosixPath(path)
        if p.is_absolute() or PureWindowsPath(path).is_absolute() or "\\" in path or any(part == ".." for part in p.parts):
            raise MediaError("路径不得包含绝对位置或上级目录", code="workspace_path_denied", status=403)
        from jjkingcode.web.workspace import Workspace
        result = Workspace().publish(config, path, title)
    except MediaError as exc:
        result = {"status": "error", "error": exc.message, "code": exc.code}
    except (OSError, ValueError):
        result = {"status": "error", "error": "结果发布失败，任务可能已经停止或文件不可用", "code": "artifact_unavailable"}
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


def register_artifact_tools() -> None:
    register_tool(ToolDef(
        name="PublishArtifact",
        schema={
            "name": "PublishArtifact",
            "description": (
                "Publish a completed output file from the current Web run workspace. "
                "Use a relative file_path, never a host absolute path. Returns a real artifact_id "
                "for preview/download. Supports CSV, text/JSON, PNG/JPEG, safe static HTML, GeoJSON, "
                "and chart JSON: {type:'chart',chart_type:'line'|'bar'|'scatter',title:'...',"
                "x:[...],series:[{name:'...',values:[...]}]}. "
                "Also supports declarative .viz JSON, e.g. {kind:'viz.gis.map',version:1,payload:{layers:"
                "[{id:'points',type:'vector',source:{type:'file',file_path:'points.geojson'}}]}}. "
                "Write dependencies inside this run first; publication freezes them with hashes. "
                "Use viz.chart for the chart payload above; no executable options or arbitrary URLs. "
                "PDF page text and XLSX tables are bounded local previews. GeoTIFF/TIFF files can be published as raster assets with Rasterio metadata, Leaflet XYZ rendering, and raw/scale-offset pixel lookup; rasterio is optional, unknown CRS is never guessed, RGB display requires integer bands, and AMap does not overlay raster tiles. "
                "Do not claim a file is published until status=published. "
                "Publishing is not confirmation of a Skill's business records."
            ),
            "input_schema": {"type": "object", "properties": {
                "file_path": {"type": "string", "description": "Relative path to a fully written file inside this run's workspace."},
                "title": {"type": "string", "maxLength": 200},
            }, "required": ["file_path"], "additionalProperties": False},
        },
        func=_publish_artifact, read_only=False, concurrent_safe=False,
        profiles=frozenset({"standard"}), cacheable=False, invalidates_cache=True,
    ))


register_artifact_tools()
