"""Explicit geocoding policy and lifetime tests, never real upstream requests."""
import concurrent.futures
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from jjkingcode.common.media import MediaError
from jjkingcode.web import db
from jjkingcode.web.gis_http import fetch_pinned_search, fetch_search
from jjkingcode.web.map_search import MapSearchService
from jjkingcode.web.search_protocol import MapSearchRequest
from jjkingcode.web.search_provider import DEFAULT_SEARCH_HOST, SEARCH_MAX_BYTES, search_target, validate_search
from test_fastapi_web import web_app, register, new_session
from test_session_files import file_app

CONTACT = 'https://example.invalid/search-contact'
PLACE = {'display_name': '合成公开地点（非实测）', 'lat': '32.1', 'lon': '118.5'}
DATA = json.dumps([PLACE], ensure_ascii=False).encode()


def command(**changes):
    return MapSearchRequest(query='合成地点', service_host=DEFAULT_SEARCH_HOST, contact=CONTACT,
                            network_consent=True, license_confirmed=True, **changes)


def service(**kwargs):
    calls = []
    def transport(job):
        calls.append(dict(job))
        return DATA, 'application/json', {'cache-control': 'max-age=3600'}
    return MapSearchService(transport=transport, **kwargs), calls


def install(fixture):
    instance, calls = service()
    fixture[1].state.gis.search = instance
    return instance, calls


def test_search_is_explicit_owned_post_and_does_not_start_agent(file_app):
    client, app, _, uid, sid, headers = file_app
    _, calls = install(file_app)
    info = client.get(f'/api/map-search/{sid}')
    assert info.status_code == 200 and info.json()['enabled'] and calls == []
    body = command().model_dump()
    assert client.post(f'/api/map-search/{sid}', json=body).status_code == 403
    for field in ('network_consent', 'license_confirmed'):
        denied = client.post(f'/api/map-search/{sid}', headers=headers, json={**body, field: False})
        assert denied.status_code == 400
    assert client.post(f'/api/map-search/{sid}', headers=headers, json={**body, 'host': '127.0.0.1'}).status_code == 400
    visitor = TestClient(app)
    try:
        _, vh = register(visitor, 'searchvisitor')
        assert visitor.get(f'/api/map-search/{sid}').status_code == 404
        assert visitor.post(f'/api/map-search/{sid}', headers=vh, json=body).status_code == 404
    finally:
        visitor.close()
    assert calls == []
    response = client.post(f'/api/map-search/{sid}', headers=headers, json=body)
    assert response.status_code == 200 and response.headers['cache-control'] == 'private, no-store'
    assert response.json()['results'] == [{'name': PLACE['display_name'], 'latitude': 32.1, 'longitude': 118.5}]
    assert not response.json()['cached'] and len(calls) == 1
    assert client.post(f'/api/map-search/{sid}', headers=headers, json=body).json()['cached']
    assert len(calls) == 1 and set(calls[0]) == {'kind', 'host', 'query', 'contact'}
    assert db.repo.list_runs(uid, sid) == []


@pytest.mark.parametrize('value', [' a ', '\r\n地点', '‮地点', ' ' * 10, 'x' * 201])
def test_query_rejects_controls_empty_and_budget(value):
    with pytest.raises(ValidationError):
        MapSearchRequest(**{**command().model_dump(), 'query': value})


def test_template_has_no_arbitrary_url_polygon_or_implicit_viewport():
    job = {'kind': 'search', 'host': DEFAULT_SEARCH_HOST, 'query': 'a&viewbox=private#x', 'contact': CONTACT}
    host, path = search_target(job)
    assert host == DEFAULT_SEARCH_HOST
    fields = parse_qs(urlsplit(path).query)
    assert fields == {'q': [job['query']], 'format': ['jsonv2'], 'limit': ['5'], 'addressdetails': ['0'], 'accept-language': ['zh,en']}
    for altered in ({**job, 'host': 'https://other.invalid/search'}, {**job, 'contact': CONTACT + '\r\nCookie: x'}, {**job, 'url': 'https://other.invalid'}):
        with pytest.raises(MediaError):
            search_target(altered)


@pytest.mark.parametrize('payload', [{}, [PLACE] * 6, [{**PLACE, 'lat': 'nan'}], [{**PLACE, 'lon': 181}],
                                    [{**PLACE, 'lat': True}], [{**PLACE, 'display_name': 'x' * 501}], [None]])
def test_invalid_responses_are_rejected_atomically(payload):
    with pytest.raises(MediaError) as caught:
        validate_search(json.dumps(payload).encode(), 'application/json')
    assert caught.value.code == 'gis_search_response'


def test_search_json_signature_byte_limit_and_safe_literal_name():
    assert validate_search(b'[]', 'application/json') == []
    name = '<img src=x onerror=alert(1)>'
    assert validate_search(json.dumps([{**PLACE, 'display_name': name}]).encode(), 'application/json')[0]['name'] == name
    for data, mime in ((DATA, 'text/html'), (b'x' * (SEARCH_MAX_BYTES + 1), 'application/json'), (b'[[[', 'application/json')):
        with pytest.raises(MediaError):
            validate_search(data, mime)


def test_cache_is_session_private_bounded_and_does_not_bypass_global_rate():
    now = [10.0]
    instance, calls = service(clock=lambda: now[0], monotonic=lambda: now[0])
    assert not instance.search(1, 'a', command()).cached
    assert instance.search(1, 'a', command()).cached
    for uid, sid in ((1, 'b'), (2, 'a')):
        with pytest.raises(MediaError) as caught:
            instance.search(uid, sid, command())
        assert caught.value.code == 'gis_search_rate'
    now[0] += 1
    assert not instance.search(2, 'a', command()).cached
    assert len(calls) == 2
    instance.clear(uid=1, sid='a')
    assert all(key[0] != 1 for key in instance.cache)
    assert instance.search(2, 'a', command()).cached
    now[0] += 3601
    instance.reap()
    assert not instance.cache
    for index in range(256):
        instance.cache[(1, 'a', str(index))] = (now[0] + 1, [])
    with pytest.raises(MediaError) as caught:
        instance.search(1, 'b', command())
    assert caught.value.code == 'gis_search_cache_full' and len(calls) == 2


def test_busy_is_shared_and_clear_during_search_discards_late_results():
    started, finish = threading.Event(), threading.Event()
    def transport(job):
        started.set()
        assert finish.wait(3)
        return DATA, 'application/json', {}
    instance = MapSearchService(transport=transport)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(instance.search, 1, 'a', command())
        assert started.wait(3)
        with pytest.raises(MediaError) as caught:
            instance.search(2, 'b', command())
        assert caught.value.code == 'gis_search_rate'
        instance.clear(uid=1, sid='a')
        finish.set()
        with pytest.raises(MediaError) as caught:
            pending.result(timeout=3)
    assert caught.value.code == 'gis_search_revoked' and not instance.cache and not instance.active and not instance.busy


@pytest.mark.parametrize('action', ['logout', 'delete', 'batch'])
def test_search_cache_follows_existing_session_cleanup(file_app, action):
    client, _, _, uid, sid, headers = file_app
    instance, _ = install(file_app)
    assert client.post(f'/api/map-search/{sid}', headers=headers, json=command().model_dump()).status_code == 200
    assert instance.cache
    if action == 'logout':
        response = client.post('/api/auth/logout', headers=headers, json={})
    elif action == 'delete':
        response = client.delete(f'/api/sessions/{sid}', headers=headers)
    else:
        response = client.post('/api/sessions/batch_delete', headers=headers, json={'ids': [sid]})
    assert response.status_code == 200 and not instance.cache


def test_upstream_cooldown_is_shared_even_after_user_cleanup():
    now, calls = [10.0], []
    def transport(job):
        calls.append(job)
        raise MediaError('synthetic only', code='gis_upstream_rate', status=429, details={'retry_after': 30})
    instance = MapSearchService(transport=transport, monotonic=lambda: now[0])
    with pytest.raises(MediaError):
        instance.search(1, 'a', command())
    instance.clear()
    now[0] += 2
    with pytest.raises(MediaError) as caught:
        instance.search(2, 'b', command())
    assert caught.value.code == 'gis_search_rate' and len(calls) == 1


def test_admin_can_disable_or_switch_compatible_host_without_accepting_client_host(monkeypatch):
    monkeypatch.setenv('JJKINGCODE_GEOCODER_HOST', 'off')
    disabled = MapSearchService()
    assert not disabled.info('s').enabled
    with pytest.raises(MediaError) as caught:
        disabled.search(1, 's', command())
    assert caught.value.code == 'gis_search_disabled'
    instance, calls = service(host='geocoder.example.invalid')
    with pytest.raises(MediaError) as caught:
        instance.search(1, 's', command())
    assert caught.value.code == 'gis_search_changed' and not calls
    body = MapSearchRequest(**{**command().model_dump(), 'service_host': 'geocoder.example.invalid'})
    assert instance.search(1, 's', body).service_host == 'geocoder.example.invalid'
    assert calls[0]['host'] == 'geocoder.example.invalid'


@pytest.mark.parametrize('control', ['no-store', 'no-cache', 'max-age=0'])
def test_search_respects_response_no_cache(control):
    def transport(job):
        return DATA, 'application/json', {'cache-control': control}
    instance = MapSearchService(transport=transport)
    assert not instance.search(1, 's', command()).cached and not instance.cache


def test_search_worker_rejects_invalid_target_before_dns(monkeypatch):
    from jjkingcode.web import gis_http
    monkeypatch.setattr(gis_http.socket, 'getaddrinfo', lambda *a, **kw: pytest.fail('DNS must not run'))
    with pytest.raises(MediaError):
        fetch_pinned_search({'kind': 'search', 'host': '127.0.0.1:80', 'query': 'ab', 'contact': CONTACT})
    with pytest.raises(MediaError):
        fetch_search({'kind': 'search', 'host': 'https://host.invalid', 'query': 'ab', 'contact': CONTACT})
