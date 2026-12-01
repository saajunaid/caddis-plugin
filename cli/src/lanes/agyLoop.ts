/**
 * `agy-loop [args...]`: the edit-only agy loop (`scripts/caddis_agy_loop.py`), on PATH through `npm i -g @caddis/cli`.
 *
 * It runs `python <home>/.caddis/bin/caddis_run.py caddis_agy_loop.py <args>`. That launcher, which every caddis
 * session start keeps fresh, finds the INSTALLED plugin, so this bin never names a plugin version or a user path.
 * Every argument and the exit code pass through unchanged.
 */
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';

import { caddisHome } from '../util/sessions.js';

export interface SpawnOutcome {
  status: number | null;
  signal?: string | null;
  error?: Error;
}

export interface AgyLoopDeps {
  home?: string;
  platform?: NodeJS.Platform;
  exists?: (p: string) => boolean;
  spawn?: (cmd: string, args: string[]) => SpawnOutcome;
  stderr?: (s: string) => void;
}

const SCRIPT = 'caddis_agy_loop.py';
const EXIT_NOT_RUN = 3; // the shared caddis exit scale: could not run

function defaultSpawn(cmd: string, args: string[]): SpawnOutcome {
  // stdio inherited: the loop prints its rounds live. No shell: the arguments reach Python unchanged.
  const r = spawnSync(cmd, args, { stdio: 'inherit', windowsHide: false });
  return { status: r.status, signal: r.signal, error: r.error };
}

export function agyLoopMain(args: string[], deps: AgyLoopDeps = {}): number {
  const home = deps.home ?? caddisHome();
  const exists = deps.exists ?? existsSync;
  const spawn = deps.spawn ?? defaultSpawn;
  const stderr = deps.stderr ?? ((s: string) => process.stderr.write(s));
  const platform = deps.platform ?? process.platform;

  const launcher = path.join(home, '.caddis', 'bin', 'caddis_run.py');
  if (!exists(launcher)) {
    stderr(
      `agy-loop: ${launcher} was not found. A Claude Code or agy session start with the caddis plugin writes it: ` +
        'start one session once, or run `caddis update`.\n',
    );
    return EXIT_NOT_RUN;
  }
  const pythons: Array<[string, string[]]> =
    platform === 'win32'
      ? [['python', []], ['python3', []], ['py', ['-3']]]
      : [['python3', []], ['python', []]];
  for (const [cmd, pre] of pythons) {
    const r = spawn(cmd, [...pre, launcher, SCRIPT, ...args]);
    if (r.error && (r.error as NodeJS.ErrnoException).code === 'ENOENT') continue;
    if (r.error) {
      stderr(`agy-loop: could not start ${cmd}: ${r.error.message}\n`);
      return EXIT_NOT_RUN;
    }
    return r.status ?? 1; // killed by a signal: a failure, never a pass
  }
  stderr('agy-loop: python was not found on PATH (tried ' + pythons.map(([c]) => c).join(', ') + ').\n');
  return EXIT_NOT_RUN;
}
