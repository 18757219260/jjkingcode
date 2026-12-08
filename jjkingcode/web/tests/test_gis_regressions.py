"""Offline GIS regressions: real child pipes and small, locally generated datasets."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import subprocess
import sys
import threading
import time

import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.web import gis_runtime, raster_worker
from jjkingcode.web.raster_cache import RasterCache


def _start_worker(source):
    return subprocess.Popen([sys.executable, "-I", "-c", source], stdin=subprocess.PIPE, stdout=subprocess.PIPE)


@pytest.mark.parametrize("blocked_write", [False, True], ids=["blocked-read", "blocked-write"])
def test_raster_worker_reaps_child_on_pipe_timeout(tmp_path, monkeypatch, blocked_write):
    pytest.importorskip("rasterio")
    gis_runtime.shutdown_raster_workers()
    script = "import sys, time; "
    if not blocked_write:
        script += "sys.stdin.buffer.readline(); "
    worker = _start_worker(script + "time.sleep(6)")
    monkeypatch.setattr(gis_runtime, "_spawn_raster_worker", lambda: worker)
    monkeypatch.setattr(gis_runtime, "_RASTER_TIMEOUT_S", 0.2)
    request = {"mode": "info", "local_fixture": "x" * (256 * 1024)} if blocked_write else {"mode": "info"}
    started = time.monotonic()
    try:
        with pytest.raises(MediaError) as error:
            gis_runtime.run_raster_worker(tmp_path / "local.tif", request)
        assert error.value.code == "raster_timeout"
        assert time.monotonic() - started < 4
        assert worker.poll() is not None
    finally:
        gis_runtime.shutdown_raster_workers()
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=2)


def test_raster_worker_retries_eof_and_reuses_healthy_child(tmp_path, monkeypatch):
    pytest.importorskip("rasterio")
    gis_runtime.shutdown_raster_workers()
    failed = _start_worker("import sys; sys.stdin.buffer.readline()")
    healthy = _start_worker('import sys\nfor _ in sys.stdin: print(\'{"ok": true}\', flush=True)')
    spawns = iter([failed, healthy])
    monkeypatch.setattr(gis_runtime, "_spawn_raster_worker", lambda: next(spawns))
    try:
        for _ in range(2):
            assert gis_runtime.run_raster_worker(tmp_path / "local.tif", {"mode": "info"}) == {"ok": True}
        assert failed.poll() is not None
    finally:
        gis_runtime.shutdown_raster_workers()
        for worker in (failed, healthy):
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=2)


def test_rgb_range_uses_shared_valid_pixels_after_calibration(tmp_path):
    np = pytest.importorskip("numpy")
    rasterio = pytest.importorskip("rasterio")
    source = tmp_path / "masked-rgb.tif"
    data = np.array([[[1, 10, 5000, -999]], [[50, 100, 5000, 9999]], [[150, 200, 5000, 9999]]], dtype="int16")
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(source, "w", driver="GTiff", count=3, width=4, height=1, dtype="int16",
                           transform=rasterio.transform.from_origin(0, 1, 1, 1), nodata=-999) as dataset:
            dataset.write(data)
            dataset.scales = (2.0, 0.5, 1.0)
            dataset.offsets = (10.0, 20.0, 0.0)
            dataset.write_mask(np.array([[255, 255, 0, 255]], dtype="uint8"))
    with rasterio.open(source) as dataset:
        key = raster_worker._file_key(source)
        expected = tuple(np.percentile([12, 30, 45, 70, 150, 200], [2, 98]))
        assert raster_worker._shared_rgb_range(dataset, key, [1, 2, 3]) == expected
        assert raster_worker._shared_rgb_range(dataset, key, [3, 1, 2]) == expected


@pytest.mark.parametrize(("dtype", "values", "expected"), [
    ("uint8", (10, 20, 30), (10, 20, 30, 255)),
    ("int16", (10, 20, 30), (0, 128, 255, 255)),
    ("int16", (10, 10, 10), (128, 128, 128, 255)),
])
def test_rgb_tile_preserves_color_order_and_handles_flat_range(tmp_path, dtype, values, expected):
    np = pytest.importorskip("numpy")
    rasterio = pytest.importorskip("rasterio")
    image = pytest.importorskip("PIL.Image")
    world = raster_worker._WORLD_MERCATOR
    source = tmp_path / "rgb.tif"
    with rasterio.open(source, "w", driver="GTiff", count=3, width=8, height=8, dtype=dtype, crs="EPSG:3857",
                       transform=rasterio.transform.from_bounds(-world, -world, world, world, 8, 8)) as dataset:
        dataset.write(np.stack([np.full((8, 8), value, dtype=dtype) for value in values]))
    png = raster_worker._tile(source, rasterio, {
        "z": 0, "x": 0, "y": 0, "rendering": {"mode": "rgb", "bands": [1, 2, 3]},
    })
    assert image.open(io.BytesIO(png)).getpixel((128, 128)) == expected


def test_overview_build_limits_disk_budget_and_keeps_internal_mask(tmp_path):
    np = pytest.importorskip("numpy")
    rasterio = pytest.importorskip("rasterio")
    source = tmp_path / "large.tif"
    width, height = 2400, 1800
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(source, "w", driver="GTiff", count=2, width=width, height=height, dtype="int16",
                           crs="EPSG:3857", transform=rasterio.transform.from_origin(0, height, 1, 1)) as dataset:
            dataset.write(np.ones((2, height, width), dtype="int16"))
            mask = np.zeros((height, width), dtype="uint8")
            mask[:, width // 2:] = 255
            dataset.write_mask(mask)
    pixels = width * height
    cache = RasterCache(max_overview_bytes=512 * 1024)
    tiny_cache = RasterCache(max_overview_bytes=64)
    try:
        overview = cache.ensure_overview("local", source, pixels=pixels, sync=True)
        assert overview is not None and overview.stat().st_size <= cache.max_overview_bytes
        with rasterio.open(overview) as dataset:
            assert dataset.height * dataset.width * 4 <= cache.max_overview_bytes
            mask = dataset.dataset_mask()
            assert mask[0, 0] == 0 and mask[0, -1] == 255
        overview.unlink()
        renewed = cache.ensure_overview("local", source, pixels=pixels, sync=True)
        assert renewed is not None and cache._overview_bytes == renewed.stat().st_size

        assert tiny_cache.ensure_overview("tiny", source, pixels=pixels, sync=True) is None
        assert list(tiny_cache.overviews_dir.iterdir()) == []
        assert tiny_cache._overview_bytes == 0
    finally:
        cache.close()
        tiny_cache.close()


def test_overview_build_budget_is_shared_across_sources(tmp_path, monkeypatch):
    cache = RasterCache()
    started, release = threading.Event(), threading.Event()
    called = []

    def build(token, source, pixels):
        called.append(source)
        started.set()
        assert release.wait(3)

    monkeypatch.setattr(cache, "_build_overview_file", build)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(cache.ensure_overview, "first", tmp_path / "a.tif", pixels=5_000_000, sync=True)
            try:
                assert started.wait(3)
                assert cache.ensure_overview("second", tmp_path / "b.tif", pixels=5_000_000, sync=True) is None
                assert called == [tmp_path / "a.tif"]
            finally:
                release.set()
            first.result(timeout=3)
    finally:
        cache.close()


def test_vector_search_checks_selected_field_before_limit_and_handles_unicode(tmp_path):
    pytest.importorskip("pyogrio")
    pytest.importorskip("shapely")
    pytest.importorskip("pyproj")
    from jjkingcode.web.vector_tiles import VectorTileService

    source = tmp_path / "plots.geojson"
    properties = [{"name": "target", "zone": "distractor", "note": "target"}] * 401
    properties += [{"name": "correct", "zone": "target"}, {"name": "Straße", "zone": 'Nordstraße "West"'}]
    source.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": record}
        for record in properties
    ]}, ensure_ascii=False), encoding="utf-8")
    service = VectorTileService(cache_dir=tmp_path / "vector-cache")
    try:
        info = service._get_or_build(uid=1, identity_key=["test-plots"], display_name=source.name,
                                     stage_fn=lambda directory: (source, "geojson"))
        tile_id = info["tile_id"]
        assert [row["label"] for row in service.search_features(1, tile_id, "target", field="zone", limit=1)["items"]] == ["correct"]
        assert [row["label"] for row in service.search_features(1, tile_id, 'STRASSE "West"', field="zone")["items"]] == ["Straße"]
        assert [row["label"] for row in service.search_features(1, tile_id, "STRASSE", field="zone")["items"]] == ["Straße"]
        assert service.search_features(1, tile_id, "%", field="zone")["items"] == []
    finally:
        service.close()
