/**
 * What an open chat works on, from `<repo>/.caddis/session-state/<session id>.live.json` (session_state.py writes it).
 * The file can hold private text, so only these fields leave the server. A link is refused.
 */
import { existsSync, lstatSync, readFileSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { repoKey } from './config.js';

export interface LiveWork {
  /** The name of the plan, or `branch.<name>`. */
  work: string | null;
  phase: string | null;
  goal: string | null;
  branch: string | null;
  updated_at: string | null;
}
export const MAX_LIVE_BYTES = 256 * 1024;
const MAX_GIT_BYTES = 4 * 1024;
const MAX_GOAL = 120;
const MAX_NAME = 200;

const text = (v: unknown, max = MAX_NAME): string | null => {
  const t = typeof v === 'string' ? v.replace(/\s+/g, ' ').trim() : '';
  return t.length > max ? `${t.slice(0, max - 1)}…` : t || null;
};

function readFile(repo: string, id: string): LiveWork | null {
  if (!/^[\w-]{1,64}$/.test(id)) return null;
  const inRepo = path.join('.caddis', 'session-state', `${id}.live.json`);
  const file = path.join(repo, inRepo);
  const st = lstatSync(file);
  if (!st.isFile() || st.nlink > 1 || st.size > MAX_LIVE_BYTES) return null;
  if (repoKey(realpathSync.native(file)) !== repoKey(path.join(realpathSync.native(repo), inRepo))) return null;
  const d = JSON.parse(readFileSync(file, 'utf8')) as Record<string, unknown> | null;
  if (!d || typeof d !== 'object' || Array.isArray(d)) return null;
  // A goal can be a message of the harness. That says nothing to the owner.
  const goal = text(d.goal, MAX_GOAL);
  return { work: text(d.work), phase: text(d.phase), goal: goal && /^(<|\[SYSTEM NOTIFICATION)/.test(goal) ? null : goal, branch: text(d.branch), updated_at: text(d.updated_at) };
}

/** The text of a file of git with one line. Anything else throws. */
function gitLine(file: string): string {
  const st = lstatSync(file);
  if (!st.isFile() || st.size > MAX_GIT_BYTES) throw new Error('not a small plain file');
  return readFileSync(file, 'utf8');
}

const MAX_UP = 12;

/** The checkout that holds `cwd`: the first folder up with `.git`, never above the repo. A worktree stands outside it. */
function checkoutOf(cwd: string, repo: string): string | null {
  let dir = path.resolve(cwd);
  const top = repoKey(path.resolve(repo));
  for (let i = 0; i < MAX_UP; i++) {
    if (existsSync(path.join(dir, '.git'))) return dir;
    if (repoKey(dir) === top || path.dirname(dir) === dir) return null;
    dir = path.dirname(dir);
  }
  return null;
}

/** The branch that a checkout is on. A worktree has a `.git` file with the place of its git folder. */
function branchOf(cwd: string | null): string | null {
  if (!cwd) return null;
  const git = path.join(cwd, '.git');
  const folder = lstatSync(git).isDirectory() ? git : /^gitdir:\s*(.+)/.exec(gitLine(git))?.[1]?.trim();
  return folder ? text(/^ref: refs\/heads\/(.+)$/m.exec(gitLine(path.join(path.resolve(cwd, folder), 'HEAD')))?.[1]) : null;
}

const quiet = <T>(read: () => T | null): T | null => {
  try {
    return read();
  } catch {
    return null;
  }
};

/** null: the hub does not know what the chat works on. */
export function readLive(repo: string, sessionId: string, cwd: string | null): LiveWork | null {
  const live = quiet(() => readFile(repo, sessionId));
  if (live || !cwd) return live;
  const branch = quiet(() => branchOf(checkoutOf(cwd, repo)));
  return branch ? { work: null, phase: null, goal: null, branch, updated_at: null } : null;
}
