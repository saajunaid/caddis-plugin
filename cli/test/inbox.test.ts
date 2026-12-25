import { afterEach, describe, expect, it, vi } from 'vitest';
import * as exec from '../src/util/exec.js';
import { inbox } from '../src/commands/inbox.js';
import { captureStdout } from './helpers.js';


const python = vi.hoisted(() => ({ found: true }));
vi.mock('../src/hub/sources/collector.js', () => ({
  resolvePython: async () => (python.found ? { cmd: 'python', pre: [] } : null),
  defaultScriptPath: () => '/scripts/caddis_hub_collect.py',
}));

afterEach(() => {
  python.found = true;
  vi.restoreAllMocks();
});

describe('caddis inbox', () => {
  it('runs caddis_inbox.py beside the collector and prints its list', async () => {
    const run = vi.spyOn(exec, 'run').mockResolvedValue({ ok: true, code: 0, stdout: 'Waits for you: 0', stderr: '' });
    const out = captureStdout();
    expect(await inbox()).toBe(0);
    expect(run.mock.calls[0]?.[1][0]).toMatch(/[\\/]scripts[\\/]caddis_inbox\.py$/);
    expect(out.output()).toContain('Waits for you: 0');
  });

  it('exits 1 when there is no python', async () => {
    python.found = false;
    vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
    expect(await inbox()).toBe(1);
  });

  it('exits 1 and says why when the script fails', async () => {
    vi.spyOn(exec, 'run').mockResolvedValue({ ok: false, code: 1, stdout: '', stderr: 'no script' });
    const err = vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
    expect(await inbox()).toBe(1);
    expect(String(err.mock.calls[0]?.[0])).toContain('no script');
  });
});
