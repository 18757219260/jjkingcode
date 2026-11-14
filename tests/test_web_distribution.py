"""Packaging requires complete prebuilt assets and never starts a Node build."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
from unittest.mock import patch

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
