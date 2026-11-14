"""Build metadata is evidence of bundled libraries, not of installed npm packages."""
import json

import pytest

from jjkingcode.web.frontend_assets import EXPECTED, viewer_libraries
from jjkingcode.web.export_protocol import contract_fingerprint


def built(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    libraries = {}
    for name, version in EXPECTED.items():
        filename = f"assets/{name}.fixture.js"
        (dist / filename).write_text("// generated test fixture, never executed", encoding="utf-8")
        libraries[name] = {"version": version, "files": [filename]}
    metadata = {"schema_version": 1, "frontend": "react", "protocol_sha256": contract_fingerprint(), "libraries": libraries}
    return dist, metadata


def test_modern_libraries_require_built_assets(tmp_path):
    assert all(not item["local_assets"] for item in viewer_libraries(tmp_path).values())
    dist, metadata = built(tmp_path)
    (dist / "build-info.json").write_text(json.dumps(metadata), encoding="utf-8")
    result = viewer_libraries(tmp_path)
    assert all(item["local_assets"] for item in result.values())
    assert result["echarts"]["version"] == "5.6.0"
    assert result["leaflet"]["version"] == "1.9.4"


@pytest.mark.parametrize("change", ["wrong-version", "missing-file", "outside-root", "bad-libraries", "no-js", "missing-protocol", "stale-protocol"])
def test_invalid_build_metadata_is_not_readiness(tmp_path, change):
    dist, metadata = built(tmp_path)
    if change == "wrong-version":
        metadata["libraries"]["echarts"]["version"] = "99.0.0"
    elif change == "missing-file":
        (dist / "assets/echarts.fixture.js").unlink()
    elif change == "outside-root":
        (tmp_path / "private.js").write_text("private test marker", encoding="utf-8")
        metadata["libraries"]["echarts"]["files"] = ["../private.js"]
    elif change == "bad-libraries":
        metadata["libraries"] = []
    elif change == 'missing-protocol':
        metadata.pop('protocol_sha256')
    elif change == 'stale-protocol':
        metadata['protocol_sha256'] = '0' * 64
    elif change == "no-js":
        (dist / "assets/styles.css").write_text("", encoding="utf-8")
        metadata["libraries"]["echarts"]["files"] = ["assets/styles.css"]
    (dist / "build-info.json").write_text(json.dumps(metadata), encoding="utf-8")
    assert viewer_libraries(tmp_path)["echarts"]["local_assets"] is False


def test_obsolete_vendor_files_never_substitute_for_built_assets(tmp_path):
    obsolete = ("static/vendor/echarts-5.6.0.min.js",
                "static/vendor/leaflet-1.9.4/leaflet.js", "static/vendor/leaflet-1.9.4/leaflet.css")
    for filename in obsolete:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("obsolete fixture, never executed", encoding="utf-8")
    assert all(not item["local_assets"] for item in viewer_libraries(tmp_path).values())
