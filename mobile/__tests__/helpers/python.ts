import { spawnSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';

export function resolvePythonExecutable(repoRoot: string): string {
  const candidates = [
    process.env.VENV_PY,
    path.join(os.homedir(), '.local', 'share', 'ally-companion', 'venv', 'bin', 'python'),
    path.join(os.homedir(), '.local', 'share', 'ally-companion', 'venv', 'Scripts', 'python.exe'),
    'python3',
    'python',
  ].filter((item): item is string => Boolean(item && item.trim()));

  for (const bin of candidates) {
    if (bin.includes(path.sep) && !fs.existsSync(bin)) {
      continue;
    }
    const probe = spawnSync(
      bin,
      ['-c', 'import cryptography, ally_companion; print("OK")'],
      {
        env: {
          ...process.env,
          PYTHONDONTWRITEBYTECODE: '1',
          PYTHONPATH: path.join(repoRoot, 'src'),
        },
        encoding: 'utf8',
        timeout: 8000,
      },
    );
    if (probe.status === 0 && (probe.stdout ?? '').includes('OK')) {
      return bin;
    }
  }
  throw new Error('Could not locate a Python >=3.10 interpreter with cryptography installed.');
}
