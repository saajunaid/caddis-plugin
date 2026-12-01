import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';

import { agyLoopMain, type AgyLoopDeps } from '../src/lanes/agyLoop.js';

const HOME = path.join('/fake', 'home');
const LAUNCHER = path.join(HOME, '.caddis', 'bin', 'caddis_run.py');

function deps(over: Partial<AgyLoopDeps> = {}): AgyLoopDeps & { err: string[] } {
  const err: string[] = [];
  return {
    home: HOME,
    platform: 'win32',
    exists: (p: string) => p === LAUNCHER,
    spawn: vi.fn(() => ({ status: 0 })),
    stderr: (s: string) => err.push(s),
    err,
    ...over,
  };
}

describe('agy-loop bin', () => {
  it('runs the loop script through the stable launcher with every argument', () => {
    const d = deps({ spawn: vi.fn(() => ({ status: 5 })) });
    expect(agyLoopMain(['--prompt', 'a b', '--check', 'npm test'], d)).toBe(5);
    expect(d.spawn).toHaveBeenCalledTimes(1);
    expect(d.spawn).toHaveBeenCalledWith('python', [LAUNCHER, 'caddis_agy_loop.py', '--prompt', 'a b', '--check', 'npm test']);
  });

  it('tries the next python when one is not installed', () => {
    const enoent = Object.assign(new Error('spawn python ENOENT'), { code: 'ENOENT' });
    const spawn = vi.fn()
      .mockReturnValueOnce({ status: null, error: enoent })
      .mockReturnValueOnce({ status: null, error: enoent })
      .mockReturnValueOnce({ status: 0 });
    const d = deps({ spawn });
    expect(agyLoopMain(['--dry-run'], d)).toBe(0);
    expect(spawn.mock.calls.map((c) => c[0])).toEqual(['python', 'python3', 'py']);
    expect(spawn.mock.calls[2]?.[1]?.slice(0, 2)).toEqual(['-3', LAUNCHER]);
  });

  it('prefers python3 on POSIX', () => {
    const d = deps({ platform: 'linux' });
    agyLoopMain([], d);
    expect((d.spawn as ReturnType<typeof vi.fn>).mock.calls[0]?.[0]).toBe('python3');
  });

  it('exits 3 with a fix when no session has written the launcher yet', () => {
    const d = deps({ exists: () => false });
    expect(agyLoopMain(['--prompt', 'x'], d)).toBe(3);
    expect(d.spawn).not.toHaveBeenCalled();
    expect(d.err.join('')).toMatch(/caddis_run\.py/);
  });

  it('exits 3 when no python is found', () => {
    const enoent = Object.assign(new Error('ENOENT'), { code: 'ENOENT' });
    const d = deps({ spawn: vi.fn(() => ({ status: null, error: enoent })) });
    expect(agyLoopMain([], d)).toBe(3);
    expect(d.err.join('')).toMatch(/python/i);
  });

  it('a killed child is a failure, not a pass', () => {
    const d = deps({ spawn: vi.fn(() => ({ status: null, signal: 'SIGTERM' })) });
    expect(agyLoopMain([], d)).toBe(1);
  });
});
