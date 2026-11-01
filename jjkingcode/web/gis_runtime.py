"""Bounded GIS worker bridge; uploaded files never select executable code."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from jjkingcode.common.media import MediaError

_slots = threading.BoundedSemaphore(2)
MAX_REQUEST_BYTES = 12 * 1024 * 1024


def gis_dependencies() -> dict[str, bool]:
    return {name: importlib.util.find_spec(module) is not None for name, module in
            (("xml", "defusedxml"), ("shapefile", "shapefile"), ("crs", "pyproj"),
             ("topology", "shapely"), ("raster", "rasterio"))}


def run_raster_worker(path: Path, request: dict) -> dict:
    if importlib.util.find_spec("rasterio") is None:
        raise MediaError("栅格预览需要可选依赖rasterio；不会自动安装", code="raster_not_ready", status=503)
    payload = {**request, "path": str(path)}
    try:
        encoded = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise MediaError("栅格请求参数无效", code="invalid_raster", status=400) from exc
    if len(encoded) > 8192:
        raise MediaError("栅格请求参数超过限制", code="invalid_raster", status=400)
    if not _slots.acquire(timeout=20):
        raise MediaError("GIS解析正在处理其他数据，请稍后重试", code="gis_busy", status=503)
    try:
        directory = path.parent
        environment = {"PATH": os.environ.get("PATH", ""), "HOME": str(directory), "USERPROFILE": str(directory),
            "LANG": "C.UTF-8", "JJKINGCODE_DISABLE_PLUGINS": "1", "PYTHON_DOTENV_DISABLED": "1",
            "PROJ_NETWORK": "OFF", "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_PAM_ENABLED": "NO",
            "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": "", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1"}
        try:
            process = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("raster_worker.py"))],
                input=encoded, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20,
                cwd=directory, env=environment)
        except subprocess.TimeoutExpired as exc:
            raise MediaError("栅格处理超时，未完成", code="raster_timeout", status=422) from exc
        if process.returncode or len(process.stdout) > 2 * 1024 * 1024:
            raise MediaError("栅格处理响应无效或超限", code="invalid_raster", status=422)
        try:
            result = json.loads(process.stdout)
        except (ValueError, UnicodeError) as exc:
            raise MediaError("栅格处理响应无效", code="invalid_raster", status=422) from exc
        if not isinstance(result, dict):
            raise MediaError("栅格处理响应无效", code="invalid_raster", status=422)
        if "error" in result:
            raise MediaError(result["error"], code=result["code"], status=result["status"])
        return result
    finally:
        _slots.release()


def run_gis_worker(request: dict) -> dict:
    try:
        payload = json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise MediaError("GIS输入格式无效", code="invalid_gis_input") from exc
    if len(payload) > MAX_REQUEST_BYTES:
        raise MediaError("GIS解析输入超过安全预算", code="gis_too_large", status=413)
    if not _slots.acquire(timeout=20):
        raise MediaError("GIS解析正在处理其他数据，请稍后重试", code="gis_busy", status=503)
    try:
        with tempfile.TemporaryDirectory(prefix="jjkingcode-gis-worker-") as directory:
            environment = {"PATH": os.environ.get("PATH", ""), "HOME": directory, "USERPROFILE": directory,
                "LANG": "C.UTF-8", "JJKINGCODE_DISABLE_PLUGINS": "1", "PYTHON_DOTENV_DISABLED": "1",
                "PROJ_NETWORK": "OFF", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
            try:
                process = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("gis_worker.py"))],
                    input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20,
                    cwd=directory, env=environment)
            except subprocess.TimeoutExpired as exc:
                raise MediaError("GIS解析超时，未执行或发布数据", code="gis_timeout", status=422) from exc
        if process.returncode or len(process.stdout) > 2 * 1024 * 1024:
            raise MediaError("GIS数据无效或解析资源超限", code="invalid_gis_input")
        try:
            result = json.loads(process.stdout)
        except (ValueError, UnicodeError) as exc:
            raise MediaError("GIS解析响应无效", code="invalid_gis_input") from exc
        if not isinstance(result, dict):
            raise MediaError("GIS解析响应无效", code="invalid_gis_input")
        if "error" in result:
            raise MediaError(result["error"], code=result["code"], status=result["status"])
        return result
    finally:
        _slots.release()


def validate_map_topology(collection: dict) -> None:
    def polygon(geometry):
        if not geometry:
            return False
        return geometry.get("type") in {"Polygon", "MultiPolygon"} or any(polygon(child) for child in geometry.get("geometries", []))
    if not any(polygon(feature.get("geometry")) for feature in collection.get("features", [])):
        return
    if not gis_dependencies()["topology"]:
        raise MediaError("多边形拓扑验证需要可选GIS依赖shapely；不会跳过验证或自动安装", code="gis_not_ready", status=503)
    run_gis_worker({"mode": "topology", "features": collection})
