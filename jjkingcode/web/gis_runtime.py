"""Bounded GIS worker bridge; uploaded files never select executable code."""
from __future__ import annotations

import atexit
import importlib.util
import json
import os
from pathlib import Path
import queue
import site
import subprocess
import sys
import tempfile
import threading
import time

from jjkingcode.common.media import MediaError

_slots = threading.BoundedSemaphore(2)
MAX_REQUEST_BYTES = 12 * 1024 * 1024
_WORKER_POOL_LOCK = threading.Lock()
_WORKER_POOL: queue.LifoQueue | None = None
_WORKER_SCRIPT = str(Path(__file__).with_name("raster_worker.py"))
_POOL_HOME: tempfile.TemporaryDirectory | None = None


def _raster_env(directory: str) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": directory,
        "USERPROFILE": directory,
        "LANG": "C.UTF-8",
        "JJKINGCODE_DISABLE_PLUGINS": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "PROJ_NETWORK": "OFF",
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "GDAL_PAM_ENABLED": "NO",
        "GDAL_CACHEMAX": "128",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": "",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }
    try:
        user_site = site.getusersitepackages()
        if isinstance(user_site, str) and Path(user_site).is_dir():
            env["JJKINGCODE_USER_SITE"] = user_site
    except Exception:
        pass
    return env


def _spawn_raster_worker() -> subprocess.Popen[bytes]:
    global _POOL_HOME
    with _WORKER_POOL_LOCK:
        if _POOL_HOME is None:
            _POOL_HOME = tempfile.TemporaryDirectory(prefix="jjkingcode-raster-pool-")
        home_dir = _POOL_HOME.name
    return subprocess.Popen(
        [sys.executable, "-I", "-B", _WORKER_SCRIPT, "--loop"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=home_dir,
        env=_raster_env(home_dir),
    )


def _close_worker(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except Exception:
                pass


def shutdown_raster_workers() -> None:
    global _WORKER_POOL, _POOL_HOME
    with _WORKER_POOL_LOCK:
        pool, _WORKER_POOL = _WORKER_POOL, None
        home, _POOL_HOME = _POOL_HOME, None
    if pool is not None:
        while True:
            try:
                proc = pool.get_nowait()
            except queue.Empty:
                break
            _close_worker(proc)
    if home is not None:
        try:
            home.cleanup()
        except OSError:
            pass


atexit.register(shutdown_raster_workers)


def _read_worker_line(proc: subprocess.Popen[bytes], timeout_s: float) -> bytes:
    """Read one JSON response line from worker stdout within bounded wall-clock timeout."""
    result_box: list[bytes] = []
    err_box: list[BaseException] = []

    def _reader() -> None:
        try:
            assert proc.stdout is not None
            result_box.append(proc.stdout.readline(2 * 1024 * 1024 + 2))
        except BaseException as exc:
            err_box.append(exc)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    t.join(timeout_s)
    if t.is_alive():
        _close_worker(proc)
        raise subprocess.TimeoutExpired("raster_worker", timeout_s)
    if err_box:
        raise err_box[0]
    return result_box[0] if result_box else b""


def gis_dependencies() -> dict[str, bool]:
    return {name: importlib.util.find_spec(module) is not None for name, module in
            (("xml", "defusedxml"), ("shapefile", "shapefile"), ("crs", "pyproj"),
             ("topology", "shapely"), ("raster", "rasterio"))}


def run_raster_worker(path: Path, request: dict) -> dict:
    global _WORKER_POOL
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
    proc: subprocess.Popen[bytes] | None = None
    reusable = False
    try:
        with _WORKER_POOL_LOCK:
            if _WORKER_POOL is None:
                _WORKER_POOL = queue.LifoQueue(maxsize=2)
            pool = _WORKER_POOL
        while True:
            try:
                candidate = pool.get_nowait()
            except queue.Empty:
                break
            if candidate.poll() is None:
                proc = candidate
                break
            _close_worker(candidate)
        if proc is None:
            proc = _spawn_raster_worker()
        try:
            assert proc.stdin is not None
            proc.stdin.write(encoded + b"\n")
            proc.stdin.flush()
            stdout = _read_worker_line(proc, 20.0)
            if not stdout and proc.poll() is None:
                raise EOFError("empty worker response")
        except subprocess.TimeoutExpired as exc:
            _close_worker(proc)
            proc = None
            raise MediaError("栅格处理超时，未完成", code="raster_timeout", status=422) from exc
        except (OSError, EOFError, BrokenPipeError):
            _close_worker(proc)
            proc = _spawn_raster_worker()
            try:
                assert proc.stdin is not None
                proc.stdin.write(encoded + b"\n")
                proc.stdin.flush()
                stdout = _read_worker_line(proc, 20.0)
            except subprocess.TimeoutExpired as exc:
                _close_worker(proc)
                proc = None
                raise MediaError("栅格处理超时，未完成", code="raster_timeout", status=422) from exc
            except Exception as exc:
                _close_worker(proc)
                proc = None
                raise MediaError("栅格处理响应无效或超限", code="invalid_raster", status=422) from exc
        if len(stdout) > 2 * 1024 * 1024 or not stdout.endswith(b"\n"):
            _close_worker(proc)
            proc = None
            raise MediaError("栅格处理响应无效或超限", code="invalid_raster", status=422)
        reusable = proc.poll() is None
        try:
            result = json.loads(stdout)
        except (ValueError, UnicodeError) as exc:
            raise MediaError("栅格处理响应无效", code="invalid_raster", status=422) from exc
        if not isinstance(result, dict):
            raise MediaError("栅格处理响应无效", code="invalid_raster", status=422)
        if "error" in result:
            raise MediaError(result["error"], code=result["code"], status=result["status"])
        return result
    finally:
        if proc is not None:
            if reusable:
                with _WORKER_POOL_LOCK:
                    pool = _WORKER_POOL
                if pool is not None:
                    try:
                        pool.put_nowait(proc)
                    except queue.Full:
                        _close_worker(proc)
                else:
                    _close_worker(proc)
            else:
                _close_worker(proc)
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
