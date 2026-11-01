"""Trusted map HTTP worker; bounded wall time is enforced by the parent."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from jjkingcode.common.media import MediaError
from jjkingcode.web.gis_http import fetch_pinned_amap, fetch_pinned_search, fetch_pinned_tile


def main():
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (192 * 1024 * 1024, 192 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
        request = json.loads(sys.stdin.buffer.read(16385))
        transport = {"search": fetch_pinned_search, "amap": fetch_pinned_amap}.get(request.get("kind"), fetch_pinned_tile)
        result = transport(request)
    except MediaError as exc:
        result = {"error": exc.message, "code": exc.code, "status": exc.status, "details": exc.details}
    except Exception:
        result = {"error": "地图请求未完成", "code": "gis_connection_error", "status": 502}
    sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
