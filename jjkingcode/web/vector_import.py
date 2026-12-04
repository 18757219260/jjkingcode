"""Resolve owned, versioned bytes before invoking a constrained vector parser."""
import base64
import hashlib

from jjkingcode.common.media import MediaError
from .artifact_preview import validate_geojson
from .gis_runtime import run_gis_worker
from .session_files import SessionFiles
from .vector_formats import MAX_SOURCE_BYTES
from .vector_protocol import VectorImportRequest, VectorImportResult


def import_vector_assets(uid: int, request: VectorImportRequest) -> VectorImportResult:
    service = SessionFiles()
    try:
        selected = service.references(uid, request.sources, max_bytes=MAX_SOURCE_BYTES)
    except MediaError as exc:
        if exc.code == "input_too_large":
            raise MediaError("矢量导入原件合计超过8MiB，请拆分数据集", code="vector_too_large", status=413) from exc
        raise
    files = []
    for reference, expected in selected:
        with service.open_reference(uid, reference) as (metadata, source):
            data = source.read(MAX_SOURCE_BYTES + 1)
        if len(data) != expected["size_bytes"] or hashlib.sha256(data).hexdigest() != reference.sha256:
            raise MediaError("导入原件内容或版本已变化", code="input_version_conflict", status=409)
        files.append({"filename": metadata["filename"], "data": base64.b64encode(data).decode("ascii")})
    result = run_gis_worker({"mode": "import", "files": files, "crs": request.crs,
                             "override_crs": request.override_crs, "encoding": request.encoding,
                             **({"layer": request.layer} if request.layer else {})})
    stats = validate_geojson(result["data"])
    return VectorImportResult.model_validate({**result, "source_refs": [reference.model_dump() for reference, _ in selected],
        "feature_count": stats["feature_count"], "vertex_count": stats["vertex_count"]})
