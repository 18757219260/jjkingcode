"""Build and exercise local Python distributions without downloading dependencies.

Run with the project's Python and -I; --output must name a new directory.
Third-party dependencies are reused from that Python, not resolved afresh.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import http.cookiejar
import importlib.metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
FRONTEND_SUFFIXES = {'.json', '.ts', '.tsx', '.js', '.css', '.mjs', '.html'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def inventory(directory):
    result = {}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink():
            raise ValueError(f'symlink in release input: {path}')
        if path.is_file():
            data = path.read_bytes()
            result[path.relative_to(directory).as_posix()] = {'sha256': digest(data), 'size': len(data)}
    return result


def allowed_runtime(name):
    path = PurePosixPath(name)
    if path.parts[0] != 'jjkingcode':
        return False
    if any(part in {'__pycache__', 'node_modules', '.git', '.env', 'results'} or part.startswith('.env')
           for part in path.parts):
        return False
    if name.startswith('jjkingcode/web/frontend/'):
        return False
    return (path.suffix == '.py'
            or name.startswith(('jjkingcode/prompts/', 'jjkingcode/agent_templates/')) and path.suffix == '.md'
            or name in {'jjkingcode/web/README.md', 'jjkingcode/web/MIGRATION.md',
                        'jjkingcode/web/favicon.ico', 'jjkingcode/web/favicon.png'}
            or name.startswith('jjkingcode/web/dist/')
            or name.startswith('jjkingcode/web/static/') and
            (path.name.startswith(('LICENSE', 'NOTICE', 'favicon.'))))


def snapshot(candidate, destination):
    destination.mkdir()
    for name in ('pyproject.toml', 'setup.py', 'MANIFEST.in', 'README.md'):
        shutil.copy2(ROOT / name, destination / name)
    for path in sorted((ROOT / 'jjkingcode').rglob('*')):
        name = path.relative_to(ROOT).as_posix()
        parts = path.relative_to(ROOT).parts
        if any(part in {'node_modules', '__pycache__', '.vite', 'dist'} for part in parts):
            continue
        frontend = name.startswith('jjkingcode/web/frontend/') and path.suffix in FRONTEND_SUFFIXES
        if not (frontend or allowed_runtime(name)) or not path.is_file():
            continue
        if path.is_symlink():
            raise ValueError(f'symlink in source snapshot: {name}')
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    shutil.copytree(candidate, destination / 'jjkingcode/web/dist')
    return inventory(destination)


def environment(home):
    home.mkdir(parents=True)
    return {'PATH': os.defpath, 'HOME': str(home), 'USERPROFILE': str(home),
            'XDG_CONFIG_HOME': str(home / 'config'), 'XDG_CACHE_HOME': str(home / 'cache'),
            'XDG_DATA_HOME': str(home / 'data'), 'LANG': 'C.UTF-8',
            'PYTHON_DOTENV_DISABLED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
            'PYTHONUNBUFFERED': '1', 'PIP_NO_INDEX': '1', 'PIP_DISABLE_PIP_VERSION_CHECK': '1',
            'JJKINGCODE_WEB_DB': str(home / 'web.sqlite3'),
            'JJKINGCODE_AGRI_DIR': str(home / 'agri'),
            'JJKINGCODE_WEB_SECRET': secrets.token_urlsafe(40)}


def command(args, cwd, env, log):
    with log.open('wb') as stream:
        subprocess.run(args, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT,
                       check=True, timeout=240)


def build(source, output, env, log, *, sdist):
    output.mkdir()
    # setuptools is already installed; no build frontend or isolated-env download.
    code = ('import sys; from setuptools import build_meta; '
            'source, output = sys.argv[1:]; import os; os.chdir(source); '
            + ('build_meta.build_sdist(output); ' if sdist else '')
            + 'build_meta.build_wheel(output)')
    command([sys.executable, '-I', '-c', code, str(source), str(output)], output, env, log)


def safe_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or '\\' in name or ':' in name or any(
            part in {'', '.', '..'} for part in name.rstrip('/').split('/')):
        raise ValueError(f'unsafe archive member: {name}')
    if any(part.startswith('.env') or part in {'node_modules', '__pycache__', 'results', '.git'}
           for part in path.parts):
        raise ValueError(f'forbidden archive member: {name}')
    return path


def archive(path):
    files = {}
    total = 0
    if path.suffix == '.whl':
        with zipfile.ZipFile(path) as package:
            members = package.infolist()
            for member in members:
                safe_name(member.filename)
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}:
                    raise ValueError('special ZIP member')
                if member.is_dir():
                    continue
                total += member.file_size
                if total > MAX_ARCHIVE_BYTES or len(files) >= 10000 or member.filename in files:
                    raise ValueError('archive budget or duplicate member')
                files[member.filename] = package.read(member)
        records = [name for name in files if name.endswith('.dist-info/RECORD')]
        if len(records) != 1:
            raise ValueError('wheel must have exactly one RECORD')
        seen = set()
        for name, hash_value, size in csv.reader(io.StringIO(files[records[0]].decode())):
            if name in seen or name not in files:
                raise ValueError('invalid RECORD member')
            seen.add(name)
            if name == records[0]:
                if hash_value or size:
                    raise ValueError('RECORD self hash must be empty')
            else:
                expected = 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(files[name]).digest()).decode().rstrip('=')
                if hash_value != expected or size != str(len(files[name])):
                    raise ValueError(f'wheel RECORD mismatch: {name}')
        if seen != set(files):
            raise ValueError('wheel RECORD is incomplete')
    else:
        with tarfile.open(path, 'r:gz') as package:
            members = package.getmembers()
            if len(members) > 10000:
                raise ValueError('too many TAR members')
            roots = set()
            for member in members:
                parts = safe_name(member.name).parts
                roots.add(parts[0])
                if not (member.isdir() or member.isfile()):
                    raise ValueError('links/special TAR members are forbidden')
                if member.isdir():
                    continue
                name = '/'.join(parts[1:])
                total += member.size
                if not name or total > MAX_ARCHIVE_BYTES or name in files:
                    raise ValueError('archive budget or duplicate member')
                with package.extractfile(member) as stream:
                    files[name] = stream.read()
            if len(roots) != 1:
                raise ValueError('sdist must have one root')
    for name in files:
        if allowed_runtime(name):
            continue
        parts = PurePosixPath(name).parts
        metadata = (len(parts) == 2 and parts[0].endswith(('.dist-info', '.egg-info'))
                    and parts[1] in {'METADATA', 'WHEEL', 'RECORD', 'top_level.txt', 'PKG-INFO',
                                     'SOURCES.txt', 'dependency_links.txt', 'requires.txt'})
        source = path.suffix != '.whl' and (
            name in {'pyproject.toml', 'setup.py', 'MANIFEST.in', 'README.md', 'PKG-INFO', 'setup.cfg'}
            or name.startswith('jjkingcode/web/frontend/') and PurePosixPath(name).suffix in FRONTEND_SUFFIXES)
        if not (metadata or source):
            raise ValueError(f'unexpected package member: {name}')
    return files


def assert_payload(files, expected):
    actual = {name: {'sha256': digest(data), 'size': len(data)}
              for name, data in files.items() if allowed_runtime(name)}
    wanted = {name: value for name, value in expected.items() if allowed_runtime(name)}
    if actual != wanted:
        changed = sorted(name for name in set(actual) | set(wanted) if actual.get(name) != wanted.get(name))
        raise ValueError('runtime payload differs: ' + repr(changed))


def server(target, port, report):
    sys.path.insert(0, str(target))
    connect = socket.socket.connect
    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in {'127.0.0.1', 'localhost', '::1'}:
            raise RuntimeError('external connection forbidden in release smoke')
        return connect(sock, address)
    socket.socket.connect = local_connect
    import jjkingcode
    import uvicorn
    from jjkingcode.web.asgi import create_app
    application = create_app(no_auth=False)
    @application.middleware('http')
    async def verify_imports(request, call_next):
        response = await call_next(request)
        modules = {name: str(Path(module.__file__).resolve()) for name, module in list(sys.modules.items())
                   if (name == 'jjkingcode' or name.startswith('jjkingcode.')) and getattr(module, '__file__', None)}
        if not modules or any(not Path(path).is_relative_to(target) for path in modules.values()):
            raise RuntimeError('runtime import escaped installed target')
        save_json(report, {'package': jjkingcode.__file__, 'modules': modules})
        return response
    uvicorn.run(application, host='127.0.0.1', port=port, workers=1, log_level='warning')


def smoke(wheel, output, env, expected):
    output.mkdir()
    target = output / 'installed'
    cwd = output / 'empty-cwd'
    cwd.mkdir()
    command([sys.executable, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps',
             '--no-build-isolation', '--target', str(target), str(wheel)], cwd, env, output / 'install.log')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    cookies = http.cookiejar.CookieJar()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(cookies))
    def request(path, method='GET', body=None, headers=None, status=200):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
            headers={'Origin': base, **({'Content-Type': 'application/json'} if data else {}), **(headers or {})})
        try:
            response = client.open(req, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read()
            if response.code != status:
                raise ValueError(f'{method} {path}: HTTP {response.code}, expected {status}')
            return raw
    with (output / 'server.log').open('wb') as log:
        child = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()),
            '--serve', str(port), '--target', str(target), '--report', str(output / 'module-origins.json')],
            cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 40
            while True:
                if child.poll() is not None:
                    raise RuntimeError('installed server exited before health')
                try:
                    health = json.loads(request('/health'))
                    assert health['ok'] and health['db'] == 'ok'
                    break
                except (OSError, ValueError):
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(.1)
            index = request('/')
            assert digest(index) == expected['jjkingcode/web/dist/index.html']['sha256']
            assets = re.findall(r'(?:src|href)="(/assets/[^\"]+)"', index.decode())
            assert assets
            for name, value in expected.items():
                prefix = 'jjkingcode/web/dist/assets/'
                if name.startswith(prefix):
                    raw = request('/assets/' + name[len(prefix):])
                    assert digest(raw) == value['sha256']
            password = 'Offline-release-test-password!'
            request('/api/auth/register', 'POST', {'username': 'release-owner', 'password': password})
            csrf = {'X-CSRF-Token': next(cookie.value for cookie in cookies if cookie.name == 'ccsrf')}
            sid = json.loads(request('/api/sessions', 'POST', {'title': 'Installed release'}, csrf))['session']['id']
            request('/api/config?sid=' + sid)
            request('/api/config', 'PATCH', {'session_id': sid, 'config': {'verbose': True}}, csrf)
            assert json.loads(request('/api/config?sid=' + sid))['verbose'] is True
            help_result = request('/api/prompt', 'POST', {'session_id': sid, 'prompt': '/help',
                'request_key': 'release-help'}, {**csrf, 'Accept': 'text/event-stream'}).decode()
            assert 'data:' in help_result and '/help' in help_result and '/config' in help_result
            for path in ('/terminal', '/api/terminal', '/static/terminal.js'):
                request(path, status=404)
            # urllib forces Connection: close, so use an actual WebSocket upgrade.
            key = base64.b64encode(secrets.token_bytes(16)).decode()
            upgrade = (f'GET /ws/terminal HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
                       f'Origin: {base}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n'
                       f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n')
            with socket.create_connection(('127.0.0.1', port), timeout=20) as connection:
                connection.sendall(upgrade.encode('ascii'))
                with connection.makefile('rb') as response:
                    status_line = response.readline(4096).decode('ascii')
                assert status_line.split()[1] == '403', status_line
            request('/api/auth/logout', 'POST', {}, csrf)
            request('/api/auth/login', 'POST', {'username': 'release-owner', 'password': password})
            request('/api/auth/whoami')
        finally:
            child.terminate()
            try:
                child.wait(timeout=25)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)
    return {'status': 'PASS', 'checks': ['installed module origins', 'health/SQLite', 'index/all assets',
            'register/login/logout', 'session/config/CSRF', 'native /help SSE', 'retired terminal HTTP/WS']}


def run(candidate, output):
    output.mkdir(parents=True, exist_ok=False)
    result = {'status': 'FAIL', 'dependencies': 'reused installed third-party packages; no dependency resolution/download'}
    save_json(output / 'dependency-versions.json', {item.metadata['Name']: item.version
              for item in importlib.metadata.distributions() if item.metadata['Name']})
    try:
        candidate_before = inventory(candidate)
        source = output / 'source'
        expected = snapshot(candidate, source)
        save_json(output / 'source-files.json', expected)
        env = environment(output / 'build-home')
        packages = output / 'packages'
        build(source, packages, env, output / 'build.log', sdist=True)
        wheel, = packages.glob('*.whl')
        sdist, = packages.glob('*.tar.gz')
        wheel_files, sdist_files = archive(wheel), archive(sdist)
        assert_payload(wheel_files, expected)
        assert_payload(sdist_files, expected)
        for name, value in expected.items():
            assert name in sdist_files and digest(sdist_files[name]) == value['sha256'], 'sdist source differs: ' + name
        unpacked = output / 'sdist-source'
        unpacked.mkdir()
        # Never use extractall: only validated regular-file bytes in a new directory.
        for name, data in sdist_files.items():
            target = unpacked / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(data)
        rebuilt = output / 'rebuilt'
        build(unpacked, rebuilt, env, output / 'rebuild.log', sdist=False)
        rebuilt_wheel, = rebuilt.glob('*.whl')
        assert_payload(archive(rebuilt_wheel), expected)
        result['wheel_smoke'] = smoke(wheel, output / 'wheel-smoke', environment(output / 'wheel-home'), expected)
        result['rebuilt_smoke'] = smoke(rebuilt_wheel, output / 'rebuilt-smoke', environment(output / 'rebuilt-home'), expected)
        assert inventory(candidate) == candidate_before
        assert snapshot(candidate, output / 'source-after') == expected, 'source changed during release acceptance'
        result.update(status='PASS', wheel=wheel.name, sdist=sdist.name,
                      runtime_files=sum(allowed_runtime(name) for name in expected),
                      candidate_files=candidate_before, payload_rebuilt_identical=True)
        save_json(output / 'package-files.json', inventory(packages))
    except Exception as error:
        result['error'] = f'{type(error).__name__}: {error}'
        raise
    finally:
        save_json(output / 'result.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--serve', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--target', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--report', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve is not None:
        server(args.target.resolve(), args.serve, args.report)
    else:
        if args.candidate is None or args.output is None:
            parser.error('--candidate and --output are required')
        print(json.dumps(run(args.candidate.resolve(), args.output.resolve()), ensure_ascii=False))


if __name__ == '__main__':
    main()
