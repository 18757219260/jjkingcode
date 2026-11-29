"""Packaging requires complete prebuilt assets and never starts a Node build."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
LICENSES = ['ECharts-LICENSE.txt', 'ECharts-NOTICE.txt', 'Leaflet-LICENSE.txt']


@pytest.fixture
def build_guard(tmp_path):
    with patch('setuptools.setup') as setup:
        namespace = runpy.run_path(str(ROOT / 'setup.py'))
    assert 'build_py' in setup.call_args.kwargs['cmdclass']
    guard = namespace['require_workbench']
    guard.__globals__['ROOT'] = tmp_path
    return guard


def built(tmp_path):
    dist = tmp_path / 'jjkingcode/web/dist'
    (dist / 'assets').mkdir(parents=True)
    (dist / 'licenses').mkdir()
    (dist / '.vite').mkdir()
    (dist / 'index.html').write_text('<div id="root"></div><script type="module" src="/assets/main.js"></script>')
    (dist / '.vite/manifest.json').write_text('{}')
    for name in LICENSES:
        (dist / 'licenses' / name).write_text('offline license fixture')
    for name in ('main', 'echarts', 'leaflet'):
        (dist / f'assets/{name}.js').write_text('// offline generated fixture, never executed')
    metadata = {'schema_version': 1, 'frontend': 'react', 'protocol_sha256': 'a' * 64, 'libraries': {
        'echarts': {'version': '5.6.0', 'files': ['assets/echarts.js']},
        'leaflet': {'version': '1.9.4', 'files': ['assets/leaflet.js']},
    }}
    (dist / 'build-info.json').write_text(json.dumps(metadata))
    return dist, metadata


def test_distribution_refuses_missing_workbench_with_explicit_build_hint(build_guard):
    with pytest.raises(RuntimeError, match='npm --prefix jjkingcode/web/frontend run build'):
        build_guard()


def test_distribution_accepts_complete_prebuilt_workbench(tmp_path, build_guard):
    built(tmp_path)
    build_guard()


@pytest.mark.parametrize('defect', ['license', 'bundle', 'index-reference', 'wrong-version', 'outside-dist', 'missing-protocol', 'stale-protocol'])
def test_distribution_refuses_incomplete_or_unsafe_prebuilt_workbench(tmp_path, build_guard, defect):
    dist, metadata = built(tmp_path)
    if defect == 'license':
        (dist / 'licenses/Leaflet-LICENSE.txt').unlink()
    elif defect == 'bundle':
        (dist / 'assets/echarts.js').unlink()
    elif defect == 'index-reference':
        (dist / 'assets/main.js').unlink()
    elif defect == 'wrong-version':
        metadata['libraries']['leaflet']['version'] = '99.0.0'
    elif defect == 'missing-protocol':
        metadata.pop('protocol_sha256')
    elif defect == 'stale-protocol':
        generated = tmp_path / 'jjkingcode/web/frontend/src/generated'
        generated.mkdir(parents=True)
        (generated / 'protocol.ts').write_text('// a changed contract\n', encoding='utf-8')
    elif defect == 'outside-dist':
        (dist.parent / 'private.js').write_text('private fixture outside dist')
        metadata['libraries']['echarts']['files'] = ['../private.js']
    (dist / 'build-info.json').write_text(json.dumps(metadata))
    with pytest.raises(RuntimeError):
        build_guard()


def test_distribution_keeps_frontend_sources_out_of_wheel_but_in_sdist(tmp_path):
    source = tmp_path / 'source'
    output = tmp_path / 'packages'
    source.mkdir()
    output.mkdir()
    for name in ('setup.py', 'pyproject.toml', 'MANIFEST.in'):
        shutil.copyfile(ROOT / name, source / name)
    (source / 'README.md').write_text('# Package fixture\n', encoding='utf-8')
    dist, _ = built(source)
    wheel_resources = {
        'jjkingcode/__init__.py', 'jjkingcode/web/__init__.py',
        'jjkingcode/prompts/default.md', 'jjkingcode/agent_templates/example.md',
        'jjkingcode/web/README.md', 'jjkingcode/web/MIGRATION.md',
        'jjkingcode/web/favicon.ico', 'jjkingcode/web/static/favicon.png',
        'jjkingcode/web/static/vendor/leaflet-1.9.4/LICENSE.txt',
    }
    frontend_sources = {
        'jjkingcode/web/frontend/buildInfo.ts', 'jjkingcode/web/frontend/package-lock.json',
        'jjkingcode/web/frontend/src/components/Input.tsx',
    }
    forbidden = 'jjkingcode/web/frontend/node_modules/dependency/fixture.json'
    for name in wheel_resources | frontend_sources | {forbidden}:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('', encoding='utf-8')

    # Exercise setuptools itself: manifest matching differs for source and binary distributions.
    def build(kind):
        result = subprocess.run(
            [sys.executable, '-I', '-c', 'import sys; from setuptools import build_meta; '
             'getattr(build_meta, "build_" + sys.argv[1])(sys.argv[2])', kind, str(output)],
            cwd=source, capture_output=True, text=True, timeout=30, check=False,
        )
        assert result.returncode == 0, result.stderr

    build('wheel')
    wheel, = output.glob('*.whl')
    with zipfile.ZipFile(wheel) as archive:
        wheel_members = set(archive.namelist())
    assert not {name for name in wheel_members if name.startswith('jjkingcode/web/frontend/')}

    build('sdist')
    sdist, = output.glob('*.tar.gz')
    with tarfile.open(sdist, 'r:gz') as archive:
        source_members = {member.name.split('/', 1)[1] for member in archive if member.isfile()}
    assert frontend_sources <= source_members
    assert forbidden not in source_members
    expected_runtime = wheel_resources | {file.relative_to(source).as_posix() for file in dist.rglob('*') if file.is_file()}
    assert expected_runtime <= wheel_members
    assert expected_runtime <= source_members
