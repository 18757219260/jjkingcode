"""Session-only GIS grants, credentials and policy; never part of Agent config/history."""
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import json
import re
import threading
import time
import uuid

from jjkingcode.common.media import MediaError
from .gis_cache import CACHE_MAX_BYTES, GisCache, cache_lifetime
from .gis_http import fetch_amap, fetch_tile, validate_tile
from .amap_protocol import AmapLaunch
from .amap_proxy import amap_parameters, amap_response, amap_target, validate_amap
from .gis_protocol import GisProviderConfig, GisProviderInfo, GisProviderList
from .gis_providers import PROVIDERS, TILE_MAX_BYTES, provider_spec, tile_target, validate_contact
from .map_search import MapSearchService

GRANT_SECONDS = 86400


def _stored_map_key(provider_key: str) -> str:
    try:
        from . import db
        if db._engine is None:
            return ""
        val = db.repo.get_credentials(1).get(provider_key, "")
        return val.strip() if isinstance(val, str) else ""
    except Exception:
        return ""


def _stored_map_credentials(provider: str) -> tuple[str, str]:
    """Retrieve web-configured map credentials from local DB."""
    if provider.startswith("tianditu"):
        return _stored_map_key("tianditu"), ""
    if provider.startswith("amap"):
        return _stored_map_key("amap"), _stored_map_key("amap_security")
    return "", ""


def _missing_key_message(provider: str, spec, *, has_key: bool, has_security_key: bool) -> str:
    """Return a concise, user-facing prompt when required map credentials are missing."""
    if spec.renderer == "amap":
        if not has_key and not has_security_key:
            return "请先在系统设置中配置高德地图 Key 和安全密钥"
        if not has_key:
            return "请先在系统设置中配置高德地图 Key"
        return "请先在系统设置中配置高德安全密钥"
    if provider.startswith("tianditu"):
        return "请先在系统设置中配置天地图 Key"
    return f"请先在系统设置中配置 {spec.title} Key"


@dataclass(frozen=True)
class _Grant:
    revision: str
    expires_at: float
    key: str = field(default="", repr=False)
    security_key: str = field(default="", repr=False)
    enabled: bool = False
    network_consent: bool = False
    license_confirmed: bool = False
    public_web_key_allowed: bool = False
    contact: str = ""
    error: str = ""
    rate_limited: bool = False


class GisService:
    def __init__(self, *, transport=None, cache=None, clock=time.time, monotonic=time.monotonic, sleeper=time.sleep, rate_interval=0.01, max_concurrency=32, search=None, amap_transport=None):
        self.amap_transport = amap_transport or fetch_amap
        self.search = search if search is not None else MapSearchService(clock=clock, monotonic=monotonic)
        self.transport = transport or fetch_tile
        self.cache = cache or GisCache(clock=clock)
        self.clock, self.monotonic, self.sleep = clock, monotonic, sleeper
        self.rate_interval = rate_interval
        self.lock = threading.RLock()
        self.grants = {}
        self._disabled: set[tuple[int, str, str]] = set()
        self.next_request, self.cooldown = {}, {}
        self.slots = threading.BoundedSemaphore(max_concurrency)
        self.key_locks = {}

    def reap(self):
        self.search.reap()
        with self.lock:
            now = self.clock()
            expired = {key for key, value in self.grants.items() if value.expires_at <= now}
            self.grants = {key: value for key, value in self.grants.items() if value.expires_at > now}
            self._disabled.difference_update(expired)

    def _auto_grant(self, uid, sid, provider):
        """Auto-create an active grant for key-free providers or when stored credentials exist."""
        index = (uid, sid, provider)
        if index in self._disabled:
            return None
        grant = self.grants.get(index)
        if grant and grant.expires_at > self.clock():
            return grant
        env_key, env_sec = _stored_map_credentials(provider)
        spec = provider_spec(provider)
        has_needed_credentials = (
            (not spec.requires_key) or
            (spec.renderer == "amap" and bool(env_key and env_sec)) or
            (spec.renderer != "amap" and bool(env_key))
        )
        if has_needed_credentials:
            if spec.renderer == "amap":
                amap_other = "amap-imagery" if provider == "amap-vector" else "amap-vector"
                if (uid, sid, amap_other) not in self._disabled:
                    other_grant = self.grants.get((uid, sid, amap_other))
                    if other_grant and other_grant.expires_at > self.clock():
                        self.grants[index] = other_grant
                        return other_grant
            grant = _Grant(
                revision=uuid.uuid4().hex,
                expires_at=self.clock() + GRANT_SECONDS,
                key=env_key,
                security_key=env_sec,
                enabled=True,
                network_consent=True,
                license_confirmed=True,
                public_web_key_allowed=(spec.renderer == "amap"),
                contact="https://jjkingcode.local",
            )
            self.grants[index] = grant
            if spec.renderer == "amap":
                amap_other = "amap-imagery" if provider == "amap-vector" else "amap-vector"
                if (uid, sid, amap_other) not in self._disabled:
                    self.grants[(uid, sid, amap_other)] = grant
            return grant
        return None

    def clear(self, uid=None, sid=None):
        self.search.clear(uid=uid, sid=sid)
        with self.lock:
            self.grants = {key: value for key, value in self.grants.items()
                           if not ((uid is None or key[0] == uid) and (sid is None or key[1] == sid))}
            self._disabled = {key for key in self._disabled
                              if not ((uid is None or key[0] == uid) and (sid is None or key[1] == sid))}

    def configure(self, uid, sid, provider, command: GisProviderConfig):
        spec = provider_spec(provider)
        contact = validate_contact(command.contact)
        self.reap()
        index = (uid, sid, provider)
        with self.lock:
            previous = self.grants.get(index)
            key = previous.key if previous else ""
            security_key = previous.security_key if previous else ""
            if command.clear_credentials:
                key = security_key = ""
            for name, secret in (("key", command.key), ("security_key", command.security_key)):
                if secret is not None:
                    value = secret.get_secret_value()
                    if not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", value):
                        raise MediaError("地图专用凭据格式无效，未保存", code="gis_key_invalid", status=400)
                    if name == "key":
                        key = value
                    else:
                        security_key = value
            # Fallback to stored DB credentials if not explicitly supplied
            env_key, env_sec = _stored_map_credentials(provider)
            if not key and env_key and not command.clear_credentials:
                key = env_key
            if not security_key and env_sec and not command.clear_credentials:
                security_key = env_sec

            if spec.renderer == "leaflet" and (command.security_key is not None or command.public_web_key_allowed):
                raise MediaError("安全密钥和公开Web Key例外仅用于高德官方SDK", code="gis_key_invalid", status=400)
            if not spec.requires_key and key:
                raise MediaError("此来源不使用地图Key，不会向其他来源转发凭据", code="gis_key_invalid", status=400)
            if command.enabled:
                self._disabled.discard(index)
                if provider == "osm" and not contact:
                    contact = "https://jjkingcode.local"
                if spec.renderer == "amap" and not key and not security_key:
                    raise MediaError(
                        _missing_key_message(provider, spec, has_key=False, has_security_key=False),
                        code="gis_key_required",
                        status=400,
                    )
                if spec.renderer == "amap" and not security_key:
                    raise MediaError(
                        _missing_key_message(provider, spec, has_key=bool(key), has_security_key=False),
                        code="gis_amap_consent",
                        status=400,
                    )
                if spec.requires_key and not key:
                    raise MediaError(
                        _missing_key_message(provider, spec, has_key=False, has_security_key=bool(security_key)),
                        code="gis_key_required",
                        status=400,
                    )
                if provider == "osm" and not contact:
                    raise MediaError("OSM须填写会发给上游的服务联系信息", code="gis_contact_required", status=400)
            else:
                self._disabled.add(index)
            if index not in self.grants and len(self.grants) >= 512:
                raise MediaError("地图会话配置数量已达上限，请先明确关闭其他配置", code="gis_config_full", status=429)
            net_consent = command.network_consent or command.enabled
            lic_confirmed = command.license_confirmed or command.enabled
            pub_key = command.public_web_key_allowed or (spec.renderer == "amap" and command.enabled)
            grant = _Grant(revision=uuid.uuid4().hex, expires_at=self.clock() + GRANT_SECONDS,
                key=key, security_key=security_key, enabled=command.enabled, network_consent=net_consent,
                license_confirmed=lic_confirmed, public_web_key_allowed=pub_key, contact=contact)
            self.grants[index] = grant
            if spec.renderer == "amap" and command.enabled:
                amap_other = "amap-imagery" if provider == "amap-vector" else "amap-vector"
                self._disabled.discard((uid, sid, amap_other))
                self.grants[(uid, sid, amap_other)] = grant
        return self.list(uid, sid)

    def list(self, uid, sid):
        self.reap()
        result = []
        with self.lock:
            for provider, spec in PROVIDERS.items():
                self._auto_grant(uid, sid, provider)
                grant = self.grants.get((uid, sid, provider))
                env_key, env_sec = _stored_map_credentials(provider)
                has_key = bool(grant and grant.key) or bool(env_key)
                has_sec = bool(grant and grant.security_key) or bool(env_sec)
                enabled = bool(grant and grant.enabled)
                if (spec.requires_key and not has_key) or (spec.renderer == "amap" and not has_sec):
                    status = "missing_key"
                    message = _missing_key_message(provider, spec, has_key=has_key, has_security_key=has_sec)
                elif grant and grant.rate_limited:
                    status, message = "rate_limited", grant.error
                elif grant and grant.error:
                    status, message = "error", grant.error
                elif enabled:
                    status, message = "ready_unverified", "已就绪"
                elif grant and not grant.license_confirmed:
                    status, message = "license_required", "请自行核实当前使用资格、额度和有效期；公开URL不代表无条件免费"
                else:
                    status, message = "disabled", "未启用；配置/查看状态不发起上游请求"
                result.append(GisProviderInfo(provider=provider, title=spec.title, renderer=spec.renderer,
                    implemented=True, attribution=spec.attribution, terms_url=spec.terms_url,
                    max_zoom=spec.max_zoom, layers=list(spec.layers), requires_key=spec.requires_key,
                    key_configured=has_key, security_key_configured=has_sec,
                    enabled=enabled, status=status, message=message, revision=grant.revision if enabled else None,
                    expires_at=grant.expires_at if grant else None, contact=grant.contact if grant else "",
                    network_consent=bool(grant and grant.network_consent), license_confirmed=bool(grant and grant.license_confirmed),
                    public_web_key_allowed=bool(grant and grant.public_web_key_allowed)))
        return GisProviderList(session_id=sid, providers=result, cache_max_bytes=self.cache.max_bytes, tile_max_bytes=TILE_MAX_BYTES)

    def _lease(self, uid, sid, provider, revision):
        provider_spec(provider)
        with self.lock:
            grant = self.grants.get((uid, sid, provider))
            if not grant or not grant.enabled or not grant.network_consent or not grant.license_confirmed or grant.expires_at <= self.clock():
                raise MediaError("当前会话尚未授权此地图来源或授权已过期", code="gis_not_enabled", status=403)
            if grant.revision != revision:
                raise MediaError("地图配置已变化，旧请求已失效", code="gis_revision_changed", status=409)
            if grant.error:
                raise MediaError(grant.error, code="gis_paused", status=429 if grant.rate_limited else 503)
            return grant

    @contextmanager
    def _tile_lock(self, key):
        with self.lock:
            lock, users = self.key_locks.get(key, (threading.Lock(), 0))
            self.key_locks[key] = (lock, users + 1)
        acquired = lock.acquire(timeout=13)
        try:
            if not acquired:
                raise MediaError("相同地图瓦片仍在处理，请稍后手动重试", code="gis_busy", status=503)
            yield
        finally:
            if acquired:
                lock.release()
            with self.lock:
                _, users = self.key_locks[key]
                if users == 1:
                    del self.key_locks[key]
                else:
                    self.key_locks[key] = (lock, users - 1)

    def _rate(self, provider):
        with self.lock:
            now = self.monotonic()
            if self.cooldown.get(provider, 0) > now:
                raise MediaError("此地图上游处于限流冷却中，请稍后手动重试", code="gis_upstream_rate", status=429)
            wanted = max(now, self.next_request.get(provider, now))
            if wanted - now > 1:
                raise MediaError("地图全应用请求速率已满，请稍后手动重试", code="gis_rate_limit", status=429)
            self.next_request[provider] = wanted + self.rate_interval
        if wanted > now:
            self.sleep(wanted - now)

    def amap_launch(self, uid, sid, provider, revision):
        grant = self._lease(uid, sid, provider, revision)
        if provider_spec(provider).renderer != "amap" or not grant.public_web_key_allowed or not grant.security_key:
            raise MediaError("此授权不支持高德官方SDK公开Key入口", code="gis_amap_consent", status=403)
        return AmapLaunch(session_id=sid, provider=provider, revision=revision, public_key=grant.key,
            service_host=f"/api/map-amap/{sid}/{provider}/{revision}/_AMapService", expires_at=grant.expires_at)

    def amap_proxy(self, uid, sid, provider, revision, path, pairs):
        self.amap_launch(uid, sid, provider, revision)
        grant = self._lease(uid, sid, provider, revision)
        job = {"kind": "amap", "path": path, "parameters": pairs, "key": grant.key, "security_key": grant.security_key}
        acquired = False
        try:
            amap_target(job)
            parameters = amap_parameters(pairs)
            acquired = self.slots.acquire(blocking=False)
            if not acquired:
                raise MediaError("高德SDK代理并发已满，请稍后手动重试", code="gis_busy", status=503)
            self._rate("amap")
            self._lease(uid, sid, provider, revision)
            data, mime, _ = self.amap_transport(job)
            value = validate_amap(data, mime, grant.security_key)
            self._lease(uid, sid, provider, revision)
            return amap_response(value, parameters.get("callback", ""))
        except MediaError as exc:
            with self.lock:
                if exc.code == "gis_upstream_rate":
                    self.cooldown["amap"] = self.monotonic() + min(300, max(15, exc.details.get("retry_after", 30)))
                current = self.grants.get((uid, sid, provider))
                if current and current.revision == revision and exc.code in {"gis_upstream_rate", "gis_amap_auth", "gis_amap_response"}:
                    self.grants[(uid, sid, provider)] = replace(current, error=exc.message, rate_limited=exc.status == 429)
            raise
        except Exception as exc:
            raise MediaError("高德SDK代理未完成；未自动重试或换源", code="gis_amap_error", status=502) from exc
        finally:
            if acquired:
                self.slots.release()

    def tile(self, uid, sid, provider, revision, layer, z, x, y):
        grant = self._lease(uid, sid, provider, revision)
        job = {"provider": provider, "layer": layer, "z": z, "x": x, "y": y, "key": grant.key, "contact": grant.contact}
        tile_target(job)
        # OSM is credential-free and can reuse this owner's cache across explicit re-enables.
        identity = [uid, provider, layer, z, x, y, grant.contact] if provider == "osm" else [uid, sid, provider, revision, layer, z, x, y]
        cache_key = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
        cached = self.cache.get(cache_key)
        if cached:
            self._lease(uid, sid, provider, revision)
            return cached[0], cached[1]
        if not self.slots.acquire(blocking=False):
            raise MediaError("地图并发请求已满，请稍后手动重试", code="gis_busy", status=503)
        try:
            with self._tile_lock(cache_key):
                cached = self.cache.get(cache_key)
                if cached:
                    self._lease(uid, sid, provider, revision)
                    return cached[0], cached[1]
                with self.cache.reserve():
                    self._rate(provider)
                    self._lease(uid, sid, provider, revision)
                    data, mime, headers = self.transport(job)
                    mime = validate_tile(data, mime)
                    self._lease(uid, sid, provider, revision)
                    now = self.clock()
                    lifetime = cache_lifetime(headers, provider, now)
                    if provider == "osm" and lifetime <= 0:
                        lifetime = 86400
                    self.cache.put(cache_key, data, mime, now + lifetime)
                    return data, mime
        except MediaError as exc:
            with self.lock:
                if exc.code == "gis_upstream_rate":
                    self.cooldown[provider] = self.monotonic() + min(300, max(15, exc.details.get("retry_after", 30)))
                    current = self.grants.get((uid, sid, provider))
                    if current and current.revision == revision:
                        self.grants[(uid, sid, provider)] = replace(current, error=exc.message, rate_limited=True)
            raise
        except Exception as exc:
            raise MediaError("地图读取或缓存失败，未自动换源或重试", code="gis_service_error", status=503) from exc
        finally:
            self.slots.release()
