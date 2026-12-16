"""Single-process, application-wide geocoder budget and private bounded memory cache."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import ssl
import threading
import time
import urllib.parse
import uuid

from jjkingcode.common.media import MediaError
from .gis_cache import cache_lifetime
from .gis_http import fetch_search, public_addresses
from .search_protocol import MapSearchInfo, MapSearchRequest, MapSearchResult
from .search_provider import DEFAULT_SEARCH_HOST, search_host, search_target, validate_search


def _pinned_https_json(host: str, path: str, headers: dict[str, str], max_bytes: int = 256 * 1024):
    """Fetch JSON over HTTPS with SSRF public-address validation and optional HTTP proxy."""
    public_addresses(host)
    proxy = (
        os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
        or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY")
        or os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")
    )
    if proxy:
        parsed = urllib.parse.urlparse(proxy)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise MediaError("代理地址协议无效", code="gis_search_error", status=502)
        p_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        conn = http.client.HTTPSConnection(parsed.hostname, port=p_port, timeout=4, context=ssl.create_default_context())
        conn.set_tunnel(host, 443)
    else:
        from .gis_http import _PinnedHTTPSConnection
        conn = _PinnedHTTPSConnection(host, port=443, timeout=4, context=ssl.create_default_context())
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise MediaError("地名建议请求失败", code="gis_search_error", status=502)
        raw = resp.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise MediaError("地名建议响应过大", code="gis_search_response", status=502)
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


class MapSearchService:
    def __init__(self, *, transport=None, host=None, clock=time.time, monotonic=time.monotonic):
        # Administrator-only Nominatim-compatible host; no URL/port/path from HTTP callers.
        value = os.environ.get("JJKINGCODE_GEOCODER_HOST", DEFAULT_SEARCH_HOST) if host is None else host
        self.host = "" if value == "off" else search_host(value)
        self.transport = transport or fetch_search
        self.clock, self.monotonic = clock, monotonic
        self.lock = threading.RLock()
        self.cache, self.active = {}, {}
        self.suggest_cache: dict[tuple, tuple[float, list[dict]]] = {}
        self.busy = False
        self.next_request = 0
        self._pending_tianditu_key: str | None = None

    @staticmethod
    def _tianditu_key() -> str:
        try:
            from . import db
            if db._engine is not None:
                val = db.repo.get_credentials().get("tianditu", "")
                if isinstance(val, str):
                    return val.strip()
        except Exception:
            pass
        return ""

    def info(self, sid):
        return MapSearchInfo(session_id=sid, service_host=self.host, enabled=bool(self.host))

    def reap(self):
        with self.lock:
            now = self.clock()
            self.cache = {key: entry for key, entry in self.cache.items() if entry[0] > now}
            self.suggest_cache = {key: entry for key, entry in self.suggest_cache.items() if entry[0] > now}

    def clear(self, sid=None):
        def matches(key):
            return sid is None or key[0] == sid
        with self.lock:
            self.cache = {key: entry for key, entry in self.cache.items() if not matches(key)}
            self.active = {key: token for key, token in self.active.items() if not matches(key)}
            self.suggest_cache = {key: entry for key, entry in self.suggest_cache.items() if not matches(key)}

    def search(self, sid, command: MapSearchRequest):
        if not self.host:
            raise MediaError("管理员已关闭地名服务，仍可使用本地坐标定位", code="gis_search_disabled", status=503)
        if command.service_host != self.host:
            raise MediaError("地名服务配置已变化，请刷新并重新确认联网对象", code="gis_search_changed", status=409)
        job = {"kind": "search", "host": self.host, "query": command.query, "contact": command.contact}
        search_target(job)
        fingerprint = hashlib.sha256((command.query + "\0" + command.contact).encode()).hexdigest()
        key, owner = (sid, fingerprint), (sid,)
        self.reap()
        with self.lock:
            entry = self.cache.get(key)
            if entry:
                return MapSearchResult(**self.info(sid).model_dump(), results=entry[1], cached=True)
            now = self.monotonic()
            if self.busy or now < self.next_request:
                raise MediaError("地名搜索请求过于频繁，请稍后重试", code="gis_search_rate", status=429)
            if len(self.cache) >= 256:
                raise MediaError("地名搜索缓存预算已满，请稍后手动重试", code="gis_search_cache_full", status=503)
            token = uuid.uuid4().hex
            self.busy = True
            self.next_request = now + 1
            self.active[owner] = token
        try:
            data, mime, headers = self.transport(job)
            results = validate_search(data, mime)
            lifetime = min(86400, cache_lifetime(headers, "nominatim", self.clock()))
            with self.lock:
                if self.active.get(owner) != token:
                    raise MediaError("所属会话已关闭或授权上下文已清除，已丢弃搜索结果", code="gis_search_revoked", status=403)
                if lifetime > 0:
                    self.cache[key] = (self.clock() + lifetime, results)
                return MapSearchResult(**self.info(sid).model_dump(), results=results, cached=False)
        except MediaError as exc:
            if exc.code == "gis_upstream_rate":
                with self.lock:
                    retry = exc.details.get("retry_after", 30)
                    self.next_request = self.monotonic() + min(300, max(15, retry))
            raise
        except Exception as exc:
            raise MediaError("地名搜索失败，请稍后重试", code="gis_search_error", status=502) from exc
        finally:
            with self.lock:
                if self.active.get(owner) == token:
                    self.active.pop(owner)
                self.busy = False
                # Never overlap requests; wait at least a second after completion as well.
                self.next_request = max(self.next_request, self.monotonic() + 1)


    def suggest(self, query: str, *, sid: str | None = None):
        if not isinstance(query, str):
            return []
        query = query.strip()
        if len(query) < 2 or len(query) > 200 or any(ord(ch) < 32 or 0x202A <= ord(ch) <= 0x202E for ch in query):
            return []
        if not self.host:
            return []
        tianditu_key = self._tianditu_key()
        cred_key = hashlib.sha256(tianditu_key.encode("utf-8")).hexdigest() if tianditu_key else ""
        cache_key = (sid, query, cred_key)
        with self.lock:
            cached = self.suggest_cache.get(cache_key)
            if cached and cached[0] > self.clock():
                return [item.copy() for item in cached[1]]
            now = self.monotonic()
            if self.busy or now < self.next_request:
                return []
            owner = (sid,)
            token = uuid.uuid4().hex
            self.active[owner] = token
            self.busy = True
            self.next_request = now + 1.0
        try:
            self._pending_tianditu_key = tianditu_key
            results = self._fetch_suggestions(query)
            with self.lock:
                if self.active.get(owner) != token:
                    return []
                if results:
                    self.suggest_cache.pop(cache_key, None)
                    self.suggest_cache[cache_key] = (self.clock() + 3600, [item.copy() for item in results])
                    if len(self.suggest_cache) > 256:
                        self.suggest_cache.pop(next(iter(self.suggest_cache)))
                return results
        finally:
            self._pending_tianditu_key = None
            with self.lock:
                self.active.pop(owner, None)
                self.busy = False

    def _fetch_suggestions(self, query: str) -> list[dict]:
        tianditu_key = self._pending_tianditu_key if self._pending_tianditu_key is not None else self._tianditu_key()
        ua = f"JjKingCode-GIS/1.0 (https://{self.host})"

        if tianditu_key:
            try:
                post_str = json.dumps({
                    "keyWord": query,
                    "level": 11,
                    "mapBound": "73,4,135,53",
                    "queryType": 1,
                    "count": 7,
                    "start": 0,
                })
                path = f"/v2/search?postStr={urllib.parse.quote(post_str)}&type=query&tk={urllib.parse.quote(tianditu_key, safe='')}"
                data = _pinned_https_json("api.tianditu.gov.cn", path, {"User-Agent": ua})
                pois = data.get("pois", [])
                results = []
                for item in pois:
                    name = item.get("name", "")
                    address = item.get("address", "")
                    lonlat = str(item.get("lonlat", "")).split(",")
                    if len(lonlat) == 2:
                        try:
                            lon, lat = float(lonlat[0]), float(lonlat[1])
                            results.append({"name": name, "address": address, "longitude": lon, "latitude": lat})
                        except ValueError:
                            pass
                if results:
                    return results
            except Exception:
                pass

        try:
            q = urllib.parse.urlencode({
                "q": query,
                "format": "jsonv2",
                "limit": "5",
                "addressdetails": "0",
                "accept-language": "zh,en",
            })
            data = _pinned_https_json(self.host, f"/search?{q}", {"User-Agent": ua})
            results = []
            for item in data:
                name = item.get("display_name", "")
                parts = name.split(",", 1)
                title = parts[0].strip()
                addr = parts[1].strip() if len(parts) > 1 else ""
                lat = float(item["lat"])
                lon = float(item["lon"])
                results.append({"name": title, "address": addr or name, "longitude": lon, "latitude": lat})
            return results
        except Exception:
            return []
