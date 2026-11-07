"""Synthetic online-map policy tests: real API/cache, no real upstream traffic."""
import base64
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path
import socket
import threading

import pytest
from fastapi.testclient import TestClient

from jjkingcode.common.media import MediaError
from jjkingcode.web import db
from jjkingcode.web.gis_cache import GisCache, cache_lifetime, _RESERVATION
from jjkingcode.web.gis_http import _PinnedHTTPSConnection, fetch_pinned_tile, fetch_tile, public_addresses, validate_tile
from jjkingcode.web.gis_protocol import GisProviderConfig
from jjkingcode.web.gis_providers import tile_target
from jjkingcode.web.gis_service import GisService
from test_fastapi_web import web_app, register, new_session
from test_session_files import file_app

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9xkAAAAASUVORK5CYII=')
CONTACT = 'https://example.invalid/gis-contact'
KEY = 'SYNTHETIC_TDT_KEY_ONLY_12345'


def configure(client, sid, headers, provider='osm', **kwargs):
    body = {"enabled": True, "network_consent": True, "license_confirmed": True, "contact": CONTACT, **kwargs}
    response = client.put(f'/api/map-providers/{sid}/{provider}', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return next(value for value in response.json()['providers'] if value['provider'] == provider)


def tile_url(sid, info, *, x=0, layer=None):
    return f'/api/map-tiles/{sid}/{info["provider"]}/{info["revision"]}/{layer or info["layers"][0]}/1/{x}/0'


def install(fixture, **kwargs):
    _, app, _, _, _, _ = fixture
    calls = []
    def transport(job):
        calls.append(dict(job))
        return PNG, 'image/png', {"cache-control": "max-age=3600"}
    service = GisService(transport=transport, rate_interval=0, **kwargs)
    app.state.gis = service
    return service, calls


def test_registry_configuration_and_consent_do_not_call_upstream(file_app):
    client, _, _, _, sid, headers = file_app
    _, calls = install(file_app)
    listing = client.get(f'/api/map-providers/{sid}').json()
    assert len(listing['providers']) in (6, 8)
    assert all(not item['enabled'] for item in listing['providers'])
    assert calls == []
    for body in ({"enabled": True}, {"enabled": True, "network_consent": True}):
        assert client.put(f'/api/map-providers/{sid}/osm', headers=headers, json=body).status_code == 400
    assert client.put(f'/api/map-providers/{sid}/tianditu-vector', headers=headers, json={"key": KEY}).status_code == 200
    assert KEY not in client.get(f'/api/map-providers/{sid}').text
    assert client.put(f'/api/map-providers/{sid}/osm', json={"enabled": False}).status_code == 403
    amap = client.put(f'/api/map-providers/{sid}/amap-vector', headers=headers,
                     json={"enabled": True, "network_consent": True, "license_confirmed": True, "key": KEY, "public_web_key_allowed": True})
    assert amap.status_code == 400 and amap.json()['code'] == 'gis_amap_consent'
    assert calls == []


def test_tiles_require_owned_session_and_current_explicit_grant(file_app):
    client, app, _, _, sid, headers = file_app
    _, calls = install(file_app)
    info = configure(client, sid, headers)
    assert calls == []
    result = client.get(tile_url(sid, info))
    assert result.status_code == 200 and result.content == PNG
    assert result.headers['cache-control'] == 'private, no-store'
    assert client.get(tile_url(sid, info)).content == PNG and len(calls) == 1
    other = new_session(client, headers)
    assert client.get(tile_url(other, info)).status_code == 403
    assert client.get(tile_url(sid, info, x=2)).status_code == 400
    assert client.get(tile_url(sid, info, layer='unknown')).status_code == 400
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, 'gisvisitor')
        vsid = new_session(visitor, vh)
        assert visitor.get(tile_url(sid, info)).status_code == 404
        assert visitor.get(tile_url(vsid, info)).status_code == 403
    finally:
        visitor.close()
    assert len(calls) == 1
    client.put(f'/api/map-providers/{sid}/osm', headers=headers, json={"enabled": False})
    assert client.get(tile_url(sid, info)).status_code == 403


def test_key_is_backend_only_and_configuration_revision_revokes_old_requests(file_app):
    client, _, _, uid, sid, headers = file_app
    _, calls = install(file_app)
    first = configure(client, sid, headers, 'tianditu-vector', key=KEY)
    assert client.get(tile_url(sid, first)).status_code == 200
    assert calls[0]['key'] == KEY
    host, path = tile_target(calls[0])
    assert host == 't0.tianditu.gov.cn' and f'tk={KEY}' in path
    assert KEY not in client.get(f'/api/map-providers/{sid}').text
    assert KEY not in client.get(f'/api/sessions/{sid}').text
    assert db.repo.list_runs(uid, sid) == []
    second = configure(client, sid, headers, 'tianditu-vector', key=KEY + 'NEW')
    assert first['revision'] != second['revision']
    assert client.get(tile_url(sid, first)).status_code == 409
    assert client.get(tile_url(sid, second)).status_code == 200
    assert len(calls) == 2 and calls[1]['key'] == KEY + 'NEW'


@pytest.mark.parametrize('action', ['logout', 'delete', 'batch'])
def test_logout_and_session_deletion_clear_memory_grants(file_app, action):
    client, _, _, uid, sid, headers = file_app
    service, _ = install(file_app)
    configure(client, sid, headers, 'tianditu-vector', key=KEY)
    assert service.grants[(uid, sid, 'tianditu-vector')].key == KEY
    if action == 'logout':
        response = client.post('/api/auth/logout', headers=headers, json={})
    elif action == 'delete':
        response = client.delete(f'/api/sessions/{sid}', headers=headers)
    else:
        response = client.post('/api/sessions/batch_delete', headers=headers, json={"ids": [sid, sid]})
    assert response.status_code == 200
    assert (uid, sid, 'tianditu-vector') not in service.grants


def test_osm_missing_headers_keep_seven_day_cache_across_explicit_reenables(file_app):
    client, app, _, _, sid, headers = file_app
    now, calls = [1000.0], []
    def transport(job):
        calls.append(job)
        return PNG, 'image/png', {}
    service = GisService(transport=transport, clock=lambda: now[0], rate_interval=0)
    app.state.gis = service
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).status_code == 200
    now[0] += 6 * 86400
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).status_code == 200 and len(calls) == 1
    now[0] += 2 * 86400
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).status_code == 200 and len(calls) == 2


def test_cache_budget_stops_new_upstream_requests_without_evicting_fresh_osm(file_app):
    client, _, _, _, sid, headers = file_app
    cache = GisCache(max_bytes=_RESERVATION)
    service, calls = install(file_app, cache=cache)
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).status_code == 200
    denied = client.get(tile_url(sid, info, x=1))
    assert denied.status_code == 503 and denied.json()['code'] == 'gis_cache_full'
    assert len(calls) == 1
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).content == PNG and len(calls) == 1


def test_revocation_during_fetch_discards_result_and_cache(file_app):
    _, app, _, uid, sid, _ = file_app
    started, finish = threading.Event(), threading.Event()
    def transport(job):
        started.set()
        assert finish.wait(3)
        return PNG, 'image/png', {"cache-control": "max-age=3600"}
    service = GisService(transport=transport, rate_interval=0)
    app.state.gis = service
    info = next(value for value in service.configure(uid, sid, 'osm', GisProviderConfig(enabled=True, network_consent=True, license_confirmed=True, contact=CONTACT)).providers if value.provider == 'osm')
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(service.tile, uid, sid, 'osm', info.revision, 'map', 1, 0, 0)
        assert started.wait(3)
        service.clear(uid=uid, sid=sid)
        finish.set()
        with pytest.raises(MediaError) as caught:
            pending.result(timeout=3)
    assert caught.value.code == 'gis_not_enabled'
    with service.cache.directory() as fd:
        import os
        assert os.listdir(fd) == []


def test_upstream_429_cooldown_is_shared_across_session_grants(file_app):
    client, app, _, _, sid, headers = file_app
    calls = []
    def transport(job):
        calls.append(job)
        raise MediaError('上游限流', code='gis_upstream_rate', status=429, details={"retry_after": 30})
    app.state.gis = GisService(transport=transport, rate_interval=0)
    info = configure(client, sid, headers)
    assert client.get(tile_url(sid, info)).status_code == 429
    other = new_session(client, headers)
    second = configure(client, other, headers)
    assert client.get(tile_url(other, second)).status_code == 429
    assert len(calls) == 1


@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.1', '169.254.169.254', '100.64.0.1', '::1', '::ffff:127.0.0.1'])
def test_dns_rejects_non_public_and_mapped_private_addresses(monkeypatch, address):
    family = socket.AF_INET6 if ':' in address else socket.AF_INET
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [(family, socket.SOCK_STREAM, 6, '', (address, 443))])
    with pytest.raises(MediaError) as caught:
        public_addresses('tile.openstreetmap.org')
    assert caught.value.code == 'gis_dns_rejected'


def test_pinned_socket_uses_validated_address_and_original_tls_hostname(monkeypatch):
    events = []
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: events.append(('dns', args[0])) or [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])
    class Raw:
        def settimeout(self, value): pass
        def connect(self, address): events.append(('connect', address))
        def close(self): pass
    class Context:
        check_hostname = True
        verify_mode = 2
        def wrap_socket(self, raw, *, server_hostname):
            events.append(('tls', server_hostname))
            return raw
    monkeypatch.setattr(socket, 'socket', lambda *args: Raw())
    connection = _PinnedHTTPSConnection('tile.openstreetmap.org', context=Context())
    connection.connect()
    assert events == [('dns', 'tile.openstreetmap.org'), ('connect', ('8.8.8.8', 443)), ('tls', 'tile.openstreetmap.org')]
    connection.close()


def test_redirect_never_followed_and_upstream_body_never_exposed(monkeypatch):
    class Reply:
        status = 302
        def getheader(self, *args): return 'https://127.0.0.1/?secret=PRIVATE_UPSTREAM'
        def read(self, *args): raise AssertionError('redirect body must not be read')
    class Connection:
        def __init__(self, *args, **kwargs): pass
        def request(self, *args, **kwargs): pass
        def getresponse(self): return Reply()
        def close(self): pass
    monkeypatch.setattr('jjkingcode.web.gis_http._PinnedHTTPSConnection', Connection)
    with pytest.raises(MediaError) as caught:
        fetch_pinned_tile({"provider": "osm", "layer": "map", "z": 1, "x": 0, "y": 0, "contact": CONTACT})
    assert caught.value.status == 502 and 'PRIVATE_UPSTREAM' not in caught.value.message


def test_request_templates_and_contact_reject_raw_urls_and_header_injection():
    for change in ({"provider": "https://127.0.0.1"}, {"layer": "http://localhost"}, {"contact": 'https://x.invalid\r\nAuthorization: secret'}, {"z": True}):
        with pytest.raises(MediaError):
            tile_target({"provider": "osm", "layer": "map", "z": 1, "x": 0, "y": 0, "contact": CONTACT, **change})
    with pytest.raises(MediaError):
        tile_target({"provider": "amap-vector", "layer": "map", "z": 1, "x": 0, "y": 0})


def test_response_signatures_and_cache_directives_are_checked():
    assert validate_tile(PNG, 'image/png') == 'image/png'
    for data, mime in ((b'<svg></svg>', 'image/svg+xml'), (b'<html>private</html>', 'image/png'), (PNG, 'text/html')):
        with pytest.raises(MediaError): validate_tile(data, mime)
    assert cache_lifetime({}, 'osm', 1000) == 7 * 86400
    assert cache_lifetime({"cache-control": 'max-age=3600', 'age': '30'}, 'osm', 1000) == 3570
    assert cache_lifetime({"cache-control": 'no-store'}, 'esri-imagery', 1000) == 0
    with pytest.raises(MediaError): cache_lifetime({"cache-control": 'no-cache'}, 'osm', 1000)


def test_duplicate_inflight_tiles_share_one_real_cache_publication(file_app):
    _, _, _, uid, sid, _ = file_app
    started, finish, second_started = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def transport(job):
        calls.append(job)
        started.set()
        assert finish.wait(3)
        return PNG, 'image/png', {"cache-control": "max-age=3600"}
    service = GisService(transport=transport, rate_interval=0)
    info = next(value for value in service.configure(uid, sid, 'osm', GisProviderConfig(enabled=True, network_consent=True, license_confirmed=True, contact=CONTACT)).providers if value.provider == 'osm')
    def request(second=False):
        if second:
            second_started.set()
        return service.tile(uid, sid, 'osm', info.revision, 'map', 1, 0, 0)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request)
        assert started.wait(3)
        second = pool.submit(request, True)
        assert second_started.wait(3)
        finish.set()
        assert first.result(timeout=3) == second.result(timeout=3) == (PNG, 'image/png')
    assert len(calls) == 1 and service.key_locks == {}


def test_cache_rejects_links_and_paths_without_opening_foreign_files(file_app, tmp_path):
    cache = GisCache()
    foreign = tmp_path / 'synthetic-foreign.txt'
    foreign.write_text('synthetic-only', encoding='utf-8')
    with cache.directory() as fd:
        os.symlink(str(foreign), 'a' * 64 + '.tile', dir_fd=fd)
    with pytest.raises(MediaError) as caught:
        cache.get('a' * 64)
    assert caught.value.code == 'gis_cache_invalid'
    with pytest.raises(MediaError):
        cache.get('../synthetic-foreign')
    assert foreign.read_text(encoding='utf-8') == 'synthetic-only'


def test_dns_mixed_public_and_private_answer_is_entirely_rejected(monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))])
    with pytest.raises(MediaError) as caught:
        public_addresses('tile.openstreetmap.org')
    assert caught.value.code == 'gis_dns_rejected'


def test_http_worker_wall_timeout_is_sanitized_and_releases_slot(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired('private URL never shown', 12)
    monkeypatch.setattr('jjkingcode.web.gis_http.subprocess.run', timeout)
    for _ in range(5):
        with pytest.raises(MediaError) as caught:
            fetch_tile({"provider": "osm", "layer": "map", "z": 1, "x": 0, "y": 0, "contact": CONTACT})
        assert caught.value.code == 'gis_timeout' and 'private URL' not in caught.value.message


def test_provider_rate_limit_is_application_wide_without_real_waits():
    clock, sleeps = [10.0], []
    service = GisService(monotonic=lambda: clock[0], sleeper=lambda value: sleeps.append(value), rate_interval=.5)
    service._rate('osm')
    service._rate('osm')
    service._rate('osm')
    assert sleeps == [.5, 1.0]
    with pytest.raises(MediaError) as caught:
        service._rate('osm')
    assert caught.value.code == 'gis_rate_limit'


def test_real_http_worker_rejects_unregistered_target_before_any_dns_or_connect(tmp_path):
    from jjkingcode.web import gis_http
    environment = {'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path), 'PATH': os.defpath,
                   'JJKINGCODE_DISABLE_PLUGINS': '1', 'PYTHON_DOTENV_DISABLED': '1', 'LANG': 'C.UTF-8'}
    process = subprocess.run([sys.executable, '-I', '-B', str(Path(gis_http.__file__).with_name('gis_http_worker.py'))],
        input=json.dumps({'provider': 'https://127.0.0.1/private'}).encode(), stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, cwd=tmp_path, env=environment, timeout=10)
    assert process.returncode == 0
    assert json.loads(process.stdout)['code'] == 'gis_provider_invalid'


def test_transport_worker_does_not_inherit_proxies_or_credentials(monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', 'http://synthetic.invalid:9999')
    monkeypatch.setenv('SYNTHETIC_CLOUD_KEY', 'DO_NOT_FORWARD')
    def run(command, **kwargs):
        assert command[1:3] == ['-I', '-B']
        assert 'HTTPS_PROXY' not in kwargs['env'] and 'SYNTHETIC_CLOUD_KEY' not in kwargs['env']
        assert kwargs['timeout'] == 12
        return type('Reply', (), {'returncode': 0, 'stdout': json.dumps({'data': base64.b64encode(PNG).decode(), 'content_type': 'image/png', 'headers': {}}).encode()})()
    monkeypatch.setattr('jjkingcode.web.gis_http.subprocess.run', run)
    assert fetch_tile({"provider": "osm", "layer": "map", "z": 1, "x": 0, "y": 0, "contact": CONTACT})[:2] == (PNG, 'image/png')
