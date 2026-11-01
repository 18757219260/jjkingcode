"""Read build-time library metadata without importing Node or executing bundles."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

WEB_DIR = Path(__file__).resolve().parent
EXPECTED = {"echarts": "5.6.0", "leaflet": "1.9.4"}


def viewer_libraries(web_dir: Path | None = None) -> dict:
    root = Path(web_dir) if web_dir is not None else WEB_DIR
    dist = root / "dist"
    metadata = dist / "build-info.json"
    value = None
    if metadata.is_file():
        try:
            raw = metadata.read_bytes()
            value = json.loads(raw) if len(raw) <= 64 * 1024 else None
        except (OSError, ValueError):
            value = None
    result = {}
    for name, expected in EXPECTED.items():
        if metadata.is_file():
            libraries = value.get("libraries") if isinstance(value, dict) else None
            library = libraries.get(name) if isinstance(libraries, dict) else None
            files = library.get("files") if isinstance(library, dict) else None
            ready = bool(isinstance(library, dict) and value.get("schema_version") == 1
                         and value.get("frontend") == "react" and library.get("version") == expected and isinstance(files, list)
                         and files and len(files) <= 128 and any(str(path).endswith(".js") for path in files))
            if ready:
                for filename in files:
                    if not isinstance(filename, str):
                        ready = False
                        break
                    path = PurePosixPath(filename)
                    target = dist / path
                    if path.is_absolute() or any(part in {".", ".."} for part in path.parts) \
                            or not target.is_file() or not target.resolve().is_relative_to(dist.resolve()):
                        ready = False
                        break
        else:
            ready = False
        result[name] = {"version": expected, "local_assets": bool(ready)}
    return result
