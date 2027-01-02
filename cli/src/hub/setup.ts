/**
 * The first page (`#/setup`): what is on this machine, one-click installs, and the project folders.
 *
 * A web page starts programs here, so nothing of a request reaches a command: an agent is an id of the fixed adapter
 * list, and Python is one fixed file with a fixed check sum. One install runs at a time. Each start is in the audit
 * file before it runs.
 */
import { createHash } from 'node:crypto';
import { statSync } from 'node:fs';
import { mkdtemp, readdir, rm, stat, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { selectAdapters } from '../agents/index.js';
import type { AgentAdapter, AgentId, DriveResult } from '../agents/types.js';
import { actionable, gather as gatherAll, type DriftState, type Report } from '../commands/report.js';
import { run as runProgram, type RunOptions, type RunResult } from '../util/exec.js';
import { appendLine } from './append.js';
import { utcSeconds } from './actions.js';
import { addRepos, isOwnerRepo, normalizeRepoPath, readRegistry, repoKey } from './config.js';
import { auditPath } from './paths.js';

/** The normal Python of python.org. The value was measured on the file of 29 Dec 2026 (29,941,280 bytes). */
export const PYTHON_SETUP = {
  url: 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe',
  sha256: '5da012101ba2e17113a9a1cd901e9ce1441086f2b7ecb5de06ec94163899a190',
};
/** For this user only, with no window and no administrator. */
const PYTHON_ARGS = ['/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=0', 'Include_test=0'];
/** Windows Installer: done, but it wants a restart of the machine. */
const DONE_RESTART = 3010;
const INSTALL_LIMIT_MS = 15 * 60_000;
const DOWNLOAD_LIMIT_MS = 5 * 60_000;

const VIEW_LIFE_MS = 30_000;
const MAX_TEXT = 600;
export const MAX_REPOS = 200;
/** The body limit is 16 KB, so the page sends its folders in parts. */
export const MAX_PATHS = 50;
/** Folders that one look reads at most, so a whole drive cannot keep the hub busy. */
const MAX_FOLDERS = 5_000;
const SKIPPED = new Set(['.git', 'node_modules']);
const USUAL_PLACES = [['source', 'repos'], ['Projects'], ['Documents', 'GitHub'], ['Documents']];

export interface SetupTool {
  id: 'python' | 'git' | 'gh';
  found: boolean;
  version: string | null;
}
export interface SetupAgent {
  id: AgentId;
  name: string;
  present: boolean;
  /** The caddis version in this agent, not the version of the agent. */
  version: string | null;
  state: DriftState;
}
export interface SetupView {
  schema: 1;
  /** The hub runs from the Windows app. */
  app: boolean;
  agents: SetupAgent[];
  tools: SetupTool[];
  repos: string[];
  /** The install that runs now: an agent id or "python". */
  running: string | null;
  /** How the last install ended. */
  last: { what: string; ok: boolean; text: string } | null;
}
export interface SetupReply {
  status: number;
  body: unknown;
}
type Run = (cmd: string, args: string[], opts?: RunOptions) => Promise<RunResult>;
/** Everything but `home` is for tests. */
export interface SetupOptions {
  home?: string;
  userHome?: string;
  run?: Run;
  env?: Record<string, string | undefined>;
  execPath?: string;
  platform?: NodeJS.Platform;
  now?: () => number;
  adapters?: AgentAdapter[];
  gather?: (adapters: AgentAdapter[]) => Promise<Report>;
  ownerRepo?: (p: string) => boolean;
  download?: (url: string) => Promise<Buffer>;
  python?: typeof PYTHON_SETUP;
}
export interface Setup {
  /** `fresh`: read the PATH of Windows again first, so a program installed a moment ago is found. */
  view(fresh?: boolean): Promise<SetupView>;
  /** The repos in a folder. null: look in the usual places. */
  scan(root: string | null): Promise<SetupReply>;
  addRepos(body: unknown): SetupReply;
  install(body: unknown): Promise<SetupReply>;
  installPython(): Promise<SetupReply>;
}

const refuse = (status: number, error: string, more: Record<string, unknown> = {}): SetupReply => ({ status, body: { schema: 1, error, ...more } });
const entries = (value: string): string[] => value.split(path.delimiter).filter(Boolean);
const joinPath = (...lists: string[][]): string => [...new Set(lists.flat())].join(path.delimiter);

/** Exactly the one key, or undefined. */
function only(body: unknown, key: string): unknown {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return undefined;
  const keys = Object.keys(body);
  return keys.length === 1 && keys[0] === key ? (body as Record<string, unknown>)[key] : undefined;
}

const BASE64_RE = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;

/**
 * The PATH of Windows as it is now, for the machine and the user. A running program keeps the PATH of its start.
 * Entries that only `current` has stay, at the end.
 */
export async function freshPath(run: Run, current: string, platform: NodeJS.Platform = process.platform): Promise<string> {
  if (platform !== 'win32') return current;
  // Base64, because PowerShell writes text in the code page of the console, and that breaks a name like `Jürgen`.
  const both = "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')";
  const script = `[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(${both}))`;
  const answer = await run('powershell', ['-NoProfile', '-NonInteractive', '-Command', script], { timeout: 20_000 });
  const raw = answer.ok ? answer.stdout.trim() : '';
  if (!raw || !BASE64_RE.test(raw)) return current;
  const decoded = Buffer.from(raw, 'base64').toString('utf8');
  if (decoded.includes('\uFFFD') || decoded.includes('\0') || !decoded.replace(/;/g, '').trim()) return current;
  const fresh = entries(decoded);
  return fresh.length > 0 ? joinPath(fresh, entries(current)) : current;
}

/** The Microsoft Store puts a false `python` on a clean Windows. It prints no version, so it is "not found". */
export async function readTools(run: Run, searchPath: string): Promise<SetupTool[]> {
  const read = async (id: SetupTool['id'], says: RegExp): Promise<SetupTool> => {
    const answer = await run(id, ['--version'], { timeout: 10_000, env: { PATH: searchPath } });
    const version = answer.ok ? (says.exec(answer.stdout)?.[1] ?? null) : null;
    return { id, found: version !== null, version };
  };
  return Promise.all([read('python', /^Python (\d+(?:\.\d+)+)/), read('git', /^git version (\d+(?:\.\d+){1,2})/), read('gh', /^gh version (\d+(?:\.\d+)+)/)]);
}

/**
 * A full path on a drive of this machine, or null. A path like \\server\share is refused before any read, because
 * Windows would send the sign-in of the user to that server.
 */
function localPath(value: unknown, platform: NodeJS.Platform): string | null {
  if (typeof value !== 'string' || value.length > 1_000 || value.includes('\0')) return null;
  const ok = platform === 'win32' ? /^[A-Za-z]:[\\/]/.test(value) : value.startsWith('/') && !/^\/[\\/]/.test(value);
  return ok ? path.resolve(value) : null;
}

const isFolder = (p: string): boolean => {
  try {
    return statSync(p).isDirectory();
  } catch {
    return false;
  }
};

/** The repos in `root` and at most 2 levels down. It goes through no link. */
async function findRepos(root: string, ownerRepo: (p: string) => boolean): Promise<string[]> {
  const found: string[] = [];
  let level = [root];
  let read = 0;
  for (let depth = 0; depth <= 2; depth++) {
    const next: string[] = [];
    for (const dir of level) {
      if (found.length >= MAX_REPOS || ++read > MAX_FOLDERS) return found.sort();
      const items = await readdir(dir, { withFileTypes: true }).catch(() => []);
      // A worktree has a file ".git", not a folder: it belongs to a repo that is somewhere else.
      if (items.some((i) => i.name === '.git' && i.isDirectory()) && ownerRepo(dir)) found.push(dir);
      // It looks in a repo too: a folder that holds all projects can have a ".git" itself.
      if (depth < 2) for (const i of items) if (i.isDirectory() && !SKIPPED.has(i.name)) next.push(path.join(dir, i.name));
    }
    level = next;
  }
  return found.sort();
}

async function fetchFile(url: string): Promise<Buffer> {
  const answer = await fetch(url, { signal: AbortSignal.timeout(DOWNLOAD_LIMIT_MS) });
  if (!answer.ok) throw new Error(`the server answered ${answer.status}`);
  return Buffer.from(await answer.arrayBuffer());
}

const message = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** One line for the page: what the adapter says, and the last line of the step that failed. */
function resultText(result: DriveResult): string {
  // The last one: an adapter goes on after a marketplace refresh that failed.
  const failed = result.ok ? undefined : result.steps.filter((s) => !s.ok && s.output?.trim()).at(-1);
  return [result.message, failed?.output?.trim().split(/\r?\n/).at(-1)].filter(Boolean).join(': ');
}

export function createSetup(opts: SetupOptions = {}): Setup {
  const { home, userHome = os.homedir(), run = runProgram, env = process.env, execPath = process.execPath } = opts;
  const { platform = process.platform, now = Date.now, adapters = selectAdapters(), gather = gatherAll } = opts;
  const { ownerRepo = (p: string) => isOwnerRepo(p), download = fetchFile, python = PYTHON_SETUP } = opts;
  const app = env.CADDIS_APP === '1';
  /** The PATH of the user, without the Node and the Python of the app: the coding agents do not see those. */
  let userPath = (app ? env.CADDIS_APP_PATH : undefined) ?? env.PATH ?? '';

  type Found = Pick<SetupView, 'agents' | 'tools'>;
  let cache: { at: number; found: Promise<Found>; fresh: boolean; open: boolean } | null = null;
  let running: string | null = null;
  /** Counts the installs that ended. */
  let ended = 0;
  let last: SetupView['last'] = null;

  async function readPath(): Promise<void> {
    userPath = await freshPath(run, userPath, platform);
    const node = path.dirname(execPath);
    const bundled = app ? [path.join(path.dirname(node), 'python'), node] : [];
    // The adapters look for their programs in the PATH of this process.
    env.PATH = joinPath(bundled, entries(userPath));
  }

  async function look(fresh: boolean): Promise<Found> {
    if (fresh) await readPath();
    const [report, tools] = await Promise.all([gather(adapters), readTools(run, userPath)]);
    const agents = report.agents.map((a) => ({
      id: a.adapter.id,
      name: a.adapter.name,
      present: a.detection.present,
      version: a.status.version ?? null,
      state: a.drift,
    }));
    return { agents, tools };
  }

  function found(fresh: boolean): Promise<Found> {
    // While an install runs, the page asks each 2 seconds: the old answer is good enough until the end.
    if (cache && !fresh && (running || now() - cache.at < VIEW_LIFE_MS)) return cache.found;
    // Two clicks on "Check again" start one look.
    if (cache?.open && cache.fresh) return cache.found;
    const mine = { at: now(), found: look(fresh), fresh, open: true };
    cache = mine;
    mine.found.then(
      () => (mine.open = false),
      () => {
        if (cache === mine) cache = null;
      },
    );
    return mine.found;
  }

  /** Write the audit line, answer 202, and let the work go on. `running` is set by the caller. */
  async function start(what: string, action: string, note: string, work: () => Promise<{ ok: boolean; text: string }>): Promise<SetupReply> {
    const line = { v: 1, at: utcSeconds(now()), request_id: null, repo: null, pr: null, action, what: note, result: 'started', reason: null };
    try {
      await appendLine(auditPath(home), JSON.stringify(line));
    } catch {
      return refuse(500, 'write_failed');
    }
    last = null;
    void work()
      .catch((e: unknown) => ({ ok: false, text: message(e) }))
      .then((end) => {
        last = { what, ok: end.ok, text: end.text.slice(0, MAX_TEXT) };
        cache = null;
        running = null;
        ended++;
      });
    return { status: 202, body: { schema: 1, running: what } };
  }

  /** One install at a time. The place is taken before the first wait, so two clicks cannot both pass. */
  async function alone(what: string, begin: () => Promise<SetupReply>): Promise<SetupReply> {
    if (running) return refuse(409, 'busy');
    running = what;
    let started = false;
    try {
      const reply = await begin();
      started = reply.status === 202;
      return reply;
    } finally {
      if (!started) {
        running = null;
        cache = null; // the page showed a button that has nothing to do
      }
    }
  }

  async function setUpPython(): Promise<{ ok: boolean; text: string }> {
    let file: Buffer;
    try {
      file = await download(python.url);
    } catch (e) {
      return { ok: false, text: `The download from python.org failed: ${message(e)}` };
    }
    if (createHash('sha256').update(file).digest('hex') !== python.sha256) {
      return { ok: false, text: 'The file from python.org is not the expected one. Nothing was installed.' };
    }
    // A new empty folder: a setup program loads libraries that lie beside it.
    const dir = await mkdtemp(path.join(os.tmpdir(), 'caddis-python-'));
    try {
      const exe = path.join(dir, path.basename(python.url));
      await writeFile(exe, file);
      const end = await run(exe, PYTHON_ARGS, { timeout: INSTALL_LIMIT_MS });
      if (!end.ok && end.code !== DONE_RESTART) {
        return { ok: false, text: end.code === null ? `The Python setup did not run: ${end.failure ?? ''}` : `The Python setup ended with code ${end.code}.` };
      }
    } finally {
      await rm(dir, { recursive: true, force: true }).catch(() => undefined);
    }
    await readPath();
    return { ok: true, text: '' };
  }

  /** A folder that is added already, in the spelling of the list: Windows ignores small and capital letters. */
  function known(repos: string[]): string[] {
    const spelling = new Map(readRegistry(home).value.repos.map((r) => [repoKey(r.path), r.path]));
    return repos.map((p) => spelling.get(repoKey(normalizeRepoPath(p))) ?? p);
  }

  async function view(fresh = false): Promise<SetupView> {
    const before = ended;
    const { agents, tools } = await found(fresh);
    // An install ended during this look: its answer can be from before the end.
    if (before !== ended) return view();
    const repos = readRegistry(home).value.repos.map((r) => r.path).filter(ownerRepo);
    return { schema: 1, app, agents, tools, repos, running, last };
  }

  return {
    view,

    async scan(root) {
      if (root === null) {
        for (const place of USUAL_PLACES) {
          const dir = path.join(userHome, ...place);
          const repos = await findRepos(dir, ownerRepo);
          if (repos.length > 0) return { status: 200, body: { schema: 1, root: dir, repos: known(repos) } };
        }
        return { status: 200, body: { schema: 1, root: null, repos: [] } };
      }
      const dir = localPath(root, platform);
      if (!dir) return refuse(400, 'bad_path');
      const isDir = await stat(dir).then((s) => s.isDirectory(), () => false);
      if (!isDir) return refuse(400, 'not_a_folder');
      return { status: 200, body: { schema: 1, root: dir, repos: known(await findRepos(dir, ownerRepo)) } };
    },

    addRepos(body) {
      const paths = only(body, 'paths');
      if (!Array.isArray(paths) || paths.length === 0 || paths.length > MAX_PATHS) return refuse(400, 'bad_request');
      const local = paths.map((p) => localPath(p, platform));
      // All paths first, then the disk.
      if (!local.every((p) => p !== null)) return refuse(400, 'bad_path');
      if (!local.every((p) => ownerRepo(p) && isFolder(path.join(p, '.git')))) return refuse(400, 'not_a_project');
      try {
        const added = addRepos(local, home);
        if (added.error) return refuse(500, 'write_failed');
        return { status: 200, body: { schema: 1, repos: added.value.repos.map((r) => r.path).filter(ownerRepo) } };
      } catch {
        return refuse(500, 'write_failed');
      }
    },

    async install(body) {
      const id = only(body, 'agent');
      const adapter = adapters.find((a) => a.id === id);
      if (!adapter) return refuse(400, 'bad_request');
      return alone(adapter.id, async () => {
        const report = await gather([adapter]);
        const state = report.agents[0]?.drift ?? 'unknown';
        // `actionable` also refuses a downgrade of the extras plugin.
        if ((state !== 'missing' && state !== 'stale') || actionable(report).length === 0) return refuse(409, 'nothing_to_do', { state });
        const action = state === 'missing' ? 'install' : 'update';
        return start(adapter.id, 'setup_install', `${adapter.id}: ${action}`, async () => {
          const result = await adapter.drive(action, { dryRun: false });
          return { ok: result.ok && !result.skipped, text: resultText(result) };
        });
      });
    },

    async installPython() {
      if (platform !== 'win32') return refuse(409, 'not_supported');
      return alone('python', async () => {
        await readPath();
        const tools = await readTools(run, userPath);
        if (tools.some((x) => x.id === 'python' && x.found)) return refuse(409, 'already_there');
        return start('python', 'setup_python', path.basename(python.url), setUpPython);
      });
    },
  };
}
