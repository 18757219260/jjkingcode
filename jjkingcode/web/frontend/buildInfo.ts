import { readFileSync, readdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

function text(relative: string): string {
  return readFileSync(fileURLToPath(new URL(relative, import.meta.url)), 'utf8');
}
function version(name: string): string {
  return (JSON.parse(text(`./node_modules/${name}/package.json`)) as { version: string }).version;
}

function protocolFingerprint(): string {
  // Same filename + NUL + UTF-8 content + NUL framing as export_protocol.py.
  const directory = new URL('./src/generated/', import.meta.url);
  const digest = createHash('sha256');
  for (const name of readdirSync(directory).filter((name) => /\.(json|ts)$/.test(name)).sort()) {
    const content = readFileSync(new URL(name, directory), 'utf8').replace(/\r\n?/g, '\n');
    digest.update(name).update('\0').update(content).update('\0');
  }
  return digest.digest('hex');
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
      this.emitFile({ type: 'asset', fileName: 'build-info.json', source: JSON.stringify({ schema_version: 1, frontend: 'react', protocol_sha256: protocolFingerprint(), libraries }, null, 2) });
      for (const [target, source] of [
        ['licenses/ECharts-LICENSE.txt', '../static/vendor/LICENSE.echarts-5.6.0.txt'],
        ['licenses/ECharts-NOTICE.txt', '../static/vendor/NOTICE.echarts-5.6.0.txt'],
        ['licenses/Leaflet-LICENSE.txt', '../static/vendor/leaflet-1.9.4/LICENSE.txt'],
      ]) this.emitFile({ type: 'asset', fileName: target, source: text(source) });
    },
  };
}
