"""Map-only HTTPS transport: registered templates, pinned public IPs, bounded worker."""
from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading

from jjkingcode.common.media import MediaError
from .gis_providers import TILE_MAX_BYTES, tile_target
from .search_provider import SEARCH_MAX_BYTES, search_target, validate_search
from .amap_proxy import AMAP_MAX_BYTES, amap_target, validate_amap

_slots = threading.BoundedSemaphore(32)


def validate_tile(data, content_type):
    mime = content_type.split(";", 1)[0].strip().lower()
    if not isinstance(data, bytes) or not 0 < len(data) <= TILE_MAX_BYTES:
        raise MediaError("底图响应为空或超过512KiB", code="gis_tile_response", status=502)
    if mime in ("image/png", "image/x-png") and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 33 and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        if 1 <= width <= 512 and 1 <= height <= 512:
            return "image/png"
    if mime in ("image/jpeg", "image/jpg", "image/pjpeg") and data.startswith(b"\xff\xd8"):
        offset = 2
        while offset + 4 <= len(data):
            if data[offset] != 255:
                break
            while offset < len(data) and data[offset] == 255:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in {0xD9, 0xDA}:
                break
            if marker == 1 or 0xD0 <= marker <= 0xD7:
                continue
            length = int.from_bytes(data[offset:offset + 2], "big")
            if length < 2 or offset + length > len(data):
                break
            if marker in {0xC0, 0xC1, 0xC2} and length >= 8:
                height, width = struct.unpack(">HH", data[offset + 3:offset + 7])
                if 1 <= width <= 512 and 1 <= height <= 512:
                    return "image/jpeg"
                break
            offset += length
    raise MediaError("底图只接受有界PNG/JPEG，不接受HTML/SVG或异常尺寸", code="gis_tile_response", status=502)


_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def public_addresses(host):
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not records or len(records) > 32:
        raise MediaError("地图服务DNS响应无效", code="gis_dns_rejected", status=502)
    for family, _, _, _, address in records:
        ip = ipaddress.ip_address(address[0])
        checked = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if checked in _FAKE_IP_NET:
            continue
        if family not in {socket.AF_INET, socket.AF_INET6} or not checked.is_global or checked.is_multicast or checked.is_reserved:
            raise MediaError("地图服务DNS指向非公共地址，已拒绝连接", code="gis_dns_rejected", status=502)
    return records


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        records = public_addresses(self.host)
        family, socktype, protocol, _, address = records[0]
        raw = socket.socket(family, socktype, protocol)
        raw.settimeout(self.timeout)
        try:
            # The validated sockaddr is reused directly; no second hostname lookup.
            raw.connect(address)
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def fetch_pinned_tile(job):
    return _fetch_pinned(job, tile_target, TILE_MAX_BYTES, "image/png,image/jpeg", validate_tile)


def fetch_pinned_search(job):
    def validate(data, mime):
        validate_search(data, mime)
        return "application/json"
    return _fetch_pinned(job, search_target, SEARCH_MAX_BYTES, "application/json", validate)


def fetch_pinned_amap(job):
    def validate(data, mime):
        validate_amap(data, mime, job["security_key"])
        return "application/json"
    return _fetch_pinned(job, amap_target, AMAP_MAX_BYTES, "application/json,application/octet-stream,*/*", validate)


def _fetch_pinned(job, target, max_bytes, accept, validate):
    host, path = target(job)
    # Enforce public-address SSRF guard even when routing through an upstream HTTP proxy.
    public_addresses(host)
    proxy = (
        os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY")
        or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    )
    if proxy:
        from urllib.parse import urlparse
        parsed = urlparse(proxy)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise MediaError("代理地址协议无效，仅支持 http/https 代理", code="gis_connection_error", status=502)
        p_host = parsed.hostname
        p_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        connection = http.client.HTTPSConnection(p_host, port=p_port, timeout=8, context=ssl.create_default_context())
        connection.set_tunnel(host, 443)
    else:
        connection = _PinnedHTTPSConnection(host, port=443, timeout=4, context=ssl.create_default_context())
    contact = job.get("contact", "")
    headers = {"User-Agent": "JjKingCode-GIS/1.0" + (f" (contact: {contact})" if contact else ""),
               "Accept": accept, "Accept-Encoding": "identity"}
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status == 429:
            retry = response.getheader("Retry-After", "30")
            seconds = min(300, max(15, int(retry))) if retry.isdigit() else 30
            raise MediaError("地图上游限流，暂停请求后请手动重试", code="gis_upstream_rate", status=429, details={"retry_after": seconds})
        if response.status != 200:
            # Redirects are never followed; upstream URL/body/credentials never enter errors.
            raise MediaError("地图上游拒绝响应或要求跳转，未跟随重定向", code="gis_upstream_error", status=502)
        if response.getheader("Content-Encoding", "identity").lower() not in {"identity", ""}:
            raise MediaError("地图响应压缩编码不受支持", code="gis_tile_response", status=502)
        declared = response.getheader("Content-Length")
        if declared and (not declared.isdigit() or int(declared) > max_bytes):
            raise MediaError("地图响应超过字节限额或长度无效", code="gis_tile_response", status=502)
        data = response.read(max_bytes + 1)
        mime = validate(data, response.getheader("Content-Type", ""))
        return {"data": base64.b64encode(data).decode("ascii"), "content_type": mime,
                "headers": {name.lower(): response.getheader(name, "") for name in ("Cache-Control", "Date", "Expires", "Age", "Vary")}}
    except MediaError:
        raise
    except Exception as exc:
        raise MediaError("地图服务连接失败，请检查网络或代理配置后重试", code="gis_connection_error", status=502) from exc
    finally:
        connection.close()


def fetch_tile(job):
    tile_target(job)
    data, mime, headers = _fetch_worker(job, TILE_MAX_BYTES)
    return data, validate_tile(data, mime), headers


def fetch_search(job):
    search_target(job)
    data, mime, headers = _fetch_worker(job, SEARCH_MAX_BYTES)
    validate_search(data, mime)
    return data, mime, headers


def fetch_amap(job):
    amap_target(job)
    data, mime, headers = _fetch_worker(job, AMAP_MAX_BYTES)
    validate_amap(data, mime, job["security_key"])
    return data, mime, headers


def _fetch_worker(job, max_bytes):
    if not _slots.acquire(blocking=False):
        raise MediaError("地图出站并发已满，请稍后手动重试", code="gis_busy", status=503)
    try:
        with tempfile.TemporaryDirectory(prefix="jjkingcode-map-http-") as directory:
            environment = {"PATH": os.environ.get("PATH", ""), "HOME": directory, "USERPROFILE": directory,
                "LANG": "C.UTF-8", "JJKINGCODE_DISABLE_PLUGINS": "1", "PYTHON_DOTENV_DISABLED": "1"}
            for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy", "NO_PROXY"):
                if k in os.environ:
                    environment[k] = os.environ[k]
            try:
                process = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("gis_http_worker.py"))],
                    input=json.dumps(job, allow_nan=False).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=12, cwd=directory, env=environment)
            except subprocess.TimeoutExpired as exc:
                raise MediaError("地图请求超时（含DNS/TLS），已终止本次出站", code="gis_timeout", status=504) from exc
        if process.returncode or len(process.stdout) > max_bytes * 2:
            raise MediaError("地图出站进程未完成或响应超限", code="gis_connection_error", status=502)
        try:
            result = json.loads(process.stdout)
            if "error" in result:
                raise MediaError(result["error"], code=result["code"], status=result["status"], details=result.get("details"))
            data = base64.b64decode(result["data"], validate=True)
            return data, result["content_type"], result["headers"]
        except (ValueError, KeyError, TypeError) as exc:
            raise MediaError("地图出站响应无效", code="gis_tile_response", status=502) from exc
    finally:
        _slots.release()
