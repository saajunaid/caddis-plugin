import { linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { listGuides, MAX_GUIDE_BYTES, MAX_GUIDES, readGuide } from '../../src/hub/guideDocs.js';
import type { HubServer } from '../../src/hub/server.js';
import { send, startServer } from './hubServer.js';

let home: string;
beforeEach(() => (home = mkdtempSync(path.join(tmpdir(), 'caddis-guides-'))));
afterEach(() => rmSync(home, { recursive: true, force: true }));

/** A repo with the given files in docs/guide. */
function repo(name: string, files: Record<string, string> = {}): string {
  const root = path.join(home, name);
  mkdirSync(path.join(root, 'docs', 'guide'), { recursive: true });
  for (const [file, text] of Object.entries(files)) writeFileSync(path.join(root, 'docs', 'guide', file), text);
  return root;
}

describe('the written guides of a repo', () => {
  it('lists the plain markdown files with their titles, without README.md', () => {
    const shop = repo('shop', {
      'setup.md': '---\nid: x\n---\n\n```sh\n# not a title\n```\n# Set up the shop\r\n\r\nText.',
      'no-title.md': 'Only text.',
      'README.md': '# Index',
      'notes.txt': '# No',
    });
    mkdirSync(path.join(shop, 'docs', 'guide', 'deep.md'));
    expect(listGuides([shop, path.join(home, 'gone'), repo('empty')])).toEqual([
      { repo: shop, name: 'no-title.md', title: 'no-title.md' },
      { repo: shop, name: 'setup.md', title: 'Set up the shop' },
    ]);
    expect(readGuide([shop], shop, 'setup.md')?.title).toBe('Set up the shop');
  });

  it('reads nothing else: another repo, another folder, a bad name', () => {
    const shop = repo('shop', { 'a.md': '# A', 'README.md': '# R' });
    const other = repo('other', { 'b.md': '# B' });
    writeFileSync(path.join(shop, 'docs', 'secret.md'), '# S');
    expect(readGuide([shop], other, 'b.md')).toBeNull();
    for (const name of ['../secret.md', '..\\secret.md', 'x/a.md', 'README.md', 'a.txt', '', 'gone.md', `${'a'.repeat(81)}.md`]) {
      expect(readGuide([shop], shop, name), name).toBeNull();
    }
  });

  it('takes no large file, no hard link and no folder that is a link', () => {
    const shop = repo('shop', { 'large.md': 'x'.repeat(MAX_GUIDE_BYTES + 1) });
    const other = repo('other', { 'secret.md': '# Secret' });
    linkSync(path.join(other, 'docs', 'guide', 'secret.md'), path.join(shop, 'docs', 'guide', 'linked.md'));
    expect(listGuides([shop])).toEqual([]);
    const tree = path.join(home, 'tree');
    mkdirSync(path.join(tree, 'docs'), { recursive: true });
    symlinkSync(repo('third', { 'c.md': '# C' }) + '/docs/guide', path.join(tree, 'docs', 'guide'), 'junction');
    expect(listGuides([tree])).toEqual([]);
    expect(readGuide([tree], tree, 'c.md')).toBeNull();
  });

  it('gives at most 60 files for a repo', () => {
    const many = repo('many', Object.fromEntries(Array.from({ length: MAX_GUIDES + 3 }, (_, i) => [`g${100 + i}.md`, '# G'])));
    expect(listGuides([many])).toHaveLength(MAX_GUIDES);
  });
});

describe('the guide routes', () => {
  const key = 'k'.repeat(64);
  let srv: HubServer;
  let shop: string;
  beforeEach(async () => {
    shop = repo('shop', { 'setup.md': '# Set up\n\nText.' });
    srv = await startServer({ port: 0, key, getState: () => ({ schema: 1 }), versions: {}, guideRepos: () => [shop] });
  });
  afterEach(() => srv.close());

  async function signIn(): Promise<Record<string, string>> {
    const code = (JSON.parse((await send(srv.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body) as { code: string }).code;
    const login = await send(srv.port, 'GET', `/login?code=${code}`);
    return { cookie: String(login.headers['set-cookie']).split(';')[0]!, 'x-caddis-hub-tab': String(login.headers.location).split('tab=')[1]! };
  }
  const at = (name: string, r = shop): string => `/api/guide?repo=${encodeURIComponent(r)}&name=${encodeURIComponent(name)}`;

  it('need the cookie, the tab token and the page name', async () => {
    const headers = await signIn();
    for (const url of ['/api/guides', at('setup.md')]) {
      expect((await send(srv.port, 'GET', url)).status).toBe(401);
      expect((await send(srv.port, 'GET', url, { cookie: headers.cookie! })).status).toBe(401);
      expect((await send(srv.port, 'GET', url, { ...headers, host: `127.0.0.1:${srv.port}` })).status).toBe(403);
    }
  });

  it('give the list and one text, and 404 without a path for all else', async () => {
    const headers = await signIn();
    const list = await send(srv.port, 'GET', '/api/guides', headers);
    expect(JSON.parse(list.body)).toEqual({ schema: 1, guides: [{ repo: shop, name: 'setup.md', title: 'Set up' }] });
    const one = await send(srv.port, 'GET', at('setup.md'), headers);
    expect(JSON.parse(one.body)).toEqual({ schema: 1, title: 'Set up', text: '# Set up\n\nText.' });
    for (const url of [at('gone.md'), at('../x.md'), at('setup.md', home), '/api/guide']) {
      const r = await send(srv.port, 'GET', url, headers);
      expect(r.status, url).toBe(404);
      expect(r.body).not.toContain('caddis-guides-');
    }
    expect((await send(srv.port, 'GET', '/api/state', headers)).body).not.toContain('Set up');
  });
});
