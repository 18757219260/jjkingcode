"""Public ASGI requests for regression tests with explicitly seeded persistence.

The fixtures own database/runtime setup; lifespan is tested separately with the
context-managed TestClient in test_fastapi_web.py. No socket parser is retained.
"""
from http import HTTPStatus

from fastapi.testclient import TestClient

from jjkingcode.web.asgi import create_app


def request(path, *, method="GET", body=b"", headers="", cookie="", csrf="",
            content_type="application/json", extra_headers="", app=None):
    pairs = []
    for line in (headers + extra_headers).splitlines():
        name, separator, value = line.partition(":")
        if separator:
            pairs.append((name.strip(), value.strip()))
    if cookie:
        pairs.append(("Cookie", cookie))
    if csrf:
        pairs.append(("X-CSRF-Token", csrf))
    if body or method in {"POST", "PUT", "PATCH"}:
        if not any(name.lower() == "content-type" for name, _ in pairs):
            pairs.append(("Content-Type", content_type))
    client = TestClient(app if app is not None else create_app(base_config={}))
    try:
        response = client.request(method, path, headers=pairs, content=body, follow_redirects=False)
        phrase = "Payload Too Large" if response.status_code == 413 else HTTPStatus(response.status_code).phrase
        raw = f"HTTP/1.1 {response.status_code} {phrase}\r\n".encode()
        for name, value in response.headers.multi_items():
            raw += f"{name.title()}: {value}\r\n".encode("latin1")
        return raw + b"\r\n" + response.content
    finally:
        client.close()
