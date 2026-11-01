"""Official AMap adapter contract tests. No real key, SDK or upstream connection."""
import concurrent.futures
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from jjkingcode.common.media import MediaError
from jjkingcode.web import db
from jjkingcode.web.amap_proxy import AMAP_MAX_BYTES, amap_parameters, amap_response, amap_target, validate_amap
from jjkingcode.web.gis_http import fetch_amap, fetch_pinned_amap
from jjkingcode.web.gis_protocol import GisProviderConfig
from jjkingcode.web.gis_service import GisService
from test_fastapi_web import web_app, register, new_session
from test_session_files import file_app

KEY, SECRET = 'SYNTHETIC_PUBLIC_AMAP_KEY_12345', 'SYNTHETIC_PRIVATE_AMAP_CODE_67890'
BODY = {'enabled': True, 'network_consent': True, 'license_confirmed': True, 'public_web_key_allowed': True, 'key': KEY, 'security_key': SECRET}


def install(fixture, **kwargs):
    calls = []
    def transport(job):
        calls.append(job)
        return b'{"status":"1","data":{"message":"synthetic only"}}', 'application/json', {}
    instance = GisService(amap_transport=transport, rate_interval=0, **kwargs)
    fixture[1].state.gis = instance
    return instance, calls


def enable(client, sid, headers):
    response = client.put(f'/api/map-providers/{sid}/amap-vector', headers=headers, json=BODY)
    assert response.status_code == 200, response.text
    return next(value for value in response.json()['providers'] if value['provider'] == 'amap-vector')


def prefix(sid, value):
    return f'/api/map-amap/{sid}/amap-vector/{value["revision"]}'


def test_configuration_does_not_publish_keys_until_explicit_public_sdk_grant(file_app):
    client, _, _, uid, sid, headers = file_app
    _, calls = install(file_app)
    for field in ('network_consent', 'license_confirmed', 'public_web_key_allowed'):
        denied = client.put(f'/api/map-providers/{sid}/amap-vector', headers=headers, json={**BODY, field: False})
        assert denied.status_code == 400
    saved = client.put(f'/api/map-providers/{sid}/amap-vector', headers=headers, json={'key': KEY, 'security_key': SECRET})
    assert saved.status_code == 200 and KEY not in saved.text and SECRET not in saved.text
    value = enable(client, sid, headers)
    assert value['implemented'] and value['status'] == 'ready_unverified'
    assert calls == [] and db.repo.list_runs(uid, sid) == []
    launch = client.get(prefix(sid, value) + '/launch')
    assert launch.status_code == 200 and launch.json()['public_key'] == KEY
    assert SECRET not in launch.text and launch.headers['cache-control'] == 'private, no-store'
    assert launch.json()['service_host'] == prefix(sid, value) + '/_AMapService'
    assert KEY not in client.get(f'/api/map-providers/{sid}').text
    assert SECRET not in client.get(f'/api/sessions/{sid}').text
    bare = f'/api/map-tiles/{sid}/amap-vector/{value["revision"]}/map/1/0/0'
    assert client.get(bare).status_code == 400 and calls == []


def test_launch_and_proxy_are_session_owned_and_revision_scoped(file_app):
    client, app, _, _, sid, headers = file_app
    _, calls = install(file_app)
    value = enable(client, sid, headers)
    visitor = TestClient(app)
    try:
        _, other_headers = register(visitor, 'amapvisitor')
        assert visitor.get(prefix(sid, value) + '/launch').status_code == 404
        assert visitor.get(prefix(sid, value) + '/_AMapService/v3/log/init').status_code == 404
        other_sid = new_session(visitor, other_headers)
        assert visitor.get(prefix(other_sid, value) + '/launch').status_code == 403
    finally:
        visitor.close()
    assert calls == []
    newer = enable(client, sid, headers)
    assert client.get(prefix(sid, value) + '/launch').status_code == 409
    assert client.get(prefix(sid, newer) + '/launch').status_code == 200
    client.put(f'/api/map-providers/{sid}/amap-vector', headers=headers, json={'enabled': False, 'clear_credentials': True})
    assert client.get(prefix(sid, newer) + '/_AMapService/v3/log/init').status_code == 403


def test_proxy_injects_secret_only_upstream_and_reconstructs_validated_jsonp(file_app):
    client, _, _, _, sid, headers = file_app
    _, calls = install(file_app)
    value = enable(client, sid, headers)
    response = client.get(prefix(sid, value) + '/_AMapService/v3/log/init', params={'key': KEY, 'callback': 'AMap._cb_1', 'product': 'JsInit'})
    assert response.status_code == 200 and response.headers['content-type'].startswith('application/javascript')
    assert response.text.startswith('/**/AMap._cb_1(') and SECRET not in response.text
    assert calls[0]['security_key'] == SECRET
    host, path = amap_target(calls[0])
    query = parse_qs(urlsplit(path).query)
    assert host == 'restapi.amap.com' and query['jscode'] == [SECRET] and query['key'] == [KEY]
    assert 'callback' not in query and query['output'] == ['json']
    assert 'jscode' not in str(calls[0]['parameters'])
    assert amap_target({**calls[0], 'path': 'v4/map/styles'})[0] == 'webapi.amap.com'
    payload, _ = amap_response({'name': '</script><img src=x>'}, 'AMap._cb_1')
    assert b'<' not in payload and b'\\u003c' in payload


@pytest.mark.parametrize('pairs', [[['jscode', SECRET]], [['url', 'https://127.0.0.1']], [['key', 'WRONG_KEY_123']],
                                  [['callback', 'x);alert(1)//']], [['callback', '__proto__.x']], [['callback', 'constructor.constructor']],
                                  [['key', KEY], ['key', KEY]], [['x', '\r\nCookie: x']], [['x', 'a' * 4097]]])
def test_invalid_parameters_never_reach_transport(file_app, pairs):
    client, _, _, _, sid, headers = file_app
    _, calls = install(file_app)
    value = enable(client, sid, headers)
    response = client.get(prefix(sid, value) + '/_AMapService/v3/log/init', params=pairs)
    assert response.status_code in (400, 403) and calls == []


def test_unknown_and_service_write_routes_are_not_generic_proxies(file_app):
    client, _, _, _, sid, headers = file_app
    _, calls = install(file_app)
    for path in ('v3/place/text', 'v3/weather/weatherInfo', 'v4/track/upload', 'https://example.invalid', 'v3/log/init/extra'):
        value = enable(client, sid, headers)
        result = client.get(prefix(sid, value) + '/_AMapService/' + path)
        assert result.status_code == 400 and result.json()['code'] == 'gis_amap_path'
    value = enable(client, sid, headers)
    assert client.post(prefix(sid, value) + '/_AMapService/v3/log/init', headers=headers, json={}).status_code == 405
    assert calls == []


@pytest.mark.parametrize('data,mime', [(b'cb({});', 'application/javascript'), (b'<html/>', 'text/html'), (b'[]', 'image/png'),
                                     (b'{}' + b' ' * AMAP_MAX_BYTES, 'application/json'), (b'{"x":NaN}', 'application/json'),
                                     (b'{"x":1e999}', 'application/json'), (b'"standalone"', 'application/json')])
def test_proxy_never_executes_upstream_js_and_requires_bounded_finite_json(data, mime):
    with pytest.raises(MediaError):
        validate_amap(data, mime, SECRET)


def test_upstream_authentication_failure_is_explicit_without_echoing_provider_details():
    with pytest.raises(MediaError) as caught:
        validate_amap(b'{"status":"0","info":"INVALID_USER_SCODE"}', 'application/json', SECRET)
    assert caught.value.code == 'gis_amap_auth' and 'INVALID_USER_SCODE' not in caught.value.message


def test_secret_echo_including_json_unicode_escapes_is_not_delivered(file_app):
    client, _, _, _, sid, headers = file_app
    instance, _ = install(file_app)
    value = enable(client, sid, headers)
    escaped = ''.join('\\u%04x' % ord(char) for char in SECRET)
    data = ('{"echo":"' + escaped + '"}').encode()
    instance.amap_transport = lambda _: (data, 'application/json', {})
    response = client.get(prefix(sid, value) + '/_AMapService/v3/log/init')
    assert response.status_code == 502 and SECRET not in response.text
    assert next(item for item in client.get(f'/api/map-providers/{sid}').json()['providers'] if item['provider'] == 'amap-vector')['status'] == 'error'


def test_revocation_during_proxy_discards_response(file_app):
    _, _, _, uid, sid, _ = file_app
    started, finish = threading.Event(), threading.Event()
    def transport(job):
        started.set(); assert finish.wait(3)
        return b'{"ok":true}', 'application/json', {}
    instance, _ = install(file_app)
    instance.amap_transport = transport
    value = next(item for item in instance.configure(uid, sid, 'amap-vector', GisProviderConfig(**BODY)).providers if item.provider == 'amap-vector')
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(instance.amap_proxy, uid, sid, 'amap-vector', value.revision, 'v3/log/init', [])
        assert started.wait(3); instance.clear(uid=uid, sid=sid); finish.set()
        with pytest.raises(MediaError) as caught:
            pending.result(timeout=3)
    assert caught.value.code == 'gis_not_enabled'


@pytest.mark.parametrize('disabled', ['1', 'true', 'yes', 'on', 't', 'y'])
def test_disabled_dotenv_never_probes_paths_even_when_forced(monkeypatch, disabled):
    from jjkingcode.common import config
    monkeypatch.setenv('PYTHON_DOTENV_DISABLED', disabled)
    monkeypatch.setattr(config, '_dotenv_loaded', False)
    with monkeypatch.context() as scope:
        scope.setattr(config.Path, 'cwd', classmethod(lambda cls: pytest.fail('disabled dotenv must not probe cwd')))
        scope.setattr(config.Path, 'is_file', lambda self: pytest.fail('disabled dotenv must not probe files'))
        config._load_dotenv_safe(force=True)
    assert not config._dotenv_loaded


def test_amap_target_rejected_before_dns_and_worker_pool(monkeypatch):
    from jjkingcode.web import gis_http
    monkeypatch.setattr(gis_http.socket, 'getaddrinfo', lambda *a, **kw: pytest.fail('must not resolve DNS'))
    job = {'kind': 'amap', 'path': 'v3/weather/weatherInfo', 'parameters': [], 'key': KEY, 'security_key': SECRET}
    for fetch in (fetch_amap, fetch_pinned_amap):
        with pytest.raises(MediaError):
            fetch(job)
    with pytest.raises(MediaError):
        amap_parameters([['callback', 'x' * 129]])
