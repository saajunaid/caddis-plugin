import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createActions, MAX_ACTIONS_PER_MINUTE } from '../../src/hub/actions.js';
import { auditPath } from '../../src/hub/paths.js';
import { CONFIRM_WITHIN_MS } from '../../src/hub/prod.js';
import { hostOf, send, startServer } from './hubServer.js';
import type { SpawnFn } from '../../src/hub/spawn.js';
import type { HubState } from '../../src/hub/state.js';

// The PROD button. `gh` is always the fake below: no test here can reach GitHub.
const SHA = 'a'.repeat(40);
const OTHER = 'b'.repeat(40);
const RUN = 4711;
const FAKE = 'not-real';
const AT = `repos/acme/shop/actions/runs/${RUN}`;
const NEWEST = 'repos/acme/shop/actions/workflows/9/runs?branch=main&event=push&per_page=1';
const COMPLETED = 'repos/acme/shop/actions/workflows/9/runs?branch=main&event=push&status=completed&per_page=15';
const COMPARE = `repos/acme/shop/compare/${OTHER}...${SHA}`;
const commit = (sha: string, message: string) => ({ sha, commit: { message } });
const diff = (over: object = {}) => ({
  status: 'ahead', total_commits: 2, files: [{ filename: 'src/app.ts' }],
  commits: [commit('c'.repeat(40), 'fix: old one\n\nbody'), commit(SHA, 'feat: new basket (#12)')], ...over,
});
const done = (name: string, conclusion = 'success') => ({ name, status: 'completed', conclusion });
const GATE = { name: 'ci / approve_prod', status: 'waiting', conclusion: null };

let home: string;
let t: number;
let api: Record<string, unknown>;
let calls: { args: string[]; env?: Record<string, string | undefined> }[];
const spawn: SpawnFn = async (_cmd, args, opts) => {
  calls.push({ args, env: opts.env });
  const reply = (ok: boolean, stdout: string, stderr = '') => ({ ok, code: ok ? 0 : 1, stdout, stderr, timedOut: false });
  if (args[0] === 'auth') return reply(true, `${FAKE}\n`);
  const post = args.includes('POST');
  const p = args.find((a) => a.startsWith('repos/') || a === 'user')!;
  const body = api[post ? `POST ${p}` : p];
  if (body === undefined) return reply(false, '', `gh: Not Found (HTTP 404) ${p}`);
  return reply(true, JSON.stringify(body));
};
const posts = () => calls.filter((c) => c.args.includes('POST'));
const audit = (): Record<string, unknown>[] =>
  existsSync(auditPath(home)) ? readFileSync(auditPath(home), 'utf8').trim().split('\n').map((l) => JSON.parse(l)) : [];

const state = {
  repos: [{ path: '/srv/demo/shop', name: 'shop', repo_id: 'acme__shop', github: { path: '/srv/demo/shop', repo: 'acme/shop', account: 'demo-owner' } }],
  inbox: { items: [{ id: 'p', kind: 'prod', repo: 'acme/shop', title: 'x', run_id: RUN, head_sha: SHA }], errors: [] },
} as unknown as HubState;
/** Signed in since this hub started, unless a test says otherwise. */
const actions = () => {
  const a = createActions({ home, getState: () => state, now: () => t, spawn });
  return { submit: (body: unknown, fresh = true) => a.submit(body, fresh) };
};
const check = { action: 'check_prod', repo: 'acme/shop', run_id: RUN };
const approve = { action: 'approve_prod', repo: 'acme/shop', run_id: RUN, head_sha: SHA };

beforeEach(() => {
  vi.stubEnv('CADDIS_HUB_HOME', '');
  home = mkdtempSync(path.join(tmpdir(), 'caddis-hub-'));
  t = Date.parse('2026-12-25T10:00:00Z');
  calls = [];
  api = {
    user: { login: 'demo-owner' },
    [AT]: { id: RUN, run_number: 88, workflow_id: 9, status: 'waiting', conclusion: null, event: 'push', head_branch: 'main', head_sha: SHA, html_url: 'https://github.com/acme/shop/actions/runs/4711', display_title: 'feat: new basket (#12)' },
    [`${AT}/pending_deployments`]: [{ environment: { id: 31, name: 'production' }, current_user_can_approve: true }],
    [`${AT}/jobs?per_page=100`]: { total_count: 4, jobs: [done('ci / lint_and_test'), done('ci / frontend_checks', 'skipped'), done('ci / deploy_uat'), GATE] },
    [NEWEST]: { workflow_runs: [{ id: RUN }] },
    'repos/acme/shop/commits/main': { sha: SHA },
    [COMPLETED]: { workflow_runs: [{ id: 30, head_sha: SHA }, { id: 20, head_sha: OTHER }] },
    // Run 30 was approved, but its deploy failed: PROD still has run 20.
    'repos/acme/shop/actions/runs/30/jobs?per_page=100': { jobs: [done('ci / approve_prod'), done('ci / deploy_prod', 'failure')] },
    'repos/acme/shop/actions/runs/20/jobs?per_page=100': { jobs: [done('ci / approve_prod'), done('ci / deploy_prod')] },
    [COMPARE]: diff(),
    [`POST ${AT}/pending_deployments`]: [],
  };
});
afterEach(() => {
  vi.unstubAllEnvs();
  rmSync(home, { recursive: true, force: true });
});

describe('PROD button: check, then approve', () => {
  it('the check shows the run, commits, UAT and checks, and posts nothing', async () => {
    const r = await actions().submit(check);
    expect(r.status).toBe(202);
    expect((r.body.request as { release: unknown }).release).toEqual({
      run_id: RUN,
      head_sha: SHA,
      facts: ['Title: feat: new basket (#12)', 'UAT: passed', 'Checks: 2 passed, 1 skipped (ci / frontend_checks)'],
      commits: ['aaaaaaaa feat: new basket (#12)', 'cccccccc fix: old one'],
    });
    expect(posts()).toEqual([]);
    expect(audit()).toMatchObject([{ action: 'check_prod', repo: 'acme__shop', what: 'run 4711', result: 'checked' }]);
  });

  it('the approval repeats the run and SHA, posts once with the repo account, and is in the audit file', async () => {
    const a = actions();
    await a.submit(check);
    const r = await a.submit(approve);
    expect(r.status).toBe(202);
    expect(posts()).toHaveLength(1);
    expect(posts()[0]!.args).toEqual([
      'api', '--method', 'POST', `${AT}/pending_deployments`, '-F', 'environment_ids[]=31', '-f', 'state=approved',
      '-f', 'comment=Approved by demo-owner in the caddis hub, after a second confirmation.',
    ]);
    expect(Object.entries(posts()[0]!.env ?? {})).toEqual([['GH_TOKEN', FAKE]]);
    expect(audit().slice(1)).toMatchObject([
      { action: 'approve_prod', what: `run 4711 at ${SHA}`, result: 'requested' },
      { action: 'approve_prod', what: `run 4711 at ${SHA}`, result: 'done' },
    ]);
    // The confirmation is used up: a second approval needs a new check.
    expect((await a.submit(approve)).status).toBe(409);
    expect(posts()).toHaveLength(1);
  });

  it.each([
    ['no check first', approve, false, 0],
    ['another SHA than the check', { ...approve, head_sha: OTHER }, true, 0],
    ['no SHA', { ...approve, head_sha: undefined }, true, 0],
    ['a check that is too old', approve, true, CONFIRM_WITHIN_MS + 1],
  ])('refuses an approval with %s', async (_name, body, checkFirst, wait) => {
    const a = actions();
    if (checkFirst) await a.submit(check);
    t += wait;
    const r = await a.submit(body);
    expect(r).toMatchObject({ status: 409, body: { error: 'refused', reason: expect.stringContaining('Check the run first') } });
    expect(posts()).toEqual([]);
  });

  it.each([
    ['another repo', { ...check, repo: 'acme/docs' }],
    ['another run', { ...check, run_id: 1 }],
    ['a parent folder as repo', { ...check, repo: 'acme/..' }],
    ['a path in the repo', { ...check, repo: 'acme/shop/../docs' }],
  ])('refuses %s: only a run of the inbox list', async (_name, body) => {
    const r = await actions().submit(body);
    expect(r).toMatchObject({ status: 409, body: { reason: expect.stringContaining('not in the inbox list') } });
    expect(calls).toEqual([]);
    expect(audit()).toMatchObject([{ result: 'refused' }]);
  });

  const jobs = (...list: unknown[]) => ({ [`${AT}/jobs?per_page=100`]: { total_count: list.length, jobs: list } });
  const run = (over: object) => ({ [AT]: { id: RUN, workflow_id: 9, status: 'waiting', event: 'push', head_branch: 'main', head_sha: SHA, ...over } });
  const REFUSALS: [string, () => Record<string, unknown>, string][] = [
    ['the run no longer waits', () => run({ status: 'completed', conclusion: 'cancelled' }), 'cancelled'],
    ['it is not a push run', () => run({ event: 'workflow_dispatch' }), 'not a push run on main'],
    ['it runs on another branch', () => run({ head_branch: 'fix' }), 'not a push run on main'],
    ['a newer run exists', () => ({ [NEWEST]: { workflow_runs: [{ id: 4712 }] } }), 'run 4712 is newer'],
    ['no run on main is found', () => ({ [NEWEST]: { workflow_runs: [] } }), 'newest run on main is not known'],
    ['main moved', () => ({ 'repos/acme/shop/commits/main': { sha: OTHER } }), 'main moved'],
    ['nothing is pending', () => ({ [`${AT}/pending_deployments`]: [] }), 'nothing waits for an approval'],
    ['this account cannot approve', () => ({ [`${AT}/pending_deployments`]: [{ environment: { id: 31, name: 'production' }, current_user_can_approve: false }] }), 'cannot approve'],
    ['two environments wait', () => ({ [`${AT}/pending_deployments`]: [31, 32].map((id) => ({ environment: { id, name: `e${id}` }, current_user_can_approve: true })) }), 'more than one environment'],
    ['an earlier job failed', () => jobs(done('ci / lint_and_test', 'failure'), GATE), 'ci / lint_and_test is failure'],
    ['an earlier job still runs', () => jobs({ name: 'ci / deploy_uat', status: 'in_progress', conclusion: null }, GATE), 'ci / deploy_uat is in_progress'],
    ['another job waits too', () => jobs({ name: 'ci / migrate', status: 'waiting', conclusion: null }, GATE), 'ci / migrate is waiting'],
    ['it does not wait at approve_prod', () => jobs(done('ci / lint_and_test'), done('ci / approve_prod')), 'does not wait at approve_prod'],
    ['two approve_prod jobs wait', () => jobs(GATE, GATE), 'more than once'],
    ['a job only has a similar name', () => jobs({ ...GATE, name: 'ci / not_approve_prod' }), 'does not wait at approve_prod'],
    ['not every job was read', () => ({ [`${AT}/jobs?per_page=100`]: { total_count: 150, jobs: [GATE] } }), 'not every job'],
    ['GitHub does not answer', () => ({ [NEWEST]: undefined }), 'HTTP 404'],
  ];
  it.each(REFUSALS)('refuses when %s, at the check', async (_name, over, reason) => {
    Object.assign(api, over());
    const r = await actions().submit(check);
    expect(r).toMatchObject({ status: 409, body: { error: 'refused', reason: expect.stringContaining(reason) } });
    expect(posts()).toEqual([]);
    expect(audit()).toMatchObject([{ action: 'check_prod', result: 'refused', reason: expect.stringContaining(reason) }]);
  });
  it.each(REFUSALS)('refuses when %s, between the check and the approval', async (_name, over, reason) => {
    const a = actions();
    expect((await a.submit(check)).status).toBe(202);
    Object.assign(api, over());
    const r = await a.submit(approve);
    expect(r).toMatchObject({ status: 409, body: { error: 'refused', reason: expect.stringContaining(reason) } });
    expect(posts()).toEqual([]);
    expect(audit().at(-1)).toMatchObject({ action: 'approve_prod', result: 'refused' });
  });

  it('a failed post says so and does not claim an approval', async () => {
    const a = actions();
    await a.submit(check);
    delete api[`POST ${AT}/pending_deployments`];
    const r = await a.submit(approve);
    expect(r).toMatchObject({ status: 502, body: { error: 'failed', reason: expect.stringContaining('Open the run') } });
    expect(audit().at(-1)).toMatchObject({ result: 'failed' });
  });

  it('no audit line, no approval', async () => {
    const a = actions();
    await a.submit(check);
    rmSync(auditPath(home));
    mkdirSync(auditPath(home)); // a folder in its place: the write fails
    expect(await a.submit(approve)).toMatchObject({ status: 409, body: { error: 'refused' } });
    expect(posts()).toEqual([]);
  }, 15_000);

  const release = async () => ((await actions().submit(check)).body.request as { release: { facts: string[]; commits: string[] | null } }).release;
  const NOT_KNOWN = 'Changed files: not known. Look for database and permission changes in the run.';

  it.each([
    ['no run on main', () => ({ [COMPLETED]: { workflow_runs: [] } })],
    ['no run that reached PROD', () => ({ [COMPLETED]: { workflow_runs: [{ id: 30, head_sha: SHA }] } })],
    ['a release that is not before this commit', () => ({ [COMPARE]: diff({ status: 'diverged' }) })],
    ['a failed compare', () => ({ [COMPARE]: undefined })],
  ])('%s: the commits and the changed files are not known, and the page says so', async (_name, over) => {
    Object.assign(api, over());
    const r = await release();
    expect(r.commits).toBeNull();
    expect(r.facts).toContain(NOT_KNOWN);
  });

  it('shows the 20 newest commits and how many more there are', async () => {
    api[COMPARE] = diff({ total_commits: 25, commits: Array.from({ length: 25 }, (_, i) => commit(String(i).padStart(40, '0'), `c${i}`)) });
    const { commits } = await release();
    expect(commits).toHaveLength(21);
    expect(commits![0]).toContain('c24');
    expect(commits!.at(-1)).toBe('and 5 more');
  });

  it('warns about database, permission and workflow changes, and only then', async () => {
    expect((await release()).facts.join()).not.toMatch(/change: |Changed files/);
    const files = ['db/procs/get_basket.sql', 'api/migrations/0007_basket.py', '.github/workflows/ci.yml', 'config/permissions.json', 'src/a.ts'];
    api[COMPARE] = diff({ files: [...files.map((filename) => ({ filename })), { filename: 'old.txt', previous_filename: 'db/old.sql' }] });
    expect((await release()).facts.slice(-2)).toEqual([
      'Database change: db/procs/get_basket.sql, api/migrations/0007_basket.py, db/old.sql',
      'Permission or workflow change: .github/workflows/ci.yml, config/permissions.json',
    ]);
  });

  it('says so when the file list is missing or cut at 300', async () => {
    api[COMPARE] = diff({ files: undefined });
    expect((await release()).facts).toContain(NOT_KNOWN);
    api[COMPARE] = diff({ files: Array.from({ length: 300 }, (_, i) => ({ filename: `src/${i}.ts` })) });
    expect((await release()).facts.at(-1)).toBe('Changed files: GitHub lists only the first 300. A database or permission change can be missing here.');
  });

  it('removes control and direction characters from the title and the commits', async () => {
    api[AT] = { ...(api[AT] as object), display_title: 'fix\u202e: x\u0007\u2066 y\u200b\nUAT: passed' };
    api[COMPARE] = diff({ commits: [commit(SHA, 'a\u202eb\u001b[31m')] });
    const r = await release();
    expect(r.facts[0]).toMatch(/^Title: fix/);
    expect([...r.facts, ...r.commits!].join('')).not.toMatch(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u);
  });

  it.each([
    ['objects', { repo: { toString: null, valueOf: null }, run_id: { toString: null }, head_sha: { valueOf: null } }],
    ['lists', { repo: ['acme/shop'], run_id: [RUN], head_sha: [SHA] }],
    ['nothing', { repo: null, run_id: null, head_sha: null }],
  ])('an odd body (%s) is a refusal with an audit line', async (_name, over) => {
    for (const body of [check, approve]) expect(await actions().submit({ ...body, ...over })).toMatchObject({ status: 409, body: { error: 'refused' } });
    expect(audit()).toMatchObject([{ action: 'check_prod', result: 'refused' }, { action: 'approve_prod', result: 'refused' }]);
    expect(calls).toEqual([]);
  });

  it('too many actions: a PROD click still gets an audit line', async () => {
    const a = actions();
    for (let i = 0; i < MAX_ACTIONS_PER_MINUTE; i++) await a.submit({ ...check, run_id: 1 });
    expect((await a.submit(approve)).status).toBe(429);
    expect(audit().at(-1)).toMatchObject({ action: 'approve_prod', repo: 'acme__shop', what: `run 4711 at ${SHA}`, result: 'refused' });
  }, 20_000);

  it('UAT is skipped or none when deploy_uat did not run', async () => {
    Object.assign(api, jobs(done('ci / deploy_uat', 'skipped'), GATE));
    expect((await actions().submit(check)).body).toMatchObject({ request: { release: { facts: expect.arrayContaining(['UAT: skipped']) } } });
    Object.assign(api, jobs(done('ci / lint_and_test'), GATE));
    expect((await actions().submit(check)).body).toMatchObject({ request: { release: { facts: expect.arrayContaining(['UAT: none for this run']) } } });
  });
});

describe('PROD button: only the signed-in page can approve', () => {
  const key = randomBytes(32).toString('hex');
  let synced = 0;
  const start = () =>
    startServer({
      port: 0, key, getState: () => state, versions: {}, actions: createActions({ home, getState: () => state, now: () => t, spawn }),
      sessionsFile: path.join(home, 'sessions.json'), onSync: async () => void (synced += 1),
    });
  type Srv = Awaited<ReturnType<typeof start>>;
  const at = (srv: Srv) => `http://${hostOf(srv.port)}`;
  /** What `caddis hub open` and the page do: a code, a login, and the headers of an action. */
  const open = async (srv: Srv): Promise<Record<string, string>> => {
    const { code } = JSON.parse((await send(srv.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body) as { code: string };
    const login = await send(srv.port, 'GET', `/login?code=${code}`);
    const cookie = login.headers['set-cookie']![0]!.split(';')[0]!;
    const tab = login.headers.location!.split('=')[1]!;
    const session = await send(srv.port, 'GET', '/api/session', { cookie, 'x-caddis-hub-tab': tab });
    const { csrf_token: csrf } = JSON.parse(session.body) as { csrf_token: string };
    return { origin: at(srv), cookie, 'x-csrf-token': csrf, 'x-caddis-hub-tab': tab, 'content-type': 'application/json' };
  };
  const post = async (srv: Srv, body: object, headers: Record<string, string>) => {
    const r = await send(srv.port, 'POST', '/api/actions', headers, JSON.stringify(body));
    return { status: r.status, reason: (JSON.parse(r.body) as { reason?: string }).reason };
  };
  beforeEach(() => {
    synced = 0;
  });

  it('refuses the key alone, a wrong Origin, no CSRF token and no tab token; an approval refreshes the list', async () => {
    const srv = await start();
    try {
      const all = await open(srv);
      const status = async (body: object, headers: Record<string, string>) => (await post(srv, body, headers)).status;
      const without = (name: string) => Object.fromEntries(Object.entries(all).filter(([k]) => k !== name));
      expect(await status(check, all)).toBe(202);
      expect(await status(approve, { 'x-caddis-hub-key': key, origin: at(srv), 'content-type': 'application/json' })).toBe(401);
      expect(await status(approve, { ...all, origin: 'http://evil.example' })).toBe(403);
      expect(await status(approve, without('origin'))).toBe(403);
      expect(await status(approve, without('x-csrf-token'))).toBe(403);
      expect(await status(approve, without('x-caddis-hub-tab'))).toBe(401);
      expect(posts()).toEqual([]);
      expect(synced).toBe(0);
      expect(await status(approve, all)).toBe(202);
      expect(posts()).toHaveLength(1);
      expect(synced).toBe(1);
    } finally {
      await srv.close();
    }
  });

  it('a login from before a restart cannot check or approve, also after the hub is opened again', async () => {
    // Another program can listen on the port while the hub is stopped, and the open page sends it the cookie and the
    // tab token. So a login that is older than this hub process never releases to PROD.
    const first = await start();
    const old = await open(first);
    expect((await post(first, check, old)).status).toBe(202);
    await first.close();
    const second = await start();
    try {
      // The old page name is refused. The login itself is refused too, also for a caller that knows the new name.
      expect((await post(second, check, { ...old, host: old.origin!.slice('http://'.length) })).status).toBe(403);
      const replay = { ...old, origin: at(second) };
      expect((await send(second.port, 'GET', '/api/state', replay)).status).toBe(200); // reading still works
      const refused = { status: 409, reason: expect.stringContaining('Run caddis hub open') };
      expect(await post(second, check, replay)).toEqual(refused);
      expect(await post(second, approve, replay)).toEqual(refused);
      const fresh = await open(second);
      for (const h of ['cookie', 'x-caddis-hub-tab', 'x-csrf-token']) expect(fresh[h]).not.toBe(old[h]);
      expect((await post(second, check, fresh)).status).toBe(202);
      expect(await post(second, approve, replay)).toEqual(refused);
      expect(posts()).toEqual([]);
      expect(audit().at(-1)).toMatchObject({ action: 'approve_prod', result: 'refused', reason: expect.stringContaining('restarted') });
      expect((await post(second, approve, fresh)).status).toBe(202);
    } finally {
      await second.close();
    }
  });

  it('with no word on the age of the login, PROD is refused', async () => {
    const a = createActions({ home, getState: () => state, now: () => t, spawn });
    expect((await a.submit(check)).status).toBe(409);
  });
});
