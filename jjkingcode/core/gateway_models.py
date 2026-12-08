"""Explicit, bounded catalogue refresh for the two fixed HTTPS gateways."""
from __future__ import annotations

import hashlib
import http.client
import json
import ssl
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from jjkingcode.common.media import MediaError

GATEWAYS = frozenset({'requesty', 'runcrate'})
_MAX_BYTES = 2 * 1024 * 1024
_lock = threading.Lock()
_slots = threading.BoundedSemaphore(4)
_cache = OrderedDict()
_inflight = set()
_revisions = {}


def _pick_gateway_limit(item: dict, limits: dict, *names: str) -> int | None:
    for name in names:
        value = item.get(name, limits.get(name))
        if type(value) is int and 1 <= value <= 10**7:
            return value
    return None


def invalidate_owner(owner):
    with _lock:
        _revisions[owner] = _revisions.get(owner, 0) + 1
        for key in list(_cache):
            if key[0] == owner:
                del _cache[key]
        if len(_revisions) > 1024:
            # Nonces only reject stale cache writes; dropped owners have no cached data.
            for key in list(_revisions)[:512]:
                if not any(k[0] == key for k in _inflight):
                    _revisions.pop(key, None)


def _key(owner, provider, api_key):
    from jjkingcode.core.providers import PROVIDERS
    return owner, provider, PROVIDERS[provider]['base_url'], hashlib.sha256(api_key.encode()).digest()


def cached_limits(owner, provider, api_key, model):
    if provider not in GATEWAYS:
        return {}
    key = _key(owner, provider, api_key)
    with _lock:
        record = _cache.get(key)
        if not record or record[0] <= time.monotonic() or record[1] is None:
            return {}
        for entry in record[1]['models']:
            if entry['id'] == model:
                return {k: entry[k] for k in ('context_window', 'max_output_tokens') if entry[k] is not None}
    return {}


def cached_image_capability(owner, provider, api_key, model) -> tuple[bool | None, bool | None] | None:
    """Pure in-memory cache lookup for gateway model vision/tool capabilities."""
    if provider not in GATEWAYS or owner is None or not api_key:
        return None
    key = _key(owner, provider, api_key)
    with _lock:
        record = _cache.get(key)
        if not record or record[0] <= time.monotonic() or record[1] is None:
            return None
        for entry in record[1]['models']:
            if entry['id'] == model:
                return entry.get('image_input'), entry.get('with_tools')
    return None


def cached_thinking_capability(owner, provider, api_key, model) -> tuple[bool | None, list[str] | None] | None:
    """Pure in-memory cache lookup for gateway model reasoning capabilities."""
    if provider not in GATEWAYS or owner is None or not api_key:
        return None
    key = _key(owner, provider, api_key)
    with _lock:
        record = _cache.get(key)
        if not record or record[0] <= time.monotonic() or record[1] is None:
            return None
        for entry in record[1]['models']:
            if entry['id'] == model:
                sr = entry.get('supports_reasoning')
                efforts = entry.get('supported_efforts')
                if sr is None and not efforts:
                    return None
                return sr, list(efforts) if isinstance(efforts, list) else None
    return None


def _parse_gateway_reasoning(provider: str, item: dict) -> tuple[bool | None, list[str] | None]:
    supports_reasoning: bool | None = None
    supported_efforts: list[str] | None = None
    if provider == 'requesty':
        sr = item.get('supports_reasoning')
        if isinstance(sr, bool):
            supports_reasoning = sr
        reasoning = item.get('reasoning')
        if isinstance(reasoning, dict):
            raw_efforts = reasoning.get('supported_efforts')
            if isinstance(raw_efforts, list):
                cleaned = [e.strip().lower() for e in raw_efforts if isinstance(e, str) and e.strip()]
                if cleaned:
                    supported_efforts = cleaned
                    if supports_reasoning is None:
                        supports_reasoning = True
    return supports_reasoning, supported_efforts


def _parse_gateway_capabilities(provider: str, item: dict) -> tuple[bool | None, bool | None]:
    image_input: bool | None = None
    tools: bool | None = None
    if provider == 'requesty':
        v = item.get('supports_vision')
        if not isinstance(v, bool):
            v = item.get('supports_vision_inline')
        if isinstance(v, bool):
            image_input = v
        t = item.get('supports_tool_calling')
        if isinstance(t, bool):
            tools = t
    elif provider == 'runcrate':
        mods = item.get('input_modalities')
        if isinstance(mods, list):
            image_input = 'image' in mods
        feats = item.get('supported_features')
        if isinstance(feats, list):
            tools = 'tools' in feats
    if image_input is False or tools is False:
        with_tools: bool | None = False
    elif image_input is True and tools is True:
        with_tools = True
    else:
        with_tools = None
    return image_input, with_tools


def _fetch(provider, api_key):
    from jjkingcode.core.providers import PROVIDERS
    target = urlsplit(PROVIDERS[provider]['base_url'])
    connection = http.client.HTTPSConnection(target.hostname, timeout=8, context=ssl.create_default_context())
    try:
        # HTTPSConnection neither inherits HTTP_PROXY nor follows redirects.
        connection.request('GET', target.path.rstrip('/') + '/models', headers={
            'Authorization': 'Bearer ' + api_key, 'Accept': 'application/json',
            'Accept-Encoding': 'identity', 'User-Agent': 'JjKingCode/1.0',
        })
        response = connection.getresponse()
        if response.status != 200:
            status = response.status if response.status in (401, 402, 403, 429) else 502
            raise MediaError(f'网关模型目录返回 HTTP {response.status}；未跟随跳转或自动重试。',
                             code='gateway_catalogue_rejected', status=status)
        if response.getheader('Content-Encoding', 'identity').lower() not in ('identity', ''):
            raise MediaError('网关目录使用了不支持的压缩编码', code='gateway_catalogue_invalid', status=502)
        declared = response.getheader('Content-Length')
        if declared and (not declared.isdigit() or int(declared) > _MAX_BYTES):
            raise MediaError('网关目录超过 2MiB 限额', code='gateway_catalogue_too_large', status=502)
        deadline = time.monotonic() + 15
        parts, received = [], 0
        while received <= _MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('catalogue read deadline')
            if connection.sock is not None:
                connection.sock.settimeout(min(8, remaining))
            part = response.read1(min(65536, _MAX_BYTES + 1 - received))
            if not part:
                break
            parts.append(part)
            received += len(part)
        raw = b''.join(parts)
        if len(raw) > _MAX_BYTES:
            raise MediaError('网关目录超过 2MiB 限额', code='gateway_catalogue_too_large', status=502)
        data = json.loads(raw)
        items = data.get('data') if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) > 5000:
            raise MediaError('网关目录格式无效或超过5000模型限额', code='gateway_catalogue_invalid', status=502)
        models, seen = [], set()
        for item in items:
            if not isinstance(item, dict):
                continue
            ident = item.get('id')
            if not isinstance(ident, str) or not ident or len(ident) > 256 or any(ord(c) < 32 for c in ident) or api_key in ident:
                continue
            if ident in seen:
                continue
            seen.add(ident)
            limits = item.get('limits') if isinstance(item.get('limits'), dict) else {}
            image_input, with_tools = _parse_gateway_capabilities(provider, item)
            supports_reasoning, supported_efforts = _parse_gateway_reasoning(provider, item)
            models.append({'id': ident,
                           'context_window': _pick_gateway_limit(item, limits, 'context_window', 'context_length'),
                           'max_output_tokens': _pick_gateway_limit(item, limits, 'max_output_tokens', 'max_completion_tokens'),
                           'image_input': image_input, 'with_tools': with_tools,
                           'supports_reasoning': supports_reasoning,
                           'supported_efforts': supported_efforts,
                           'source': 'gateway'})
        return {'provider': provider, 'models': models, 'source': 'gateway',
                'fetched_at': time.time(), 'inference_verified': False}
    except MediaError:
        raise
    except Exception:
        # Never include response bodies, Authorization or raw SDK/URL exceptions.
        raise MediaError('网关模型目录连接或解析失败；未自动重试。', code='gateway_catalogue_failed', status=502) from None
    finally:
        connection.close()


def refresh(owner, provider, config):
    from jjkingcode.core.providers import get_api_key
    if provider not in GATEWAYS:
        raise MediaError('只支持刷新 Requesty / Runcrate', code='gateway_provider_invalid', status=400)
    api_key = get_api_key(provider, config)
    if not api_key:
        raise MediaError('请先保存此网关的 API Key', code='gateway_key_missing', status=400)
    if len(api_key) > 8192 or any(c in api_key for c in ('\n', '\r', '\x00')):
        raise MediaError('网关凭据格式无效', code='gateway_key_invalid', status=400)
    key = _key(owner, provider, api_key)
    with _lock:
        now = time.monotonic()
        record = _cache.get(key)
        if record and record[0] > now:
            if record[1] is None:
                raise MediaError('目录刷新失败冷却中，请稍后手动重试。', code='gateway_cooldown', status=429)
            _cache.move_to_end(key)
            return {**record[1], 'cached': True}
        if key in _inflight:
            raise MediaError('此网关目录正在刷新', code='gateway_busy', status=409)
        if not _slots.acquire(blocking=False):
            raise MediaError('目录刷新繁忙，请稍后重试', code='gateway_busy', status=429)
        revision = _revisions.get(owner, 0)
        _inflight.add(key)
    result = None
    try:
        result = _fetch(provider, api_key)
        return {**result, 'cached': False}
    finally:
        with _lock:
            _inflight.discard(key)
            if revision == _revisions.get(owner, 0):
                _cache[key] = (time.monotonic() + (300 if result is not None else 15), result)
                _cache.move_to_end(key)
                while len(_cache) > 128:
                    _cache.popitem(last=False)
        _slots.release()
