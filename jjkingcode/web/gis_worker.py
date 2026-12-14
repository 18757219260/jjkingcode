"""Trusted isolated GIS entry point; no uploaded code is imported or executed."""
from __future__ import annotations

import json
from pathlib import Path
import sys

# -I excludes both the upload cwd and PYTHONPATH. Only our trusted source root is added.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
try:
    import os, pwd
    _user_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    _user_site = _user_home / f".local/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    if _user_site.is_dir() and str(_user_site) not in sys.path:
        sys.path.append(str(_user_site))
except Exception:
    pass
from jjkingcode.common.media import MediaError


def _run(request):
    from jjkingcode.web.artifact_preview import validate_geojson
    if request.get("mode") == "import":
        from jjkingcode.web.vector_formats import import_vectors
        return import_vectors(request)
    if request.get("mode") == "topology":
        from shapely.geometry import shape
        from jjkingcode.web.map_protocol import MAX_MAP_FEATURES, MAX_MAP_VERTICES
        features = request["features"]
        validate_geojson(features, max_features=MAX_MAP_FEATURES, max_vertices=MAX_MAP_VERTICES)
        for feature in features.get("features", []):
            geometry = feature.get("geometry")
            if geometry is not None and not shape(geometry).is_valid:
                raise MediaError("地图几何存在自相交等拓扑错误，请检查原文件", code="invalid_gis_geometry")
        return {"valid": True}
    raise MediaError("GIS解析模式无效", code="invalid_gis_input")


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        request = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024 + 1))
        result = _run(request)
    except MediaError as exc:
        result = {"error": exc.message, "code": exc.code, "status": exc.status}
    except ImportError:
        result = {"error": "受限GIS解析依赖或运行环境尚未就绪", "code": "gis_not_ready", "status": 503}
    except Exception:
        result = {"error": "GIS数据无效或解析资源超限", "code": "invalid_gis_input", "status": 422}
    sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
