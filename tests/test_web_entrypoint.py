"""Independent Web entry, explicit port intent and retired-asset boundaries."""
from __future__ import annotations

import errno
import json
import os
import socket

from fastapi.testclient import TestClient
import pytest
import uvicorn

from jjkingcode.web import asgi, server
from jjkingcode.web.export_protocol import contract_fingerprint


def test_public_web_entry_is_only_an_asgi_adapter(monkeypatch):
    calls = []
    monkeypatch.setattr(asgi, 'start_server', lambda **options: calls.append(options))
    server.start_web_server(port=0, host='127.0.0.1', no_auth=True)
    assert calls == [{'port': 0, 'host': '127.0.0.1', 'no_auth': True}]
    assert not hasattr(server, '_handle_connection')
    assert not hasattr(server, '_build_html')


@pytest.mark.parametrize('intent', ['implicit-busy', 'explicit-busy', 'explicit-zero'])
def test_uvicorn_entry_preserves_port_intent_and_cleans_listener(monkeypatch, intent):
    monkeypatch.setenv('JJKINGCODE_WEB_SERVER', 'outer-marker')
    captured = []

    class ServerProbe:
        def __init__(self, config):
            self.config = config

        def run(self, *, sockets):
            assert self.config.workers == 1 and self.config.reload is False
            assert self.config.ws_max_size == 256 * 1024
            assert len(sockets) == 1
            captured.append((sockets[0], sockets[0].getsockname()[1]))
            assert self.config.port == captured[-1][1]
            assert os.environ['JJKINGCODE_WEB_SERVER'] == '1'

    monkeypatch.setattr(uvicorn, 'Server', ServerProbe)
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen(1)
        taken = occupied.getsockname()[1]
        monkeypatch.setattr(asgi, 'DEFAULT_PORT', taken)
        if intent == 'explicit-busy':
            with pytest.raises(OSError) as error:
                asgi.start_server(port=taken)
            assert error.value.errno == errno.EADDRINUSE
            assert captured == []
        else:
            asgi.start_server(port=None if intent == 'implicit-busy' else 0)
            assert captured[0][1] > 0 and captured[0][1] != taken
            assert captured[0][0].fileno() == -1
    assert os.environ['JJKINGCODE_WEB_SERVER'] == 'outer-marker'


def test_recursive_web_entry_never_binds_a_socket(monkeypatch):
    monkeypatch.setenv('JJKINGCODE_WEB_SERVER', '1')
    monkeypatch.setattr(asgi.socket, 'create_server', lambda *args, **kwargs: pytest.fail('recursive bind'))
    with pytest.raises(RuntimeError, match='recursive'):
        asgi.start_server()


def test_retired_pages_and_assets_are_404_not_spa_fallback(tmp_path):
    dist = tmp_path / 'dist'
    dist.mkdir()
    (dist / 'assets').mkdir(exist_ok=True)
    (dist / 'index.html').write_text('<div id="root"></div><script type="module" src="/assets/fixture.js"></script>')
    (dist / 'build-info.json').write_text(json.dumps({
        'schema_version': 1, 'frontend': 'react', 'protocol_sha256': contract_fingerprint(),
    }), encoding='utf-8')
    client = TestClient(asgi.create_app(base_config={}, dist_dir=dist))
    try:
        for path in ('/', '/chat', '/index.html'):
            response = client.get(path)
            assert response.status_code == 200
            assert 'id="root"' in response.text and 'type="module"' in response.text
        for path in ('/terminal', '/xterm.min.js', '/xterm.min.css', '/addon-fit.min.js',
                     '/addon-web-links.min.js', '/chat.html', '/marked.min.js', '/static/js/chat.js', '/static/platform.css',
                     '/static/vendor/echarts-5.6.0.min.js', '/static/vendor/leaflet-1.9.4/leaflet.js',
                     '/assets/missing-build-chunk.js', '/api/no-such-route'):
            response = client.get(path)
            assert response.status_code == 404, path
            assert 'id="root"' not in response.text
    finally:
        client.close()
