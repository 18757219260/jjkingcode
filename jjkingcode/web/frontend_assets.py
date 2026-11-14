"""Read build metadata without importing Node or executing bundles."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

WEB_DIR = Path(__file__).resolve().parent
EXPECTED = {'echarts': '5.6.0', 'leaflet': '1.9.4'}


def read_build_metadata(dist: Path, protocol_sha256: str) -> dict | None:
    """Accept only bounded metadata for this runtime's canonical contract."""
    try:
        with (dist / 'build-info.json').open('rb') as handle:
            raw = handle.read(64 * 1024 + 1)
        value = json.loads(raw) if len(raw) <= 64 * 1024 else None
    except (OSError, ValueError):
        return None
    if (not isinstance(value, dict) or value.get('schema_version') != 1
            or value.get('frontend') != 'react' or value.get('protocol_sha256') != protocol_sha256):
        return None
    return value


def viewer_libraries(web_dir: Path | None = None) -> dict:
    from jjkingcode.web.export_protocol import contract_fingerprint
    root = Path(web_dir) if web_dir is not None else WEB_DIR
    dist = root / 'dist'
    value = read_build_metadata(dist, contract_fingerprint())
    result = {}
    for name, expected in EXPECTED.items():
        libraries = value.get('libraries') if value is not None else None
        library = libraries.get(name) if isinstance(libraries, dict) else None
        files = library.get('files') if isinstance(library, dict) else None
        ready = bool(isinstance(library, dict) and library.get('version') == expected
                     and isinstance(files, list) and files and len(files) <= 128
                     and any(str(path).endswith('.js') for path in files))
        if ready:
            for filename in files:
                if not isinstance(filename, str):
                    ready = False
                    break
                path = PurePosixPath(filename)
                target = dist / path
                if path.is_absolute() or any(part in {'.', '..'} for part in path.parts) \
                        or not target.is_file() or not target.resolve().is_relative_to(dist.resolve()):
                    ready = False
                    break
        result[name] = {'version': expected, 'local_assets': bool(ready)}
    return result
