"""Validate declarative output and prepare immutable, owner-scoped dependencies."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import uuid

from pydantic import ValidationError

from jjkingcode.common.media import MediaError
from . import artifact_preview, db
from .viz_protocol import VIZ_DOCUMENT


@dataclass
class PreparedViz:
    document: dict
    resources: list[dict]
    bundle_sha256: str


def _normalize_title_alias(source: dict, target: dict, alias: str) -> None:
    """Accept display-name aliases without hiding malformed or conflicting values."""
    if alias not in source:
        return
    label = source[alias]
    if not isinstance(label, str):
        raise ValueError("visualization title aliases must be strings")
    if "title" not in target or target["title"] == "":
        target["title"] = label
    elif label and target["title"] != label:
        raise ValueError("conflicting visualization titles")
    del source[alias]


def parse_viz(data: bytes) -> dict:
    if len(data) > artifact_preview.PREVIEW_BYTES:
        raise MediaError("可视化声明超过2MiB，请拆分", code="viz_too_large", status=413)
    value = artifact_preview._json(data)
    if not isinstance(value, dict) or type(value.get("version")) is not int:
        raise MediaError("可视化声明须提供整数版本号", code="invalid_viz")
    try:
        payload = value.get("payload")
        if isinstance(payload, dict):
            _normalize_title_alias(value, payload, "title")
            raw_layers = payload.get("layers")
            if isinstance(raw_layers, list):
                for layer in raw_layers:
                    if isinstance(layer, dict):
                        _normalize_title_alias(layer, layer, "label")
        return VIZ_DOCUMENT.validate_python(value).model_dump(mode="json")
    except (ValidationError, ValueError) as exc:
        raise MediaError("可视化声明无效，请核对类型、版本及允许字段", code="invalid_viz") from exc


def layers(document: dict) -> list[dict]:
    if document["kind"] == "viz.gis.map":
        return document["payload"]["layers"]
    if document["kind"] in {"viz.gis.vector", "viz.gis.raster"}:
        return [document["payload"]]
    return []


class VizService:
    def __init__(self, workspace):
        self.workspace = workspace

    def prepare(self, uid: int, rid: str | None, data: bytes) -> PreparedViz:
        document = parse_viz(data)
        run = self.workspace.owned_run(uid, rid) if rid else None
        remaining = self.workspace.max_bytes - len(data)
        resources, known = [], {}
        features = vertices = 0

        def geometry(value):
            nonlocal features, vertices
            stats = artifact_preview.validate_geojson(value)
            features += max(1, stats["feature_count"])
            vertices += stats["vertex_count"]
            if features > 1000 or vertices > 20000:
                raise MediaError("全部图层与标注合计超过1000要素或20000顶点", code="viz_too_large", status=413)

        if document["kind"] == "viz.gis.map":
            for annotation in document["payload"]["annotations"]:
                geometry(annotation["geometry"])
        for layer in layers(document):
            if layer["type"] in {"xyz", "wms"}:
                continue  # IDs are declarative only; no provider or URL is contacted here.
            source = layer["source"]
            if source["type"] == "inline":
                geometry(source["data"])
                continue
            if source["type"] == "resource":
                raise MediaError("资源ID只能由发布过程生成，请提供文件或已发布资产", code="invalid_viz_source")
            key = json.dumps(source, sort_keys=True, ensure_ascii=False, allow_nan=False)
            if key not in known:
                if len(resources) >= 20 or remaining <= 0:
                    raise MediaError("可视化依赖数量或总字节超限", code="viz_too_large", status=413)
                limit = min(remaining, artifact_preview.PREVIEW_BYTES) if layer["type"] == "vector" else remaining
                if source["type"] == "file":
                    if run is None:
                        raise MediaError("相对文件依赖须先导入任务并发布，不能从上传池直接解析", code="viz_requires_publish")
                    filename = Path(source["file_path"]).name
                    content = self.workspace._read_file(uid, run["session_id"], rid, source["file_path"], limit=limit, allow_empty=False)
                    identifier = uuid.uuid4().hex
                else:
                    metadata, opened = self.workspace.open_artifact(uid, source["asset_id"])
                    with opened:
                        if metadata["sha256"] != source["sha256"]:
                            raise MediaError("依赖资产版本已变化", code="input_version_conflict", status=409)
                        if metadata["size_bytes"] > limit:
                            raise MediaError("可视化依赖超过安全预览或包大小限制", code="viz_too_large", status=413)
                        content = opened.read(limit + 1)
                    filename = metadata["filename"]
                    identifier = uuid.uuid4().hex if rid else source["asset_id"]
                if len(content) > limit:
                    raise MediaError("可视化依赖超限", code="viz_too_large", status=413)
                if filename.lower().endswith((".viz", ".vrt")):
                    raise MediaError("不允许递归可视化或外部栅格引用", code="invalid_viz_source")
                content_type, kind, _ = artifact_preview.describe(filename, content)
                checksum = hashlib.sha256(content).hexdigest()
                if source["type"] == "artifact" and checksum != source["sha256"]:
                    raise MediaError("依赖文件内容已变化", code="input_version_conflict", status=409)
                resource = {"asset_id": identifier, "filename": filename, "content_type": content_type,
                            "kind": kind, "size_bytes": len(content), "sha256": checksum,
                            "data": content, "source_key": key}
                resources.append(resource)
                known[key] = resource
                remaining -= len(content)
            resource = known[key]
            if layer["type"] == "vector":
                if resource["kind"] != "geojson":
                    raise MediaError("矢量图层依赖必须是有效WGS84 GeoJSON", code="invalid_viz_source")
                geometry(artifact_preview._json(resource["data"]))
            elif resource["kind"] != "raster":
                raise MediaError("栅格图层依赖必须是TIFF，禁止VRT和远程协议", code="invalid_viz_source")
            layer["source"] = {"type": "resource" if rid else "artifact", "asset_id": resource["asset_id"], "sha256": resource["sha256"]}
        manifest = sorted(({"source": item["source_key"], "sha256": item["sha256"]} for item in resources), key=lambda item: item["source"])
        bundle = {"root_sha256": hashlib.sha256(data).hexdigest(), "dependencies": manifest}
        digest = hashlib.sha256(json.dumps(bundle, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        return PreparedViz(document, resources, digest)

    def preview(self, uid, asset, data):
        if asset["source"] == "artifact":
            manifest = db.repo.get_viz_manifest(uid, asset["id"])
            if manifest is None or manifest["sha256"] != asset["sha256"]:
                raise MediaError("可视化依赖清单不存在或版本不一致", code="invalid_viz_bundle", status=409)
            document = manifest["document"]
            # Validate stored data again, without resolving original mutable paths.
            validated = VIZ_DOCUMENT.validate_python(document).model_dump(mode="json")
            resources = db.repo.list_artifact_resources(uid, asset["id"])
            public = [{key: item[key] for key in ("asset_id", "filename", "content_type", "kind", "size_bytes", "sha256")} for item in resources]
            return {"kind": "viz", "data": validated, "resources": public,
                    "bundle_sha256": manifest["bundle_sha256"], "truncated": False}
        prepared = self.prepare(uid, None, data)
        public = [{key: item[key] for key in ("asset_id", "filename", "content_type", "kind", "size_bytes", "sha256")} for item in prepared.resources]
        return {"kind": "viz", "data": prepared.document, "resources": public,
                "bundle_sha256": prepared.bundle_sha256, "truncated": False}
