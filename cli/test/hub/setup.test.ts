import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentAdapter, AgentId, DriveResult } from '../../src/agents/types.js';
import type { AgentReport, DriftState, Report } from '../../src/commands/report.js';
import { readRegistry, resetHubCache } from '../../src/hub/config.js';
import { auditPath } from '../../src/hub/paths.js';
import { createSetup, freshPath, PYTHON_SETUP, readTools, type Setup, type SetupOptions } from '../../src/hub/setup.js';
import { run as realRun, type RunOptions, type RunResult } from '../../src/util/exec.js';

const win = process.platform === 'win32';
const entriesOf = (value: string): string[] => value.split(path.delimiter);
const said = (stdout: string, code = 0): RunResult => ({ ok: code === 0, code, stdout, stderr: '' });
const P = (...parts: string[]): string => parts.join(path.delimiter);

type Call = { cmd: string; args: string[]; opts?: RunOptions };
let calls: Call[];
/** What the PATH question answers: PowerShell sends it as base64. */
const pathAnswer = (value: string): RunResult => said(Buffer.from(value, 'utf8').toString('base64') + '\r\n');
/** Answers of the fake programs, by name. A missing one is "not there". */
let programs: Record<string, RunResult>;
const run = async (cmd: string, args: string[], opts?: RunOptions): Promise<RunResult> => {
  calls.push({ cmd, args, opts });
  return programs[cmd] ?? { ok: false, code: null, stdout: '', stderr: '', failure: 'ENOENT' };
};

const drive = vi.fn<(id: AgentId, action: string, dryRun: boolean) => Promise<DriveResult>>();
const adapter = (id: AgentId): AgentAdapter =>
  ({ id, name: 'Agent ' + id, supported: true, drive: (action: string, o: { dryRun: boolean }) => drive(id, action, o.dryRun) }) as unknown as AgentAdapter;
const adapters = [adapter('claude'), adapter('agy')];
let states: Partial<Record<AgentId, DriftState>>;
let extras: DriftState | undefined;
const gather = vi.fn(async (list: AgentAdapter[]): Promise<Report> => ({
  cliVersion: '1.0.0',
  poolVersion: '1.0.0',
  agents: list.map((a): AgentReport => {
    const drift = states[a.id] ?? 'absent';
    return { adapter: a, detection: { present: drift !== 'absent' }, status: { installed: drift === 'current', version: drift === 'current' ? '1.0.0' : undefined }, drift, extrasDrift: extras };
  }),
}));

let home: string;
let env: Record<string, string | undefined>;
let t: number;
const make = (more: Partial<SetupOptions> = {}): Setup =>
  createSetup({ home, userHome: home, run, env, adapters, gather, now: () => t, platform: 'win32', ownerRepo: () => true, ...more });
const auditLines = (): Record<string, unknown>[] =>
  existsSync(auditPath(home)) ? readFileSync(auditPath(home), 'utf8').trim().split('\n').map((l) => JSON.parse(l) as Record<string, unknown>) : [];
const settled = async (s: Setup): Promise<void> => {
  await vi.waitFor(async () => expect((await s.view()).running).toBeNull());
};

beforeEach(() => {
  vi.stubEnv('CADDIS_HUB_HOME', '');
  resetHubCache();
  home = mkdtempSync(path.join(os.tmpdir(), 'caddis-setup-'));
  calls = [];
  programs = {};
  states = {};
  extras = undefined;
  env = { PATH: P('a', 'b') };
  t = 1_000_000;
  gather.mockClear();
  drive.mockReset().mockResolvedValue({ ok: true, skipped: false, steps: [] });
});
afterEach(() => {
  vi.unstubAllEnvs();
  rmSync(home, { recursive: true, force: true });
});

describe('the tools on this machine', () => {
  const python = async (answer: RunResult) => {
    programs.python = answer;
    return (await readTools(run, 'x')).find((tool) => tool.id === 'python');
  };
  it('a real Python is found with its version', async () => {
    expect(await python(said('Python 3.13.17'))).toEqual({ id: 'python', found: true, version: '3.13.17' });
  });
  it('the Microsoft Store stub is not a Python', async () => {
    expect(await python(said('', 9009))).toEqual({ id: 'python', found: false, version: null });
    expect(await python(said(''))).toEqual({ id: 'python', found: false, version: null });
  });
  it('git and the GitHub tool are read from the same path', async () => {
    programs.git = said('git version 2.45.1.windows.1');
    programs.gh = said('gh version 2.96.0 (2026-07-02)\nhttps://github.com/cli/cli');
    const tools = await readTools(run, 'only-this');
    expect(tools.map((x) => x.version)).toEqual([null, '2.45.1', '2.96.0']);
    expect(calls.every((c) => c.opts?.env?.PATH === 'only-this')).toBe(true);
  });
  it.runIf(win)('real programs: only the given PATH counts, whatever the name of the variable is', async () => {
    writeFileSync(path.join(home, 'git.cmd'), '@echo git version 9.9.9');
    const system = path.join(process.env.SystemRoot ?? 'C:\\Windows', 'System32');
    const tools = await readTools(realRun, P(home, system));
    expect(tools.map((x) => [x.id, x.version])).toEqual([['python', null], ['git', '9.9.9'], ['gh', null]]);
    expect(entriesOf(await freshPath(realRun, 'only-here'))).toContain('only-here');
  });
  it('the Python inside the app is never the answer', async () => {
    env = { CADDIS_APP: '1', CADDIS_APP_PATH: 'user-path', PATH: P('payload-python', 'payload-node', 'user-path') };
    await make().view();
    expect(calls.find((c) => c.cmd === 'python')?.opts?.env?.PATH).toBe('user-path');
  });
});

describe('view', () => {
  it('has one row for each agent', async () => {
    states = { claude: 'current', agy: 'missing' };
    const v = await make().view();
    expect(v).toMatchObject({ schema: 1, app: false, running: null, last: null, repos: [] });
    expect(v.agents).toEqual([
      { id: 'claude', name: 'Agent claude', present: true, version: '1.0.0', state: 'current' },
      { id: 'agy', name: 'Agent agy', present: true, version: null, state: 'missing' },
    ]);
  });
  it('two reads in 30 seconds ask the agents one time', async () => {
    const s = make();
    await Promise.all([s.view(), s.view()]);
    t += 29_000;
    await s.view();
    expect(gather).toHaveBeenCalledTimes(1);
    t += 2_000;
    await s.view();
    expect(gather).toHaveBeenCalledTimes(2);
  });
  it('"Check again" uses the new PATH of Windows, so a new agent is found with no restart', async () => {
    const ask = async (cmd: string, args: string[], opts?: RunOptions) => (/powershell/i.test(cmd) ? pathAnswer(P('b', 'new-agent', 'Jürgen')) : run(cmd, args, opts));
    const s = make({ run: ask });
    expect((await s.view()).agents[0]?.present).toBe(false);
    gather.mockImplementationOnce(async (list) => {
      if (env.PATH?.includes('new-agent')) states = { claude: 'missing' };
      return gather(list);
    });
    expect((await s.view(true)).agents[0]?.present).toBe(true);
    expect(env.PATH).toBe(P('b', 'new-agent', 'Jürgen', 'a')); // nothing of the old PATH is lost
  });
  it('in the app the bundled programs stay in front, but not for the tools', async () => {
    env = { CADDIS_APP: '1', CADDIS_APP_PATH: 'old', PATH: P('x', 'old') };
    const node = path.join('app', 'payload', 'node', 'node.exe');
    const ask = async (cmd: string, args: string[], opts?: RunOptions) => (/powershell/i.test(cmd) ? pathAnswer('new') : run(cmd, args, opts));
    await make({ run: ask, execPath: node }).view(true);
    expect(env.PATH).toBe(P(path.join('app', 'payload', 'python'), path.join('app', 'payload', 'node'), 'new', 'old'));
    expect(calls.find((c) => c.cmd === 'python')?.opts?.env?.PATH).toBe(P('new', 'old'));
  });
  it('two clicks on "Check again" start one look', async () => {
    const s = make();
    await Promise.all([s.view(true), s.view(true)]);
    expect(gather).toHaveBeenCalledTimes(1);
  });
  it('a look that began before the end of an install is not the answer', async () => {
    states = { claude: 'missing' };
    let end!: (r: DriveResult) => void;
    drive.mockImplementation(() => new Promise((resolve) => (end = resolve)));
    const s = make();
    await s.install({ agent: 'claude' });
    const old = await gather(adapters);
    let give!: (r: Report) => void;
    gather.mockImplementationOnce(() => new Promise((resolve) => (give = resolve)));
    const look = s.view(true);
    await vi.waitFor(() => expect(give).toBeDefined());
    end({ ok: true, skipped: false, steps: [] });
    await new Promise((r) => setTimeout(r, 10));
    states = { claude: 'current' };
    give(old);
    expect(await look).toMatchObject({ running: null, last: { ok: true }, agents: [{ state: 'current' }, {}] });
  });
  it('a PowerShell that fails keeps the PATH', async () => {
    expect(await freshPath(run, P('a', 'b'), 'win32')).toBe(P('a', 'b'));
    expect(calls).toHaveLength(1);
    expect(await freshPath(run, 'a', 'linux')).toBe('a');
    expect(calls).toHaveLength(1);
  });
  it('freshPath keeps the current PATH when stdout is not valid base64 or decodes to empty text', async () => {
    const keep = `a${path.delimiter}${path.delimiter}b`;
    for (const bad of ['not valid base64!', 'abc', '====', 'YWJj!', '', '   \r\n', pathAnswer('').stdout, pathAnswer('   ').stdout, pathAnswer(';').stdout]) {
      const badRun = async () => said(bad);
      expect(await freshPath(badRun, keep, 'win32'), JSON.stringify(bad)).toBe(keep);
    }
  });
  it.runIf(win)('freshPath with the real run function holds System32 or the PowerShell folder', async () => {
    const out = await freshPath(realRun, '');
    const norm = (p: string): string => path.normalize(p).replace(/[\\/]+$/, '').toLowerCase();
    const system32 = norm(path.join(process.env.SystemRoot ?? 'C:\\Windows', 'System32'));
    const items = entriesOf(out).map(norm);
    expect(items.some((p) => p === system32 || p.endsWith('\\system32') || p.includes('powershell'))).toBe(true);
  });
});

describe('project folders', () => {
  let root: string;
  const repo = (...parts: string[]): string => {
    const dir = path.join(root, ...parts);
    mkdirSync(path.join(dir, '.git'), { recursive: true });
    return dir;
  };
  const here = (more: Partial<SetupOptions> = {}): Setup => make({ platform: process.platform, ...more });
  beforeEach(() => {
    root = path.join(home, 'work');
    mkdirSync(root);
  });

  it('finds repos at most 2 levels down, sorted, and looks in no link or node_modules', async () => {
    const b = repo('b');
    const a = repo('group', 'a');
    const inner = repo('b', 'inner'); // a folder of projects can be a repo itself
    repo('one', 'two', 'three');
    repo('node_modules', 'pkg');
    mkdirSync(path.join(home, 'else', 'far', '.git'), { recursive: true });
    symlinkSync(path.join(home, 'else'), path.join(root, 'link'), 'junction');
    expect(await here().scan(root)).toEqual({ status: 200, body: { schema: 1, root, repos: [b, inner, a] } });
  });
  it('a folder that is a repo itself is the answer', async () => {
    const r = repo('solo');
    expect((await here().scan(r)).body).toEqual({ schema: 1, root: r, repos: [r] });
  });
  it('gives 200 repos at most', async () => {
    for (let i = 0; i < 205; i++) repo('r' + i);
    expect(((await here().scan(root)).body as { repos: string[] }).repos).toHaveLength(200);
  });
  it('a folder that is no repo of the owner is not in the list', async () => {
    repo('tmp');
    const s = make({ platform: process.platform, ownerRepo: () => false });
    expect(((await s.scan(root)).body as { repos: string[] }).repos).toEqual([]);
  });
  const BAD = ['\\\\server\\share', '//server/share', '\\/server\\share', '/\\server/share', '\\\\?\\C:\\x', '\\\\.\\C:\\x', 'relative', '..\\x', '', 'a\0b', win ? 'C:relative' : 'C:\\x', win ? '\\x' : './x'];
  it('refuses a network, device or relative path before it reads the disk', async () => {
    const ownerRepo = vi.fn(() => true);
    const s = make({ platform: process.platform, ownerRepo });
    for (const bad of BAD) {
      expect(await s.scan(bad), bad).toEqual({ status: 400, body: { schema: 1, error: 'bad_path' } });
      expect(s.addRepos({ paths: [bad] }), bad).toEqual({ status: 400, body: { schema: 1, error: 'bad_path' } });
    }
    expect(ownerRepo).not.toHaveBeenCalled();
  });
  it('a file or a folder that is not there is refused', async () => {
    writeFileSync(path.join(root, 'f.txt'), 'x');
    expect((await here().scan(path.join(root, 'f.txt'))).status).toBe(400);
    expect((await here().scan(path.join(root, 'gone'))).status).toBe(400);
  });
  it('with no folder it takes the first usual place that has a repo', async () => {
    expect((await here().scan(null)).body).toEqual({ schema: 1, root: null, repos: [] });
    mkdirSync(path.join(home, 'source', 'repos'), { recursive: true });
    mkdirSync(path.join(home, 'Projects', 'shop', '.git'), { recursive: true });
    mkdirSync(path.join(home, 'Documents', 'late', '.git'), { recursive: true });
    const projects = path.join(home, 'Projects');
    expect((await here().scan(null)).body).toEqual({ schema: 1, root: projects, repos: [path.join(projects, 'shop')] });
  });
  it('adds the chosen folders, all or none', async () => {
    const a = repo('a');
    const b = repo('b');
    const s = make({ platform: process.platform, ownerRepo: (p) => p !== b });
    expect(s.addRepos({ paths: [a, b] }).status).toBe(400);
    expect(readRegistry(home).value.repos).toEqual([]);
    expect(s.addRepos({ paths: [a] })).toEqual({ status: 200, body: { schema: 1, repos: [a] } });
    expect((await s.view()).repos).toEqual([a]);
  });
  it('refuses a folder that is no git project', () => {
    mkdirSync(path.join(root, 'plain'));
    expect(here().addRepos({ paths: [path.join(root, 'plain')] })).toEqual({ status: 400, body: { schema: 1, error: 'not_a_project' } });
  });
  it('refuses a wrong body and more than 50 folders', () => {
    const a = repo('a');
    for (const bad of [null, [], {}, { paths: a }, { paths: [] }, { paths: [1] }, { paths: [a], extra: 1 }, { paths: Array(51).fill(a) }]) {
      expect(here().addRepos(bad).status, JSON.stringify(bad)).toBe(400);
    }
    expect(here().addRepos({ paths: Array(50).fill(a) }).status).toBe(200);
  });
});

describe('install the plugin', () => {
  it('drives only the chosen agent: install when missing, update when old', async () => {
    states = { claude: 'missing', agy: 'stale' };
    const s = make();
    expect((await s.install({ agent: 'claude' })).status).toBe(202);
    await settled(s);
    expect((await s.install({ agent: 'agy' })).status).toBe(202);
    await settled(s);
    expect(drive.mock.calls).toEqual([['claude', 'install', false], ['agy', 'update', false]]);
    expect((await s.view()).last).toEqual({ what: 'agy', ok: true, text: '' });
    expect(auditLines().map((l) => [l.action, l.what, l.result])).toEqual([
      ['setup_install', 'claude: install', 'started'],
      ['setup_install', 'agy: update', 'started'],
    ]);
  });
  it('asks the agents again after an install', async () => {
    states = { claude: 'missing' };
    const s = make();
    await s.view();
    await s.install({ agent: 'claude' });
    states = { claude: 'current' };
    await settled(s);
    expect((await s.view()).agents[0]?.state).toBe('current');
  });
  it('does nothing for any other state', async () => {
    const s = make();
    for (const state of ['current', 'ahead', 'absent', 'unknown', 'unsupported'] as DriftState[]) {
      states = { claude: state };
      expect(await s.install({ agent: 'claude' }), state).toEqual({ status: 409, body: { schema: 1, error: 'nothing_to_do', state } });
    }
    states = { claude: 'stale' };
    extras = 'ahead'; // an update would put an older extras plugin over a newer one
    expect((await s.install({ agent: 'claude' })).status).toBe(409);
    expect(drive).not.toHaveBeenCalled();
    expect(auditLines()).toEqual([]);
    expect((await s.view()).running).toBeNull();
  });
  it('refuses a wrong body', async () => {
    states = { claude: 'missing' };
    for (const bad of [null, [], {}, { agent: 'x' }, { agent: 'claude', extra: 1 }, { agent: ['claude'] }, { agent: 'toString' }]) {
      expect((await make().install(bad)).status, JSON.stringify(bad)).toBe(400);
    }
    expect(gather).not.toHaveBeenCalled();
  });
  it('a second click while one runs is busy', async () => {
    states = { claude: 'missing', agy: 'missing' };
    let end!: (r: DriveResult) => void;
    drive.mockImplementation(() => new Promise((resolve) => (end = resolve)));
    const s = make();
    const [one, two] = await Promise.all([s.install({ agent: 'claude' }), s.install({ agent: 'agy' })]);
    expect([one.status, two.status]).toEqual([202, 409]);
    expect(two.body).toEqual({ schema: 1, error: 'busy' });
    expect((await s.view()).running).toBe('claude');
    expect((await s.installPython()).status).toBe(409);
    end({ ok: true, skipped: false, steps: [] });
    await settled(s);
    expect(drive).toHaveBeenCalledTimes(1);
  });
  it('says what went wrong, and cuts a long text', async () => {
    states = { claude: 'missing' };
    const s = make();
    drive.mockResolvedValue({ ok: false, skipped: false, message: 'It failed', steps: [{ command: 'refresh', ok: false, code: 1, output: 'old index' }, { command: 'c', ok: false, code: 1, output: 'first\nno network' }] });
    await s.install({ agent: 'claude' });
    await settled(s);
    expect((await s.view()).last).toEqual({ what: 'claude', ok: false, text: 'It failed: no network' });
    drive.mockResolvedValue({
      ok: false,
      skipped: false,
      message: 'It failed',
      steps: [
        { command: 'a', ok: false, code: 1, output: 'first\nreal reason' },
        { command: 'b', ok: false, code: 1, output: '   \r\n\t  ' },
      ],
    });
    await s.install({ agent: 'claude' });
    await settled(s);
    expect((await s.view()).last).toEqual({ what: 'claude', ok: false, text: 'It failed: real reason' });
    drive.mockRejectedValue(new Error('x'.repeat(900)));
    await s.install({ agent: 'claude' });
    await settled(s);
    expect((await s.view()).last?.text).toHaveLength(600);
  });
  it.runIf(win)('a look gives an added folder in the spelling of the list', async () => {
    const root = path.join(home, 'Spelling');
    mkdirSync(path.join(root, 'shop', '.git'), { recursive: true });
    const s = createSetup({ home, ownerRepo: () => true });
    expect(s.addRepos({ paths: [path.join(root, 'shop')] }).status).toBe(200);
    expect((await s.scan(root.toLowerCase())).body).toMatchObject({ repos: [path.join(root, 'shop')] });
  });
  it('looks again after a refused install, because the page had an old state, and starts no program for it', async () => {
    states = { claude: 'current', agy: 'missing' };
    programs.python = said('Python 3.13.17');
    const s = make();
    await s.view();
    expect(gather).toHaveBeenCalledTimes(1);
    expect((await s.install({ agent: 'unknown-agent' })).status).toBe(400);
    expect((await s.install({ agent: 'claude' })).status).toBe(409);
    expect((await s.installPython()).status).toBe(409);
    expect(drive).not.toHaveBeenCalled();
    const before = gather.mock.calls.length;
    await s.view();
    expect(gather).toHaveBeenCalledTimes(before + 1);
    await s.view();
    expect(gather).toHaveBeenCalledTimes(before + 1);
  });
  it('starts nothing when the audit line cannot be written', async () => {
    states = { claude: 'missing' };
    mkdirSync(auditPath(home), { recursive: true }); // a folder in the place of the file
    const s = make();
    expect((await s.install({ agent: 'claude' })).status).toBe(500);
    expect(drive).not.toHaveBeenCalled();
    expect((await s.view()).running).toBeNull();
  });
});

describe('install Python', () => {
  const file = Buffer.from('the setup file');
  const sha256 = createHash('sha256').update(file).digest('hex');
  let setupFile: string | undefined;
  /** An installer that ends with this code. null: it did not start. */
  const runner = (code: number | null) => async (cmd: string, args: string[], opts?: RunOptions): Promise<RunResult> => {
    if (!/python-.*\.exe$/.test(cmd)) return run(cmd, args, opts);
    calls.push({ cmd, args, opts });
    setupFile = cmd;
    expect(readFileSync(cmd)).toEqual(file);
    if (code === 0) programs.python = said('Python 3.13.17');
    return code === null ? { ok: false, code, stdout: '', stderr: '', failure: 'blocked' } : said('', code);
  };
  const installers = (): Call[] => calls.filter((c) => /python-.*\.exe$/.test(c.cmd));
  beforeEach(() => {
    setupFile = undefined;
  });

  it('the file comes from python.org and has a fixed check sum', () => {
    expect(PYTHON_SETUP.url).toBe('https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe');
    expect(PYTHON_SETUP.sha256).toBe('5da012101ba2e17113a9a1cd901e9ce1441086f2b7ecb5de06ec94163899a190');
  });
  it('a file with another check sum starts nothing', async () => {
    const s = make({ run: runner(0), download: async () => file });
    expect((await s.installPython()).status).toBe(202);
    await settled(s);
    expect(installers()).toEqual([]);
    expect((await s.view()).last).toMatchObject({ what: 'python', ok: false });
  });
  it('the right file runs for this user only, and is removed after it', async () => {
    const s = make({ run: runner(0), download: async () => file, python: { url: 'https://example.test/python-1.exe', sha256 } });
    expect((await s.installPython()).status).toBe(202);
    await settled(s);
    expect(installers()[0]?.args).toEqual(['/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=0', 'Include_test=0']);
    expect(existsSync(path.dirname(setupFile!))).toBe(false);
    expect((await s.view()).last).toEqual({ what: 'python', ok: true, text: '' });
    expect((await s.view()).tools[0]?.found).toBe(true);
    expect(auditLines()).toHaveLength(1);
    expect((await s.installPython()).body).toEqual({ schema: 1, error: 'already_there' });
  });
  it('an end that asks for a restart is good, and a setup that does not start is told', async () => {
    const python = { url: 'https://example.test/python-1.exe', sha256 };
    for (const [code, last] of [[3010, { what: 'python', ok: true, text: '' }], [null, { what: 'python', ok: false, text: 'The Python setup did not run: blocked' }]] as const) {
      const s = make({ run: runner(code), download: async () => file, python });
      await s.installPython();
      await settled(s);
      expect((await s.view()).last).toEqual(last);
    }
  });
  it('a setup that fails, and a download that fails, are told', async () => {
    const python = { url: 'https://example.test/python-1.exe', sha256 };
    const s = make({ run: runner(1603), download: async () => file, python });
    await s.installPython();
    await settled(s);
    expect((await s.view()).last).toEqual({ what: 'python', ok: false, text: 'The Python setup ended with code 1603.' });
    const off = make({ run: runner(0), download: async () => Promise.reject(new Error('no network')), python });
    await off.installPython();
    await settled(off);
    expect((await off.view()).last).toEqual({ what: 'python', ok: false, text: 'The download from python.org failed: no network' });
  });
  it('is for Windows only', async () => {
    expect((await make({ platform: 'linux' }).installPython()).body).toEqual({ schema: 1, error: 'not_supported' });
  });
});
