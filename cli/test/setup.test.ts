import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../src/util/exec.js', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/util/exec.js')>();
  return { ...actual, run: vi.fn() };
});
vi.mock('../src/util/pkg.js', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/util/pkg.js')>();
  return { ...actual, bundleManifest: () => ({ poolVersion: '1.3.39', bundles: {} }) };
});
vi.mock('../src/util/which.js', () => ({ findBin: vi.fn(async (name: string) => `/bin/${name}`) }));

import { init } from '../src/commands/init.js';
import { run } from '../src/util/exec.js';
import { captureStdout, fakeAdapter } from './helpers.js';

const STEPS = ['config check', 'plugin install', 'scheduled task', 'agy rules'];
const mockRun = vi.mocked(run);
let home: string;
let capture: ReturnType<typeof captureStdout>;

beforeEach(() => {
  home = mkdtempSync(path.join(tmpdir(), 'caddis-setup-'));
  vi.stubEnv('CADDIS_HOME', home);
  vi.stubEnv('CADDIS_PROJECTS_ROOT', '');
  mockRun.mockReset();
  mockRun.mockResolvedValue({ ok: true, code: 0, stdout: '', stderr: '' });
  capture = captureStdout();
});
afterEach(() => {
  capture.restore();
  vi.unstubAllEnvs();
  rmSync(home, { recursive: true, force: true });
});

const agy = () => fakeAdapter({ id: 'agy', name: 'agy', agentStatus: { installed: false } });
const rulesFile = () => path.join(home, '.gemini', 'GEMINI.md');

describe('setup', () => {
  it('--dry-run previews the task and the agy link, and writes nothing', async () => {
    vi.stubEnv('CADDIS_PROJECTS_ROOT', home);
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules\n');
    expect(await init({ adapters: [agy()], dryRun: true, yes: true })).toBe(0);
    expect(capture.output()).toContain('would link');
    expect(() => readFileSync(rulesFile())).toThrow();
    const task = mockRun.mock.calls.find(([, args]) => args.includes('install-task'));
    if (process.platform === 'win32') expect(task?.[1]).toContain('--dry-run');
  });

  it('--dry-run lists every step, also with no agent, and writes nothing', async () => {
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules\n');
    const none = fakeAdapter({ id: 'claude', detection: { present: false } });
    expect(await init({ adapters: [none], dryRun: true, yes: true })).toBe(0);
    for (const step of STEPS) expect(capture.output()).toContain(step);
    expect(() => readFileSync(rulesFile())).toThrow();
    expect(mockRun.mock.calls.every(([, args]) => !args.includes('install-task'))).toBe(true);
  });

  it('links the agy rules to ~/AGENTS.md, and a second run changes nothing', async () => {
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules\n');
    const adapter = agy();
    expect(await init({ adapters: [adapter], dryRun: false, yes: true })).toBe(0);
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules 2\n'); // a hardlink follows an in-place edit
    expect(readFileSync(rulesFile(), 'utf8')).toBe('rules 2\n');
    const current = fakeAdapter({ id: 'agy', agentStatus: { installed: true, version: '1.3.39' } });
    expect(await init({ adapters: [current], dryRun: false, yes: true })).toBe(0);
    expect(current.drive).not.toHaveBeenCalled();
  });

  it('warns when the agy rules are a separate copy, not the link', async () => {
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules\n');
    mkdirSync(path.dirname(rulesFile()), { recursive: true });
    writeFileSync(rulesFile(), 'rules\n');
    expect(await init({ adapters: [agy()], dryRun: false, yes: true })).toBe(0);
    expect(capture.output()).toContain('separate copy');
  });

  it('leaves a different agy rules file alone', async () => {
    writeFileSync(path.join(home, 'AGENTS.md'), 'rules\n');
    mkdirSync(path.dirname(rulesFile()), { recursive: true });
    writeFileSync(rulesFile(), 'mine\n');
    await init({ adapters: [agy()], dryRun: false, yes: true });
    expect(readFileSync(rulesFile(), 'utf8')).toBe('mine\n');
    expect(capture.output()).toContain('left alone');
  });

  it('stops before any install when the config file does not parse', async () => {
    mockRun.mockResolvedValue({ ok: false, code: 1, stdout: '', stderr: 'TOMLDecodeError: bad line 1' });
    const adapter = agy();
    expect(await init({ adapters: [adapter], dryRun: false, yes: true })).toBe(1);
    expect(adapter.drive).not.toHaveBeenCalled();
    expect(capture.output()).toContain('TOMLDecodeError');
  });

  it('installs the sync task with the projects root, on Windows only', async () => {
    vi.stubEnv('CADDIS_PROJECTS_ROOT', home);
    expect(await init({ adapters: [agy()], dryRun: false, yes: true })).toBe(0);
    const task = mockRun.mock.calls.find(([, args]) => args.includes('install-task'));
    if (process.platform === 'win32') {
      expect(path.isAbsolute(task?.[1][0] ?? '')).toBe(true);
      expect(task?.[1].slice(-2)).toEqual(['--root', home]);
    } else {
      expect(task).toBeUndefined();
      expect(capture.output()).toContain('Windows only');
    }
  });
});
