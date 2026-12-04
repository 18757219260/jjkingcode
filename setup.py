"""Package the explicit Python runtime and an already-built Web workbench.

Node is a build-machine concern: Python packaging never downloads dependencies
or invokes npm, and refuses to publish a wheel with a missing/incomplete UI.
"""
import hashlib
import json
from pathlib import Path
import re

from setuptools import setup
from setuptools.command.build_py import build_py

ROOT = Path(__file__).resolve().parent
_DEFAULT_FRONTEND_LIBRARIES = {'echarts': '5.6.0', 'leaflet': '1.9.4'}


def _expected_frontend_libraries() -> dict[str, str]:
    pkg = ROOT / 'jjkingcode/web/frontend/package.json'
    if not pkg.is_file():
        return dict(_DEFAULT_FRONTEND_LIBRARIES)
    deps = json.loads(pkg.read_text(encoding='utf-8')).get('dependencies', {})
    versions = {}
    for name, fallback in _DEFAULT_FRONTEND_LIBRARIES.items():
        raw = str(deps.get(name, '')).strip()
        versions[name] = raw.lstrip('^~') or fallback
    return versions


def require_workbench():
    dist = ROOT / 'jjkingcode/web/dist'
    hint = '请先执行 npm --prefix jjkingcode/web/frontend run build，再构建 Python 发行包。'
    required = ['index.html', 'build-info.json', '.vite/manifest.json',
                'licenses/ECharts-LICENSE.txt', 'licenses/ECharts-NOTICE.txt', 'licenses/Leaflet-LICENSE.txt']
    for name in required:
        if not (dist / name).is_file():
            raise RuntimeError(f'工作台构建产物缺失：{name}。{hint}')
    value = json.loads((dist / 'build-info.json').read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema_version') != 1 or value.get('frontend') != 'react':
        raise RuntimeError('工作台构建元数据无效。' + hint)
    fingerprint = value.get('protocol_sha256')
    if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
        raise RuntimeError('工作台缺少有效的协议指纹。' + hint)
    generated = ROOT / 'jjkingcode/web/frontend/src/generated'
    if generated.is_dir():
        digest = hashlib.sha256()
        for path in sorted(generated.iterdir()):
            if path.suffix in {'.json', '.ts'}:
                digest.update(path.name.encode('utf-8') + b'\0' + path.read_text(encoding='utf-8').encode('utf-8') + b'\0')
        if digest.hexdigest() != fingerprint:
            raise RuntimeError('工作台与当前生成协议不匹配。' + hint)
    for name, version in _expected_frontend_libraries().items():
        library = value.get('libraries', {}).get(name, {})
        files = library.get('files', [])
        if library.get('version') != version or not files or not any(path.endswith('.js') for path in files):
            raise RuntimeError(f'{name} 的构建版本或资源无效。{hint}')
        for path in files:
            target = dist / path
            if not target.resolve().is_relative_to(dist.resolve()) or not target.is_file():
                raise RuntimeError(f'{name} 构建资源缺失或越界。{hint}')
    index = (dist / 'index.html').read_text(encoding='utf-8')
    assets = re.findall(r'(?:src|href)="(/assets/[^\"]+)"', index)
    if not assets or any(not (dist / path.lstrip('/')).is_file() for path in assets):
        raise RuntimeError('工作台 HTML 引用了缺失的构建资源。' + hint)


class BuildWorkbench(build_py):
    def run(self):
        require_workbench()
        super().run()


setup(cmdclass={'build_py': BuildWorkbench})
