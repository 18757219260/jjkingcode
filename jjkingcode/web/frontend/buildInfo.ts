import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

function text(relative: string): string {
  return readFileSync(fileURLToPath(new URL(relative, import.meta.url)), 'utf8');
}
function version(name: string): string {
  return (JSON.parse(text(`./node_modules/${name}/package.json`)) as { version: string }).version;
}

/** Publish only versions actually present in JS chunks, not installed-but-unused packages. */
export function buildInfo(): Plugin {
  return {
    name: 'jjkingcode-build-info',
    apply: 'build',
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((item) => item.type === 'chunk');
      const styles = Object.values(bundle).filter((item) => item.fileName.endsWith('.css')).map((item) => item.fileName);
      const libraries = Object.fromEntries(['echarts', 'leaflet'].map((name) => {
        const files = chunks.filter((chunk) => Object.keys(chunk.modules).some((id) => id.replaceAll('\\', '/').includes(`/node_modules/${name}/`))).map((chunk) => chunk.fileName);
        return [name, { version: version(name), files: files.length ? [...files, ...styles] : [] }];
      }));
      this.emitFile({ type: 'asset', fileName: 'build-info.json', source: JSON.stringify({ schema_version: 1, frontend: 'react', libraries }, null, 2) });
      for (const [target, source] of [
        ['licenses/ECharts-LICENSE.txt', '../static/vendor/LICENSE.echarts-5.6.0.txt'],
        ['licenses/ECharts-NOTICE.txt', '../static/vendor/NOTICE.echarts-5.6.0.txt'],
        ['licenses/Leaflet-LICENSE.txt', '../static/vendor/leaflet-1.9.4/LICENSE.txt'],
      ]) this.emitFile({ type: 'asset', fileName: target, source: text(source) });
    },
  };
}
