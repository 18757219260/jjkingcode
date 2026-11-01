"""Raster metadata is read only from owned, immutable TIFF snapshots."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_fastapi_web import new_session, register, web_app
from test_session_files import ended_run, file_app, upload_data
from jjkingcode.common.media import MediaError
from jjkingcode.web import db, gis_runtime
from jjkingcode.web.raster_service import RasterService


def publish(fixture, filename, content):
    _, _, _, uid, _, _ = fixture
    store, run, _ = ended_run(fixture)
    (Path(run["workspace"]) / filename).write_bytes(content)
    return store.publish_file(uid, run["id"], filename, hashlib.sha256(content).hexdigest())


def test_raster_info_requires_owned_versioned_tiff_before_optional_worker(file_app):
    client, app, _, uid, _, _ = file_app
    artifact = publish(file_app, "small.tif", b"II*\x00" + b"\x00" * 16)
    endpoint = f'/api/artifacts/{artifact["id"]}/raster-info'
    assert client.get(endpoint, params={"sha256": "0" * 64}).status_code == 409
    visitor = TestClient(app)
    try:
        _, headers = register(visitor, "rastervisitor")
        new_session(visitor, headers)
        assert visitor.get(endpoint, params={"sha256": artifact["sha256"]}).status_code == 404
    finally:
        visitor.close()
    with pytest.raises(MediaError) as error:
        RasterService().artifact(uid, artifact["id"], artifact["sha256"])
    assert error.value.code == "raster_not_ready" or error.value.code == "invalid_raster"


def test_raster_info_rejects_non_raster_assets(file_app):
    client, _, _, _, _, _ = file_app
    artifact = publish(file_app, "table.csv", b"x,y\n1,2\n")
    response = client.get(f'/api/artifacts/{artifact["id"]}/raster-info', params={"sha256": artifact["sha256"]})
    assert response.status_code == 415
    data = upload_data(file_app, b"plain text", "notes.txt")
    response = client.get(f'/api/data-assets/{data["id"]}/raster-info', params={"sha256": data["sha256"]})
    assert response.status_code == 415


def test_raster_info_returns_explicit_optional_dependency_state(file_app, monkeypatch):
    client, _, _, _, _, _ = file_app
    artifact = publish(file_app, "small.tif", b"II*\x00" + b"\x00" * 16)
    actual = importlib.util.find_spec
    monkeypatch.setattr(gis_runtime.importlib.util, "find_spec", lambda name: None if name == "rasterio" else actual(name))
    response = client.get(f'/api/artifacts/{artifact["id"]}/raster-info', params={"sha256": artifact["sha256"]})
    assert response.status_code == 503
    assert response.json()["code"] == "raster_not_ready"


@pytest.mark.skipif(importlib.util.find_spec("rasterio") is None, reason="真实GeoTIFF检查需要可选rasterio依赖")
def test_real_geotiff_metadata_for_artifact_data_and_frozen_resource(file_app):
    import numpy as np
    import rasterio
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    client, _, _, uid, _, _ = file_app
    profile = {"driver": "GTiff", "width": 3, "height": 2, "count": 1, "dtype": "uint16",
               "crs": "EPSG:4326", "transform": from_origin(120, 31, 0.01, 0.01), "nodata": 65535}
    with MemoryFile() as memory:
        with memory.open(**profile) as dataset:
            dataset.write(np.array([[1, 2, 3], [4, 5, 65535]], dtype="uint16"), 1)
        geotiff = memory.read()

    artifact = publish(file_app, "sample.tif", geotiff)
    endpoint = f'/api/artifacts/{artifact["id"]}/raster-info'
    response = client.get(endpoint, params={"sha256": artifact["sha256"]})
    assert response.status_code == 200, response.text
    info = response.json()
    assert (info["width"], info["height"], info["pixel_count"], info["crs"]) == (3, 2, 6, "EPSG:4326")
    assert info["bands"][0]["dtype"] == "uint16" and info["bands"][0]["nodata"] == 65535
    assert info["bounds"] == pytest.approx([120, 30.98, 120.03, 31])
    assert response.headers["cache-control"] == "private, no-store"

    tile_endpoint = f'/api/artifacts/{artifact["id"]}/raster-tiles/0/0/0.png'
    tile_params = {"sha256": artifact["sha256"], "mode": "singleband", "band": 1,
                   "vmin": 0, "vmax": 10, "palette": "gray"}
    tile = client.get(tile_endpoint, params=tile_params)
    assert tile.status_code == 200 and tile.headers["content-type"] == "image/png"
    assert tile.content.startswith(b"\x89PNG\r\n\x1a\n")
    repeated_tile = client.get(tile_endpoint, params=tile_params)
    assert repeated_tile.status_code == 200 and repeated_tile.content == tile.content

    point_endpoint = f'/api/artifacts/{artifact["id"]}/raster-point'
    point_params = {"sha256": artifact["sha256"], "longitude": 120.005, "latitude": 30.995}
    point = client.get(point_endpoint, params=point_params)
    assert point.status_code == 200
    assert point.json()["inside"] is True and point.json()["bands"][0]["raw_value"] == 1
    assert point.json()["bands"][0]["physical_value"] == 1
    nodata = client.get(point_endpoint, params={**point_params, "longitude": 120.025, "latitude": 30.985})
    assert nodata.status_code == 200 and nodata.json()["bands"][0]["is_nodata"] is True
    outside = client.get(point_endpoint, params={**point_params, "longitude": 121, "latitude": 31})
    assert outside.status_code == 200 and outside.json()["inside"] is False

    assert client.get(tile_endpoint, params={**tile_params, "sha256": "0" * 64}).status_code == 409
    assert client.get(point_endpoint, params={**point_params, "sha256": "0" * 64}).status_code == 409
    visitor = TestClient(file_app[1])
    try:
        _, headers = register(visitor, "rasterassetvisitor")
        new_session(visitor, headers)
        assert visitor.get(tile_endpoint, params=tile_params).status_code == 404
        assert visitor.get(point_endpoint, params=point_params).status_code == 404
    finally:
        visitor.close()

    reference = upload_data(file_app, geotiff, "upload.tif")
    uploaded = client.get(f'/api/data-assets/{reference["id"]}/raster-info', params={"sha256": reference["sha256"]})
    assert uploaded.status_code == 200 and uploaded.json()["sha256"] == reference["sha256"]

    store, run, _ = ended_run(file_app)
    (Path(run["workspace"]) / "source.tif").write_bytes(geotiff)
    raster_layer = {"type": "raster", "id": "surface", "source": {"type": "file", "file_path": "source.tif"},
                    "rendering": {"mode": "singleband", "band": 1, "range": [0, 10], "unit": "m"}}
    document = {"kind": "viz.gis.map", "version": 1, "payload": {"layers": [raster_layer]}}
    raw = json.dumps(document).encode()
    (Path(run["workspace"]) / "surface.viz").write_bytes(raw)
    bundle = store.publish_file(uid, run["id"], "surface.viz", hashlib.sha256(raw).hexdigest())
    resource = db.repo.list_artifact_resources(uid, bundle["id"])[0]
    frozen = client.get(f'/api/artifacts/{bundle["id"]}/resources/{resource["asset_id"]}/raster-info',
                        params={"sha256": resource["sha256"]})
    assert frozen.status_code == 200 and frozen.json()["sha256"] == resource["sha256"]
