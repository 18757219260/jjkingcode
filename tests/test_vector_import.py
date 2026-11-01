"""Synthetic vector imports; real worker parsing, no providers or user data."""
from __future__ import annotations

import base64
import copy
import io
import json
import stat
import zipfile

import pytest
from fastapi.testclient import TestClient

from jjkingcode.common.media import MediaError
from jjkingcode.web import db
from jjkingcode.web.gis_runtime import gis_dependencies, run_gis_worker
from jjkingcode.web.vector_formats import _files
from test_fastapi_web import web_app, register, new_session
from test_session_files import file_app, upload_data


POINT = {"type": "Feature", "properties": {"name": "<script>literal</script>"},
         "geometry": {"type": "Point", "coordinates": [120, 30, 5]}}


def source(name, content):
    if not isinstance(content, bytes):
        content = json.dumps(content, ensure_ascii=False).encode()
    return {"filename": name, "data": base64.b64encode(content).decode("ascii")}


def parse(name, content, **kwargs):
    return run_gis_worker({"mode": "import", "files": [source(name, content)], **kwargs})


def archive(name, content, *, mode=None):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as package:
        info = zipfile.ZipInfo(name)
        if mode is not None:
            info.external_attr = mode << 16
        package.writestr(info, content)
    return output.getvalue()


def test_geojson_real_worker_normalizes_without_stale_bbox_or_extensions():
    value = copy.deepcopy(POINT)
    value.update({"id": "point-1", "bbox": [0, 0, 0, 0], "foreign": "not a display field"})
    value["geometry"]["bbox"] = [0, 0, 0, 0]
    result = parse("point.geojson", value)
    assert result["data"]["features"] == [{**POINT, "id": "point-1"}]
    assert result["source_crs"] == result["target_crs"] == "EPSG:4326"
    assert result["transformed"] is False and result["topology_checked"] is False
    assert any("RFC7946" in warning for warning in result["warnings"])


@pytest.mark.parametrize("name,data,expected", [
    ("point.kml", b'<kml><Placemark><name>test</name><Point><coordinates>120,30,5</coordinates></Point></Placemark></kml>', [120, 30, 5]),
    ("point.gpx", b'<gpx><wpt lon="120" lat="30"><ele>5</ele><name>test</name></wpt></gpx>', [120, 30, 5]),
])
def test_xml_real_worker_point_parsing(name, data, expected):
    result = parse(name, data)
    assert result["data"]["features"][0]["geometry"]["coordinates"] == expected
    assert result["format"] == name.rsplit(".", 1)[1]


@pytest.mark.parametrize("data", [
    b'<!DOCTYPE kml [<!ENTITY x "no">]><kml><Placemark><name>&x;</name><Point><coordinates>120,30</coordinates></Point></Placemark></kml>',
    b'<kml><NetworkLink><Link><href>https://example.invalid/a</href></Link></NetworkLink></kml>',
    b'<kml><Placemark><styleUrl>https://example.invalid/style</styleUrl><Point><coordinates>120,30</coordinates></Point></Placemark></kml>',
    b'<kml><Placemark><Point><coordinates>120,30</coordinates></Point><Model /></Placemark></kml>',
])
def test_xml_external_or_unsupported_content_rejected(data):
    with pytest.raises(MediaError) as caught:
        parse("invalid.kml", data)
    assert caught.value.status == 422


@pytest.mark.parametrize("name", ["../point.geojson", "/point.geojson", "C:/point.geojson", "nested.zip", "script.py"])
def test_zip_rejects_paths_nested_archives_and_scripts(name):
    with pytest.raises(MediaError):
        _files({"files": [source("data.zip", archive(name, json.dumps(POINT).encode()))]})


def test_zip_rejects_links_duplicate_basenames_and_entry_budget():
    with pytest.raises(MediaError):
        _files({"files": [source("data.zip", archive("point.geojson", b"x", mode=stat.S_IFLNK | 0o777))]})
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        package.writestr("a/point.geojson", json.dumps(POINT))
        package.writestr("b/point.geojson", json.dumps(POINT))
    with pytest.raises(MediaError):
        _files({"files": [source("data.zip", output.getvalue())]})
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for index in range(129):
            package.writestr(f"{index}.geojson", b"{}")
    with pytest.raises(MediaError) as caught:
        _files({"files": [source("data.zip", output.getvalue())]})
    assert caught.value.status == 413


def test_zip_point_is_parsed_without_extracting_files():
    result = parse("data.zip", archive("folder/point.geojson", json.dumps(POINT).encode()))
    assert result["data"]["features"] == [POINT]


@pytest.mark.parametrize("value", [
    {**POINT, "geometry": {"type": "Point", "coordinates": [181, 30]}},
    {"type": "FeatureCollection", "features": [POINT] * 1001},
    {**POINT, "geometry": {"type": "LineString", "coordinates": [[120, 30]] * 20001}},
    {**POINT, "geometry": {"type": "Point", "coordinates": [True, 30]}},
])
def test_geometry_and_display_budgets_fail_closed(value):
    with pytest.raises(MediaError) as caught:
        parse("invalid.geojson", value)
    assert caught.value.status == 422


def test_unknown_crs_requires_explicit_override_and_never_accepts_pipeline():
    value = {**POINT, "crs": {"type": "name", "properties": {"name": "unknown-local-grid"}}}
    with pytest.raises(MediaError):
        parse("point.geojson", value)
    with pytest.raises(MediaError):
        parse("point.geojson", value, crs="+proj=pipeline", override_crs=True)
    result = parse("point.geojson", value, crs="EPSG:4326", override_crs=True)
    assert result["crs_source"] == "user_override"
    assert result["data"]["features"] == [POINT]


def test_polygon_worker_honors_real_dependency_and_rejects_invalid_topology():
    geometry = {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}
    with pytest.raises(MediaError) as caught:
        parse("polygon.geojson", {**POINT, "geometry": geometry})
    if gis_dependencies()["topology"]:
        assert caught.value.code == "invalid_vector"
    else:
        assert caught.value.code == "gis_not_ready" and caught.value.status == 503


def test_import_api_checks_owner_version_csrf_and_never_creates_run_or_packet(file_app):
    client, app, _, uid, sid, headers = file_app
    reference = upload_data(file_app, json.dumps(POINT).encode(), "point.geojson")
    result = client.post(f"/api/map-imports/{sid}", headers=headers, json={"sources": [reference]})
    assert result.status_code == 200, result.text
    assert result.json()["data"]["features"] == [POINT]
    assert result.json()["source_refs"] == [reference]
    assert result.json()["feature_count"] == result.json()["vertex_count"] == 1
    assert db.repo.list_runs(uid, sid) == []
    assert db.repo.session_input_usage(uid, sid)["files"] == 0
    assert client.post(f"/api/map-imports/{sid}", json={"sources": [reference]}).status_code == 403
    assert client.post(f"/api/map-imports/{sid}", headers=headers, json={"sources": [{**reference, "sha256": "0" * 64}]}).status_code == 409
    duplicate = client.post(f"/api/map-imports/{sid}", headers=headers, json={"sources": [reference, reference]})
    assert duplicate.status_code == 400
    assert duplicate.json()["details"] == [{"field": ["body"], "type": "value_error"}]
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, "vectorvisitor")
        vsid = new_session(visitor, vh)
        assert visitor.post(f"/api/map-imports/{vsid}", headers=vh, json={"sources": [reference]}).status_code == 404
        assert visitor.post(f"/api/map-imports/{sid}", headers=vh, json={"sources": [reference]}).status_code == 404
    finally:
        visitor.close()


@pytest.mark.skipif(not all(gis_dependencies()[key] for key in ("shapefile", "crs", "topology")),
                    reason="真实SHP/CRS/拓扑依赖缺失；不以替身宣称导入通过")
def test_real_shapefile_utm_transform_prj_and_encoding():
    import shapefile
    from pyproj import CRS
    shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    writer = shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POINT, encoding="gbk")
    writer.field("name", "C", size=40)
    writer.point(500000, 0)
    writer.record("测试点")
    writer.close()
    files = [source("point.shp", shp.getvalue()), source("point.shx", shx.getvalue()), source("point.dbf", dbf.getvalue()),
             source("point.prj", CRS.from_epsg(32650).to_wkt().encode()), source("point.cpg", b"GBK")]
    result = run_gis_worker({"mode": "import", "files": files})
    assert result["source_crs"] == "EPSG:32650" and result["transformed"] is True
    assert result["data"]["features"][0]["geometry"]["coordinates"] == pytest.approx([117, 0], abs=1e-7)
    assert result["data"]["features"][0]["properties"]["name"] == "测试点"
    with pytest.raises(MediaError):
        run_gis_worker({"mode": "import", "files": files[:3]})
