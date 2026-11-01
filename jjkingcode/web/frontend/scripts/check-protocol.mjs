import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const root = fileURLToPath(new URL('../../../../', import.meta.url));
const local = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const python = process.env.JJKINGCODE_PYTHON || (existsSync(local) ? local : 'python3');
const result = spawnSync(python, ['-m', 'jjkingcode.web.export_protocol', '--check'], {
  cwd: root, stdio: 'inherit', env: { ...process.env, PYTHON_DOTENV_DISABLED: '1' },
});
if (result.error) {
  console.error('Cannot check the Python-owned protocol. Set JJKINGCODE_PYTHON to the project interpreter.');
  process.exit(1);
}
process.exit(result.status ?? 1);
