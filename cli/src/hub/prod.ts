/**
 * The PROD button. `check_prod` reads a run from GitHub and returns what the page shows. `approve_prod` repeats the run id
 * and head SHA of that check; the hub reads everything again and posts one approval. It approves only the newest push run
 * on main, at the head of main, that waits only at `approve_prod` with every earlier job green. No CLI command and no
 * script calls this: `/api/actions` needs the page's Origin, CSRF and a login made since this hub started.
 */
import type { ActionReply } from './actions.js';
import { findGh, list, rec, str } from './sources/github.js';
import type { SpawnFn } from './spawn.js';
import { repoIdFor, type HubState } from './state.js';

/** An approval must follow its check within this time. */
export const CONFIRM_WITHIN_MS = 10 * 60_000;
const COMMITS_SHOWN = 20;
const FILES_NOT_KNOWN = 'Changed files: not known. Look for database and permission changes in the run.';
/** What the page shows before the second confirmation. `commits`: newest first; null when not known. */
export type Release = { run_id: number; head_sha: string; facts: string[]; commits: string[] | null };
type Rec = Record<string, unknown>;
type Gh = (path: string, fields?: string[]) => Promise<unknown>;

const isJob = (j: Rec, name: string): boolean => str(j.name)?.split(' / ').pop() === name;
const isGate = (j: Rec): boolean => isJob(j, 'approve_prod') && j.status === 'waiting';

/** `gh api` with the account the hub uses for the repo, else the active account. */
async function openGh(spawn: SpawnFn, account: string | undefined): Promise<Gh> {
  const gh = (await findGh()) ?? 'gh';
  const call = async (args: string[], env?: Record<string, string>): Promise<string> => {
    const r = await spawn(gh, args, { timeoutMs: 20_000, env });
    if (!r.ok) throw new Error(r.timedOut ? 'GitHub did not answer in time' : r.stderr.trim().slice(0, 300) || 'gh failed');
    return r.stdout.trim();
  };
  const env = account ? { GH_TOKEN: await call(['auth', 'token', '-u', account]) } : undefined;
  return async (path, fields) =>
    JSON.parse((await call(['api', ...(fields ? ['--method', 'POST'] : []), path, ...(fields ?? [])], env)) || 'null');
}

/** Read the run now. Throws with every reason why it must not be approved. */
async function readRun(gh: Gh, base: string, runId: number) {
  const at = `${base}/actions/runs/${runId}`;
  const run = rec(await gh(at));
  if (run.status !== 'waiting') throw new Error(`the run does not wait any more (${String(run.conclusion ?? run.status)})`);
  const [pending, newest, main, page] = await Promise.all([
    gh(`${at}/pending_deployments`),
    gh(`${base}/actions/workflows/${Number(run.workflow_id)}/runs?branch=main&event=push&per_page=1`),
    gh(`${base}/commits/main`),
    gh(`${at}/jobs?per_page=100`),
  ]);
  const waits = list(pending);
  const jobs = list(rec(page).jobs);
  const newestId = list(rec(newest).workflow_runs)[0]?.id;
  const head = str(run.head_sha) ?? '';
  const done = jobs.filter((j) => !isGate(j));
  const bad = done.filter((j) => j.status !== 'completed' || (j.conclusion !== 'success' && j.conclusion !== 'skipped'));
  const wrong = [
    (run.event !== 'push' || run.head_branch !== 'main') && 'it is not a push run on main',
    newestId !== runId && (newestId ? `run ${String(newestId)} is newer` : 'the newest run on main is not known'),
    (!head || rec(main).sha !== head) && 'main moved to another commit',
    waits.length !== 1 && (waits.length ? 'more than one environment waits' : 'nothing waits for an approval'),
    waits.some((w) => w.current_user_can_approve !== true) && 'your GitHub account cannot approve it',
    rec(page).total_count !== jobs.length && 'not every job could be read',
    jobs.length - done.length !== 1 && 'it does not wait at approve_prod, or more than once',
    ...bad.map((j) => `job ${String(j.name)} is ${String(j.conclusion ?? j.status)}`),
  ].filter(Boolean);
  if (wrong.length) throw new Error(wrong.join('; '));
  return { at, workflow: Number(run.workflow_id), title: str(run.display_title) ?? `Run ${runId}`, head, done, env: rec(waits[0]?.environment) };
}

const isDatabase = (f: string): boolean => /\.sql$|(^|\/)(migrations?|alembic)\//i.test(f);
const isPermission = (f: string): boolean => /^\.github\/|(^|\/)codeowners$|permission|(^|\/)(rbac|roles?|grants?)\b/i.test(f);
const some = (names: string[], max: number): string[] =>
  names.length > max ? [...names.slice(0, max), `and ${names.length - max} more`] : names;

/** What this run adds to PROD: the commits, and a warning for a database, permission or workflow change. */
async function changes(gh: Gh, base: string, workflow: number, head: string): Promise<{ commits: string[] | null; warnings: string[] }> {
  const runs = await gh(`${base}/actions/workflows/${workflow}/runs?branch=main&event=push&status=completed&per_page=15`);
  for (const r of list(rec(runs).workflow_runs)) {
    // The `deploy_prod` job tells what reached PROD: an approved run can still fail to deploy.
    const jobs = list(rec(await gh(`${base}/actions/runs/${Number(r.id)}/jobs?per_page=100`)).jobs);
    if (!jobs.some((j) => isJob(j, 'deploy_prod') && j.conclusion === 'success')) continue;
    const diff = rec(await gh(`${base}/compare/${String(r.head_sha)}...${head}`));
    if (diff.status !== 'ahead' && diff.status !== 'identical') break;
    // GitHub sends at most 250 commits, the newest ones, and 300 files.
    const lines = list(diff.commits).map((c) => `${String(c.sha).slice(0, 8)} ${String(rec(c.commit).message).split('\n')[0]}`).reverse();
    const more = Number(diff.total_commits) - COMMITS_SHOWN;
    const commits = more > 0 ? [...lines.slice(0, COMMITS_SHOWN), `and ${more} more`] : lines;
    if (!Array.isArray(diff.files)) return { commits, warnings: [FILES_NOT_KNOWN] };
    const files = list(diff.files).flatMap((f) => [str(f.filename), str(f.previous_filename)]).filter((f) => f !== null);
    const [database, permission] = [files.filter(isDatabase), files.filter(isPermission)];
    const warnings = [
      database.length > 0 && `Database change: ${some(database, 5).join(', ')}`,
      permission.length > 0 && `Permission or workflow change: ${some(permission, 5).join(', ')}`,
      diff.files.length >= 300 && 'Changed files: GitHub lists only the first 300. A database or permission change can be missing here.',
    ].filter((w) => w !== false);
    return { commits, warnings };
  }
  return { commits: null, warnings: [FILES_NOT_KNOWN] };
}

/** Text from GitHub on one line, with no control or direction characters that could change how it reads. */
const clean = (v: string): string => v.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, ' ');
const short = (v: unknown, max: number): string => (typeof v === 'string' || typeof v === 'number' ? String(v).slice(0, max) : '?');

/** The start of an audit line for a PROD action. The body can hold anything. */
export function prodNote({ action, repo, run_id: runId, head_sha: sha }: Rec): Rec {
  const what = `run ${short(runId, 20)}${action === 'approve_prod' ? ` at ${short(sha, 40)}` : ''}`;
  return { request_id: null, repo: typeof repo === 'string' ? repoIdFor(repo).slice(0, 120) : null, pr: null, action, what };
}

export function createProd(
  getState: () => HubState | Promise<HubState>,
  now: () => number,
  spawn: SpawnFn,
  /** Writes one audit line. It rejects when the line is not written. */
  audit: (entry: Rec) => Promise<void>,
): (raw: Rec, fresh: boolean) => Promise<ActionReply> {
  /** The last check shown to the owner. One approval uses it up. */
  let shown = { key: '', at: 0 };

  return async (raw, fresh) => {
    const { repo, run_id: runId, head_sha: sha } = raw;
    const approve = raw.action === 'approve_prod';
    const note = (result: string, reason: string | null = null): Promise<void> => audit({ ...prodNote(raw), result, reason });
    let posted = false;
    try {
      if (!fresh) throw new Error('the hub restarted after this page signed in. Run caddis hub open, then approve in the page it opens');
      if (typeof repo !== 'string' || typeof runId !== 'number') throw new Error('the request names no run');
      const state = await getState();
      const listed = state.inbox?.items.some((i) => i.kind === 'prod' && i.repo === repo && i.run_id === runId);
      if (!listed || !/^[\w-]+\/(?!\.{1,2}$)[\w.-]+$/.test(repo)) throw new Error('this run is not in the inbox list');
      const confirmed = typeof sha === 'string' && shown.key === `${repo} ${runId} ${sha}` && now() - shown.at <= CONFIRM_WITHIN_MS;
      if (approve && !confirmed) throw new Error('Check the run first, then confirm the same run and commit');
      shown.key = '';
      const gh = await openGh(spawn, state.repos.find((r) => r.github?.repo?.toLowerCase() === repo.toLowerCase())?.github?.account);
      const login = approve ? str(rec(await gh('user')).login) : null;
      const { at, workflow, title, head, done, env } = await readRun(gh, `repos/${repo}`, runId);
      if (approve && head !== sha) throw new Error('the run has another commit than the one you confirmed');
      const request = { id: `prod-${runId}`, created_at: new Date(now()).toISOString() };
      if (!approve) {
        const uat = { success: 'passed', skipped: 'skipped' }[String(done.find((j) => isJob(j, 'deploy_uat'))?.conclusion)];
        const skipped = done.filter((j) => j.conclusion === 'skipped').map((j) => j.name);
        const checks = `${done.length - skipped.length} passed${skipped.length ? `, ${skipped.length} skipped (${skipped.join(', ')})` : ''}`;
        const unknown = { commits: null, warnings: [FILES_NOT_KNOWN] };
        const { commits, warnings } = await changes(gh, `repos/${repo}`, workflow, head).catch(() => unknown);
        const facts = [`Title: ${title}`, `UAT: ${uat ?? 'none for this run'}`, `Checks: ${checks}`, ...warnings].map(clean);
        await note('checked');
        shown = { key: `${repo} ${runId} ${head}`, at: now() };
        const release: Release = { run_id: runId, head_sha: head, facts, commits: commits?.map(clean) ?? null };
        return { status: 202, body: { schema: 1, request: { ...request, release } } };
      }
      await note('requested'); // The audit line comes first: with no line there is no approval.
      posted = true;
      const comment = `Approved by ${login ?? 'the owner'} in the caddis hub, after a second confirmation.`;
      await gh(`${at}/pending_deployments`, ['-F', `environment_ids[]=${Number(env.id)}`, '-f', 'state=approved', '-f', `comment=${comment}`]);
      await note('done').catch(() => undefined);
      return { status: 202, body: { schema: 1, request } };
    } catch (e) {
      const why = clean(e instanceof Error ? e.message : String(e));
      const reason = posted ? `GitHub did not confirm the approval: ${why}. Open the run to see its state.` : `Not approved: ${why}.`;
      const error = posted ? 'failed' : 'refused';
      await note(error, reason).catch(() => undefined);
      return { status: posted ? 502 : 409, body: { schema: 1, error, reason } };
    }
  };
}
