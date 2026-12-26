import { linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { addRepos, isOwnerRepo, normalizeRepoPath, readRegistry, resetHubCache } from '../../src/hub/config.js';
import { MAX_LIVE_BYTES, readLive } from '../../src/hub/live.js';
import { createHub } from '../../src/hub/state.js';
import type { SessionEntry } from '../../src/hub/sources/agents.js';

let home: string;
beforeEach(() => {
  home = mkdtempSync(path.join(tmpdir(), 'caddis-owner-'));
  resetHubCache();
});
afterEach(() => rmSync(home, { recursive: true, force: true }));
const dir = (...parts: string[]): string => {
  const d = path.join(home, ...parts);
  mkdirSync(d, { recursive: true });
  return normalizeRepoPath(d);
};
/** A temp folder that does not hold the test folders. */
const elsewhere = (): string => dir('temp');

describe('which folders are repos of the owner', () => {
  it('takes a folder that is there', () => {
    expect(isOwnerRepo(dir('src', 'shop'), elsewhere())).toBe(true);
  });
  it('leaves out a folder that is gone, and a file', () => {
    expect(isOwnerRepo(path.join(home, 'gone'), elsewhere())).toBe(false);
    writeFileSync(path.join(home, 'file'), '');
    expect(isOwnerRepo(path.join(home, 'file'), elsewhere())).toBe(false);
  });
  it('leaves out worktrees and test folders, also deep in the path', () => {
    expect(isOwnerRepo(dir('.worktrees', 'shop', 'a'), elsewhere())).toBe(false);
    expect(isOwnerRepo(dir('x', 'pytest-of-demo', 'pytest-1', 'app'), elsewhere())).toBe(false);
    expect(isOwnerRepo(dir('.Worktrees', 'shop', 'b'), elsewhere())).toBe(false);
    expect(isOwnerRepo('', elsewhere())).toBe(false);
    expect(isOwnerRepo(dir('x', 'my.worktrees', 'app'), elsewhere())).toBe(true);
  });
  it('leaves out the temp folder and what it holds', () => {
    const temp = elsewhere();
    expect(isOwnerRepo(temp, temp)).toBe(false);
    expect(isOwnerRepo(dir('temp', 'a', 'app'), temp)).toBe(false);
    expect(isOwnerRepo(dir('temp-2'), temp)).toBe(true);
    // The real rule: this test folder is temporary.
    expect(isOwnerRepo(dir('src', 'shop'))).toBe(false);
  });
});

const session = (cwd: string, more: Partial<SessionEntry> = {}): SessionEntry => ({
  key: `1:${cwd}`, pid: 1, session_id: 'demo-1', name: 'demo', kind: 'interactive', cwd, repo_path: cwd, status: 'busy',
  waiting_for: null, waiting_class: null, waiting_since: null, copies: 1, ...more,
});
function hub(sessions: SessionEntry[], real: string[]) {
  const ok = { ok: true, last_ok_at: null, last_error: null, stale: false };
  return createHub({
    home, gitFetch: null,
    ownerRepo: (p) => real.includes(p),
    collector: { refresh: async () => {}, get: () => ({ ...ok, update_needed: false, data: null }) },
    agents: { refresh: async () => {}, get: () => ({ ...ok, data: sessions }) },
    github: { refresh: async () => {}, get: () => ({ ...ok, data: null }), nextDelayMs: () => 60_000 },
    coordinator: { refresh: () => {}, get: () => [] },
  });
}

describe('the hub and folders that are no repo of the owner', () => {
  it('shows and registers only real repos, and deletes no entry', async () => {
    const [shop, gone, copy] = [dir('shop'), normalizeRepoPath(path.join(home, 'gone')), dir('copy')];
    addRepos([gone], home);
    const h = hub([session(shop), session(copy, { session_id: 'demo-2' }), session(home, { session_id: 'demo-3', repo_path: null })], [shop]);
    await h.refreshAll();
    expect(h.repoPaths()).toEqual([shop]);
    expect(h.getState().repos.map((r) => r.path)).toEqual([shop]);
    // A chat in no repo stays: it can wait for the owner.
    expect(h.getState().sessions.map((s) => s.session_id)).toEqual(['demo-1', 'demo-3']);
    expect(readRegistry(home).value.repos.map((r) => r.path)).toEqual([gone, shop]);
  });
});

describe('the live file of a chat', () => {
  const live = (repo: string, id: string, data: unknown): string => {
    const folder = path.join(repo, '.caddis', 'session-state');
    mkdirSync(folder, { recursive: true });
    const file = path.join(folder, `${id}.live.json`);
    writeFileSync(file, typeof data === 'string' ? data : JSON.stringify(data));
    return file;
  };
  const full = { work: 'p-shop', phase: '4', goal: `Save the basket\n${'x'.repeat(200)}`, branch: 'feat/basket', updated_at: '2026-10-24T10:00:00Z', plan: 'p-shop', open_tasks: ['private'], owner_answers: ['private'], pid: 7 };

  it('gives only five fields, with a short goal in one line', async () => {
    const shop = dir('shop');
    live(shop, 'demo-1', full);
    const h = hub([session(shop)], [shop]);
    addRepos([shop], home);
    const sent = h.getState().sessions[0]!.live!;
    expect(Object.keys(sent).sort()).toEqual(['branch', 'goal', 'phase', 'updated_at', 'work']);
    expect(sent).toMatchObject({ work: 'p-shop', phase: '4', branch: 'feat/basket', updated_at: '2026-10-24T10:00:00Z' });
    expect(sent.goal).toHaveLength(120);
    expect(sent.goal).toMatch(/^Save the basket x+…$/);
    live(shop, 'demo-2', { ...full, goal: '<task-note> a message of the harness' });
    expect(readLive(shop, 'demo-2', null)?.goal).toBeNull();
    expect(JSON.stringify(h.getState())).not.toContain('private');
  });

  it('reads no path from an id, no link, no large file and no bad JSON', () => {
    const shop = dir('shop');
    const other = live(dir('other'), 'secret', full);
    for (const id of ['../secret', '..\\secret', 'a/b', '', 'x'.repeat(65)]) expect(readLive(shop, id, null)).toBeNull();
    live(shop, 'bad', '{');
    live(shop, 'list', '[]');
    live(shop, 'large', JSON.stringify({ ...full, open_tasks: ['x'.repeat(MAX_LIVE_BYTES)] }));
    linkSync(other, path.join(shop, '.caddis', 'session-state', 'linked.live.json'));
    for (const id of ['bad', 'list', 'large', 'linked', 'none']) expect(readLive(shop, id, null)).toBeNull();
  });

  it('does not follow a folder that is a link', () => {
    const [shop, other] = [dir('shop'), dir('other')];
    live(other, 'demo-1', full);
    symlinkSync(path.join(other, '.caddis'), path.join(shop, '.caddis'), 'junction');
    expect(readLive(shop, 'demo-1', null)).toBeNull();
  });

  it('gives the branch of the folder when there is no live file', () => {
    const shop = dir('shop');
    mkdirSync(path.join(shop, '.git', 'worktrees', 'w'), { recursive: true });
    writeFileSync(path.join(shop, '.git', 'HEAD'), 'ref: refs/heads/feat/basket\n');
    expect(readLive(shop, 'demo-1', shop)).toEqual({ work: null, phase: null, goal: null, branch: 'feat/basket', updated_at: null });
    writeFileSync(path.join(shop, '.git', 'worktrees', 'w', 'HEAD'), 'ref: refs/heads/fix/tax\n');
    const tree = dir('tree');
    writeFileSync(path.join(tree, '.git'), `gitdir: ${path.join(shop, '.git', 'worktrees', 'w')}\n`);
    expect(readLive(shop, 'demo-1', tree)?.branch).toBe('fix/tax');
    writeFileSync(path.join(shop, '.git', 'HEAD'), `${'a'.repeat(12)}\n`);
    expect(readLive(shop, 'demo-1', shop)).toBeNull();
  });

  it('reads no branch from a .git or HEAD that is no small plain file', () => {
    const [shop, tree] = [dir('shop'), dir('tree')];
    const [head, link] = [path.join(shop, '.git', 'HEAD'), path.join(tree, '.git')];
    mkdirSync(path.join(shop, '.git'));
    const ref = 'ref: refs/heads/feat/basket\n';
    writeFileSync(head, ref);
    const good = `gitdir: ${path.join(shop, '.git')}\n`;
    for (const bad of [`${good}${' '.repeat(5000)}`, path.join(shop, '.git')]) {
      writeFileSync(link, bad);
      expect(readLive(tree, 'demo-1', tree)).toBeNull();
    }
    writeFileSync(link, good);
    expect(readLive(tree, 'demo-1', tree)?.branch).toBe('feat/basket');
    writeFileSync(head, `${ref}${' '.repeat(5000)}`);
    expect(readLive(tree, 'demo-1', tree)).toBeNull();
  });
});

describe('small gaps', () => {
  it('hides no repo when the temp folder does not exist', () => {
    expect(isOwnerRepo(dir('src', 'shop'), path.join(home, 'no-temp'))).toBe(true);
  });

  it('finds the branch from a folder inside a repo or a worktree, and reads nothing above the repo', () => {
    const shop = dir('shop');
    const deep = dir('shop', 'src', 'a');
    mkdirSync(path.join(shop, '.git'));
    writeFileSync(path.join(shop, '.git', 'HEAD'), 'ref: refs/heads/feat/basket\n');
    expect(readLive(shop, 'demo-1', deep)?.branch).toBe('feat/basket');
    // A worktree stands outside the repo.
    const inTree = dir('tree', 'src');
    writeFileSync(path.join(home, 'tree', '.git'), `gitdir: ${path.join(shop, '.git')}\n`);
    expect(readLive(shop, 'demo-1', inTree)?.branch).toBe('feat/basket');
    // The repo itself has no .git: the folder above it does not count.
    const inner = dir('shop', 'inner');
    expect(readLive(inner, 'demo-1', inner)).toBeNull();
    expect(readLive(shop, 'demo-1', dir('shop', ...Array.from({ length: 13 }, () => 'd')))).toBeNull();
  });
});
