"""Single-process, application-wide geocoder budget and private bounded memory cache."""
import hashlib
import os
import threading
import time
import uuid

from jjkingcode.common.media import MediaError
from .gis_cache import cache_lifetime
from .gis_http import fetch_search
from .search_protocol import MapSearchInfo, MapSearchRequest, MapSearchResult
from .search_provider import DEFAULT_SEARCH_HOST, search_host, search_target, validate_search


class MapSearchService:
    def __init__(self, *, transport=None, host=None, clock=time.time, monotonic=time.monotonic):
        # Administrator-only Nominatim-compatible host; no URL/port/path from HTTP callers.
        value = os.environ.get("JJKINGCODE_GEOCODER_HOST", DEFAULT_SEARCH_HOST) if host is None else host
        self.host = "" if value == "off" else search_host(value)
        self.transport = transport or fetch_search
        self.clock, self.monotonic = clock, monotonic
        self.lock = threading.RLock()
        self.cache, self.active = {}, {}
        self.busy = False
        self.next_request = 0

    def info(self, sid):
        return MapSearchInfo(session_id=sid, service_host=self.host, enabled=bool(self.host))

    def reap(self):
        with self.lock:
            now = self.clock()
            self.cache = {key: entry for key, entry in self.cache.items() if entry[0] > now}

    def clear(self, uid=None, sid=None):
        def matches(key):
            return (uid is None or key[0] == uid) and (sid is None or key[1] == sid)
        with self.lock:
            self.cache = {key: entry for key, entry in self.cache.items() if not matches(key)}
            self.active = {key: token for key, token in self.active.items() if not matches(key)}

    def search(self, uid, sid, command: MapSearchRequest):
        if not self.host:
            raise MediaError("管理员已关闭地名服务，仍可使用本地坐标定位", code="gis_search_disabled", status=503)
        if command.service_host != self.host:
            raise MediaError("地名服务配置已变化，请刷新并重新确认联网对象", code="gis_search_changed", status=409)
        job = {"kind": "search", "host": self.host, "query": command.query, "contact": command.contact}
        search_target(job)
        fingerprint = hashlib.sha256((command.query + "\0" + command.contact).encode()).hexdigest()
        key, owner = (uid, sid, fingerprint), (uid, sid)
        self.reap()
        with self.lock:
            entry = self.cache.get(key)
            if entry:
                return MapSearchResult(**self.info(sid).model_dump(), results=entry[1], cached=True)
            now = self.monotonic()
            if self.busy or now < self.next_request:
                raise MediaError("地名搜索全应用最多1请求/秒，当前繁忙或冷却中；不会自动重试", code="gis_search_rate", status=429)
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
            raise MediaError("地名搜索未完成；未自动重试或更换来源", code="gis_search_error", status=502) from exc
        finally:
            with self.lock:
                if self.active.get(owner) == token:
                    self.active.pop(owner)
                self.busy = False
                # Never overlap requests; wait at least a second after completion as well.
                self.next_request = max(self.next_request, self.monotonic() + 1)
