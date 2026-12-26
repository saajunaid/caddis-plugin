import { randomBytes } from 'node:crypto';
import { existsSync, linkSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { createNotes, MAX_NOTE_BYTES, MAX_NOTE_BODY_BYTES, notesDir, type Note, type NoteStore } from '../../src/hub/notes.js';
import { hostOf, send, startServer } from './hubServer.js';

let home: string;
let dir: string;
let clock: number;
let store: NoteStore;
const AT = Date.parse('2026-10-24T10:00:00.000Z');
beforeEach(() => {
  home = mkdtempSync(path.join(os.tmpdir(), 'caddis-notes-'));
  dir = notesDir(home);
  clock = AT;
  store = createNotes(dir, () => clock);
});
afterEach(() => rmSync(home, { recursive: true, force: true }));

const files = (): string[] => (existsSync(dir) ? readdirSync(dir).sort() : []);
const code = (p: Promise<unknown>) => p.then(() => 'no error', (e: { code?: string }) => e.code);

describe('the note store', () => {
  it('has no folder and no note before the first one', async () => {
    expect(await store.list()).toEqual({ schema: 1, notes: [], unread: 0, more: 0 });
    expect(existsSync(dir)).toBe(false);
  });

  it('writes one Markdown file with the front matter, under a name the server makes', async () => {
    const note = await store.create({ text: 'Save the basket\r\nthen test it  ', repo: 'acme/shop', plan: 'acme/shop/basket' });
    expect(note.id).toMatch(/^20261024-100000-[0-9a-f]{8}$/);
    expect(files()).toEqual([`${note.id}.md`]);
    expect(readFileSync(path.join(dir, `${note.id}.md`), 'utf8')).toBe(
      '---\ncreated: 2026-10-24T10:00:00.000Z\nchanged: 2026-10-24T10:00:00.000Z\ndone: false\nrepo: acme/shop\nplan: acme/shop/basket\n---\nSave the basket\nthen test it\n',
    );
    expect((await store.list()).notes).toEqual([note]);
  });

  it('changes a note, and keeps a text that looks like front matter', async () => {
    const note = await store.create({ text: 'one' });
    clock += 60_000;
    const changed = await store.update(note.id, { text: 'two\n---\ndone: true', done: true });
    expect(changed).toMatchObject({ text: 'two\n---\ndone: true', done: true, created: note.created, changed: '2026-10-24T10:01:00.000Z' });
    expect((await store.list()).notes).toEqual([changed]);
    expect(files()).toHaveLength(1);
  });

  it('deletes a note, brings it back, and drops it after a day', async () => {
    const a = await store.create({ text: 'a' });
    await store.remove(a.id);
    expect((await store.list()).notes).toEqual([]);
    expect(await store.restore(a.id)).toEqual(a);
    await store.remove(a.id);
    clock += 25 * 60 * 60_000;
    const b = await store.create({ text: 'b' });
    await store.remove(b.id);
    expect(files()).toEqual([`${b.id}.deleted`]);
    expect(await code(store.restore(a.id))).toBe('not_found');
  });

  it('refuses every id that is not one of its own', async () => {
    writeFileSync(path.join(home, 'secret.md'), 'secret');
    await store.create({ text: 'a' });
    const ids = ['..', '../secret', '..\\secret', '%2e%2e%2fsecret', '20261024-100000-abcdef12.md', '20261024-100000-ABCDEF12', 'C:\\x', ''];
    for (const id of ids) {
      for (const work of [store.update(id, { done: true }), store.remove(id), store.restore(id)]) expect(await code(work)).toBe('bad_id');
    }
  });

  it('refuses bad fields', async () => {
    for (const input of [null, [], 'text', {}, { text: '  ' }, { text: 7 }, { text: 'a\0b' }]) expect(await code(store.create(input))).toMatch(/bad_note|empty_note/);
    expect(await code(store.create({ text: 'a', done: 'yes' }))).toBe('bad_note');
    for (const repo of ['a\nplan: x', 'a\u2028b', 'r'.repeat(301), 5]) expect(await code(store.create({ text: 'a', repo }))).toBe('bad_link');
    expect(files()).toEqual([]);
  });

  it('takes 20 KB of text and not one byte more', async () => {
    const note = await store.create({ text: 'a'.repeat(MAX_NOTE_BYTES), repo: 'r'.repeat(300), plan: 'p'.repeat(300) });
    expect((await store.list()).notes).toEqual([note]);
    expect(await code(store.create({ text: 'a'.repeat(MAX_NOTE_BYTES + 1) }))).toBe('note_too_large');
    // Two bytes for each character.
    expect(await code(store.update(note.id, { text: 'é'.repeat(MAX_NOTE_BYTES / 2 + 1) }))).toBe('note_too_large');
  });

  it('does not read or change a file that is a link', async () => {
    const note = await store.create({ text: 'a' });
    const outside = path.join(home, 'outside.md');
    writeFileSync(outside, '---\ncreated: 2026-10-24T10:00:00.000Z\n---\nprivate\n');
    const linked = '20261024-100000-0000000a';
    linkSync(outside, path.join(dir, `${linked}.md`));
    writeFileSync(path.join(dir, 'readme.md'), 'not a note name');
    expect(await store.list()).toMatchObject({ notes: [note], unread: 1 });
    expect(await code(store.update(linked, { text: 'x' }))).toBe('not_a_plain_file');
    expect(await code(store.remove(linked))).toBe('not_a_plain_file');
    expect(readFileSync(outside, 'utf8')).toContain('private');
  });

  it('refuses a file or a dead link in the place of the folder', async () => {
    mkdirSync(path.dirname(dir), { recursive: true });
    writeFileSync(dir, 'not a folder');
    expect(await code(store.create({ text: 'a' }))).toBe('notes_folder_is_not_a_folder');
    rmSync(dir);
    symlinkSync(path.join(path.dirname(dir), 'gone'), dir, 'junction');
    expect(await code(store.create({ text: 'a' }))).toBe('notes_folder_is_not_a_folder');
  });

  it('keeps no link made of spaces', async () => {
    expect(await store.create({ text: 'a', repo: '  ', plan: ' p ' })).toMatchObject({ repo: null, plan: 'p' });
  });

  it('does not use a folder that is a link', async () => {
    const elsewhere = path.join(home, 'elsewhere');
    mkdirSync(elsewhere);
    mkdirSync(path.dirname(dir), { recursive: true });
    // A junction needs no right on Windows. Elsewhere the type is ignored.
    symlinkSync(elsewhere, dir, 'junction');
    expect(await code(store.create({ text: 'a' }))).toBe('notes_folder_is_not_a_folder');
    expect(await code(store.list())).toBe('notes_folder_is_not_a_folder');
    expect(readdirSync(elsewhere)).toEqual([]);
  });
});

// The hidden items use the same store and the same checks.
describe.each([['notes', '/api/notes'], ['hidden', '/api/hidden']] as const)('the routes of %s', (name, base) => {
  let srv: { port: number; close: () => Promise<void> };
  let auth: Record<string, string>;
  const key = randomBytes(32).toString('base64url');

  beforeEach(async () => {
    srv = await startServer({ port: 0, key, getState: () => ({}), versions: {}, [name]: store });
    const minted = JSON.parse((await send(srv.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body) as { code: string };
    const login = await send(srv.port, 'GET', `/login?code=${minted.code}`);
    const cookie = String(login.headers['set-cookie']).split(';')[0]!;
    const tab = String(login.headers.location).split('#tab=')[1]!;
    const session = JSON.parse((await send(srv.port, 'GET', '/api/session', { cookie, 'x-caddis-hub-tab': tab })).body) as { csrf_token: string };
    auth = {
      cookie, 'x-caddis-hub-tab': tab, 'x-csrf-token': session.csrf_token, origin: `http://${hostOf(srv.port)}`, 'content-type': 'application/json',
    };
  });
  afterEach(() => srv.close());

  const call = async (method: string, route: string, body?: unknown, headers = auth) => {
    const text = body === undefined ? undefined : typeof body === 'string' ? body : JSON.stringify(body);
    const sent = text === undefined ? headers : { 'content-length': String(Buffer.byteLength(text)), ...headers };
    const r = await send(srv.port, method, route, sent, text);
    return { status: r.status, body: JSON.parse(r.body) as { error?: string; note?: Note; notes?: Note[] } };
  };
  const without = (name: string): Record<string, string> => Object.fromEntries(Object.entries(auth).filter(([k]) => k !== name));

  it('creates, lists, changes, deletes and restores', async () => {
    const made = await call('POST', base, { text: '<img src=x onerror=alert(1)>' });
    expect(made.status).toBe(201);
    const id = made.body.note!.id;
    expect((await call('PUT', `${base}/${id}`, { done: true })).body.note).toMatchObject({ done: true });
    expect((await call('DELETE', `${base}/${id}`)).status).toBe(200);
    expect((await call('GET', base)).body.notes).toEqual([]);
    expect((await call('POST', `${base}/${id}/restore`)).status).toBe(200);
    expect((await call('GET', base)).body.notes).toMatchObject([{ id, text: '<img src=x onerror=alert(1)>' }]);
  });

  it('writes nothing without the Origin, the session, the CSRF token or the tab token', async () => {
    const note = (await call('POST', base, { text: 'a' })).body.note!;
    const bad: [Record<string, string>, number, string][] = [
      [without('origin'), 403, 'bad_origin'],
      [{ ...auth, origin: 'http://localhost:1' }, 403, 'bad_origin'],
      [without('cookie'), 401, 'unauthorized'],
      [without('x-csrf-token'), 403, 'bad_csrf'],
      [{ ...auth, 'x-csrf-token': 'wrong' }, 403, 'bad_csrf'],
      [without('x-caddis-hub-tab'), 401, 'unauthorized'],
    ];
    for (const [headers, status, error] of bad) {
      for (const [method, route] of [['POST', base], ['PUT', `${base}/${note.id}`], ['DELETE', `${base}/${note.id}`]] as const) {
        const r = await call(method, route, method === 'DELETE' ? undefined : { text: 'b' }, headers);
        expect([r.status, r.body.error]).toEqual([status, error]);
      }
    }
    expect((await store.list()).notes).toEqual([note]);
  });

  it('reads nothing without the cookie and the tab token, or at another host', async () => {
    expect((await call('GET', base, undefined, without('cookie'))).status).toBe(401);
    expect((await call('GET', base, undefined, without('x-caddis-hub-tab'))).status).toBe(401);
    expect((await call('GET', base, undefined, { ...auth, host: `127.0.0.1:${srv.port}` })).status).toBe(403);
  });

  it('refuses a body that is too large, not JSON, or has another type', async () => {
    expect((await call('POST', base, { text: 'a'.repeat(MAX_NOTE_BYTES + 1) })).body.error).toBe('note_too_large');
    // The declared length is enough: the hub answers before it reads.
    expect((await call('POST', base, undefined, { ...auth, 'content-length': String(MAX_NOTE_BODY_BYTES + 1) })).status).toBe(413);
    expect((await call('POST', base, '{')).body.error).toBe('bad_json');
    expect((await call('POST', base, { text: 'a' }, { ...auth, 'content-type': 'text/plain' })).status).toBe(415);
    expect(files()).toEqual([]);
  });

  it('refuses path tricks in the address', async () => {
    writeFileSync(path.join(home, 'secret.md'), 'secret');
    await call('POST', base, { text: 'a' });
    for (const route of [base + '/..%2f..%2fsecret', base + '/..%5c..%5csecret', base + '/secret.md', base + '/%00', base + '/a/b/c']) {
      const r = await call('DELETE', route);
      expect([400, 404]).toContain(r.status);
    }
    expect(existsSync(path.join(home, 'secret.md'))).toBe(true);
    expect(files()).toHaveLength(1);
  });

  it('answers 404 when the hub has no such store', async () => {
    const plain = await startServer({ port: 0, key, getState: () => ({}), versions: {} });
    expect((await send(plain.port, 'GET', base)).status).toBe(404);
    await plain.close();
  });
});
