/**
 * The notes of the new hub: one Markdown file per note in `<caddis home>/.caddis/notes/`, written by the hub only.
 * The server makes every file name, so a page can name a note but never a path. A link is refused, the folder and the
 * files alike. A session can read the folder; the hub gives the text to no session.
 */
import { randomBytes } from 'node:crypto';
import type { Stats } from 'node:fs';
import { lstat, mkdir, open, readdir, readFile, rename, unlink, utimes } from 'node:fs/promises';
import path from 'node:path';
import { caddisHome } from '../util/sessions.js';

export const MAX_NOTE_BYTES = 20 * 1024;
/** The request body. In JSON one byte of text can take six (\`\\u0001\`), and the two links come with it. */
export const MAX_NOTE_BODY_BYTES = 128 * 1024;
export const MAX_NOTES = 500;
const MAX_LINK = 300;
/** The text, the front matter and two links of 300 characters. */
const MAX_FILE_BYTES = MAX_NOTE_BYTES + 4 * 1024;
/** A deleted note waits this long, so that "Undo" can bring it back. */
const KEEP_DELETED_MS = 24 * 60 * 60 * 1000;
const ID = /^\d{8}-\d{6}-[0-9a-f]{8}$/;

export const notesDir = (home: string = caddisHome()): string => path.join(home, '.caddis', 'notes');
/** The items that the owner hid, one note for each: the same store and checks, in a folder beside the notes. */
export const hiddenDir = (home: string = caddisHome()): string => path.join(home, '.caddis', 'hidden');

export interface Note {
  id: string;
  text: string;
  created: string;
  changed: string;
  done: boolean;
  /** `owner/name`, or null. */
  repo: string | null;
  /** The id of a plan in the page, or null. */
  plan: string | null;
}

export interface NoteList {
  schema: 1;
  /** The newest note first. */
  notes: Note[];
  /** Files with a note name that the hub did not read: a link, too large, or not a note. */
  unread: number;
  /** Notes beyond the newest `MAX_NOTES`. */
  more: number;
}

export class NoteError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
  ) {
    super(code);
  }
}

type Fields = Partial<Pick<Note, 'text' | 'done' | 'repo' | 'plan'>>;

const codeOf = (e: unknown): string => (e as NodeJS.ErrnoException).code ?? '';

/** Take from a request only the four fields of a note, each with its type. */
function fields(input: unknown): Fields {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new NoteError(400, 'bad_note');
  const raw = input as Record<string, unknown>;
  const out: Fields = {};
  if (raw.text !== undefined) {
    if (typeof raw.text !== 'string') throw new NoteError(400, 'bad_note');
    const text = raw.text.replace(/\r\n?/g, '\n').trim();
    if (!text || text.includes('\0')) throw new NoteError(400, 'empty_note');
    if (Buffer.byteLength(text, 'utf8') > MAX_NOTE_BYTES) throw new NoteError(413, 'note_too_large');
    out.text = text;
  }
  if (raw.done !== undefined) {
    if (typeof raw.done !== 'boolean') throw new NoteError(400, 'bad_note');
    out.done = raw.done;
  }
  for (const key of ['repo', 'plan'] as const) {
    const value = raw[key];
    if (value === undefined) continue;
    // One line: the value goes into the front matter.
    if (value !== null && (typeof value !== 'string' || value.length > MAX_LINK || /[\u0000-\u001f\u007f\u0085\u2028\u2029]/.test(value))) {
      throw new NoteError(400, 'bad_link');
    }
    out[key] = value?.trim() || null;
  }
  return out;
}

const serialize = (n: Note): string =>
  `---\ncreated: ${n.created}\nchanged: ${n.changed}\ndone: ${n.done}\nrepo: ${n.repo ?? ''}\nplan: ${n.plan ?? ''}\n---\n${n.text}\n`;

function parse(id: string, raw: string): Note | null {
  const m = /^---\n([\s\S]*?)\n---\n([\s\S]*)$/.exec(raw.replace(/\r\n/g, '\n'));
  if (!m) return null;
  const head = new Map(m[1]!.split('\n').map((line) => {
    const at = line.indexOf(':');
    return [line.slice(0, at).trim(), line.slice(at + 1).trim()] as const;
  }));
  const created = head.get('created');
  if (!created) return null;
  return {
    id, text: m[2]!.replace(/\n$/, ''), created, changed: head.get('changed') || created, done: head.get('done') === 'true',
    repo: head.get('repo') || null, plan: head.get('plan') || null,
  };
}

/** `rename` over a file that another program reads can fail on Windows for a moment. */
async function move(from: string, to: string): Promise<void> {
  for (let attempt = 1; ; attempt++) {
    try {
      return await rename(from, to);
    } catch (e) {
      if (attempt >= 20 || !['EBUSY', 'EPERM', 'EACCES'].includes(codeOf(e))) throw e;
      await new Promise((r) => setTimeout(r, 25));
    }
  }
}

export interface NoteStore {
  list: () => Promise<NoteList>;
  create: (input: unknown) => Promise<Note>;
  update: (id: string, input: unknown) => Promise<Note>;
  remove: (id: string) => Promise<Note>;
  restore: (id: string) => Promise<Note>;
}

export function createNotes(dir: string, now: () => number = Date.now): NoteStore {
  /** False when there is no folder yet. A link in the place of the folder is refused. */
  async function folder(make: boolean): Promise<boolean> {
    // Look first: `mkdir` on a file or on a dead link fails with another error.
    const look = (): Promise<Stats | null> =>
      lstat(dir).catch((e: unknown) => {
        if (codeOf(e) === 'ENOENT') return null;
        throw e;
      });
    let st = await look();
    if (!st && make) {
      await mkdir(dir, { recursive: true, mode: 0o700 });
      st = await look();
    }
    if (!st) return false;
    if (st.isSymbolicLink() || !st.isDirectory()) throw new NoteError(409, 'notes_folder_is_not_a_folder');
    return true;
  }

  function fileOf(id: string, ext: 'md' | 'deleted' = 'md'): string {
    if (!ID.test(id)) throw new NoteError(400, 'bad_id');
    return path.join(dir, `${id}.${ext}`);
  }

  /** A plain file with one name only: no symbolic link, no hard link, no folder. */
  async function plain(file: string): Promise<number> {
    const st = await lstat(file).catch((e: unknown) => {
      if (codeOf(e) === 'ENOENT') throw new NoteError(404, 'not_found');
      throw e;
    });
    if (!st.isFile() || st.nlink > 1) throw new NoteError(409, 'not_a_plain_file');
    return st.size;
  }

  async function read(id: string, file = fileOf(id)): Promise<Note> {
    if ((await plain(file)) > MAX_FILE_BYTES) throw new NoteError(409, 'note_too_large');
    const note = parse(id, await readFile(file, 'utf8'));
    if (!note) throw new NoteError(409, 'not_a_note');
    return note;
  }

  /** Atomic: a new temporary file (`wx` follows no link), then a rename over the note. */
  async function save(note: Note): Promise<Note> {
    const tmp = path.join(dir, `.tmp-${randomBytes(8).toString('hex')}`);
    try {
      const fh = await open(tmp, 'wx', 0o600);
      try {
        await fh.writeFile(serialize(note), 'utf8');
        await fh.sync();
      } finally {
        await fh.close();
      }
      await move(tmp, fileOf(note.id));
    } catch (e) {
      await unlink(tmp).catch(() => undefined);
      throw e;
    }
    return note;
  }

  /** One write at a time, so that two changes of one note do not lose one. */
  let chain: Promise<unknown> = Promise.resolve();
  const inTurn = <T>(work: () => Promise<T>): Promise<T> => {
    const next = chain.then(work, work);
    chain = next.catch(() => undefined);
    return next;
  };

  const newId = (at: Date): string => `${at.toISOString().slice(0, 19).replace(/[-:]/g, '').replace('T', '-')}-${randomBytes(4).toString('hex')}`;

  /** Remove the deleted notes that "Undo" no longer needs. */
  async function purge(): Promise<void> {
    for (const name of await readdir(dir)) {
      if (!name.endsWith('.deleted') || !ID.test(name.slice(0, -8))) continue;
      const file = path.join(dir, name);
      const st = await lstat(file).catch(() => null);
      if (st?.isFile() && now() - st.mtimeMs > KEEP_DELETED_MS) await unlink(file).catch(() => undefined);
    }
  }

  return {
    async list() {
      const out: NoteList = { schema: 1, notes: [], unread: 0, more: 0 };
      if (!(await folder(false))) return out;
      const ids = (await readdir(dir)).filter((n) => n.endsWith('.md') && ID.test(n.slice(0, -3))).map((n) => n.slice(0, -3)).sort().reverse();
      out.more = Math.max(0, ids.length - MAX_NOTES);
      for (const id of ids.slice(0, MAX_NOTES)) {
        try {
          out.notes.push(await read(id));
        } catch (e) {
          // Deleted since the folder was read: it is not a file that could not be read.
          if (!(e instanceof NoteError && e.status === 404)) out.unread += 1;
        }
      }
      return out;
    },
    create: (input) =>
      inTurn(async () => {
        const f = fields(input);
        if (f.text === undefined) throw new NoteError(400, 'empty_note');
        if (!(await folder(true))) throw new NoteError(500, 'no_folder');
        const at = new Date(now());
        const iso = at.toISOString();
        return save({ id: newId(at), text: f.text, created: iso, changed: iso, done: f.done ?? false, repo: f.repo ?? null, plan: f.plan ?? null });
      }),
    update: (id, input) =>
      inTurn(async () => {
        const f = fields(input);
        fileOf(id);
        if (!(await folder(false))) throw new NoteError(404, 'not_found');
        return save({ ...(await read(id)), ...f, changed: new Date(now()).toISOString() });
      }),
    remove: (id) =>
      inTurn(async () => {
        const file = fileOf(id);
        if (!(await folder(false))) throw new NoteError(404, 'not_found');
        const note = await read(id);
        const gone = fileOf(id, 'deleted');
        await move(file, gone);
        await utimes(gone, new Date(now()), new Date(now()));
        await purge();
        return note;
      }),
    restore: (id) =>
      inTurn(async () => {
        const gone = fileOf(id, 'deleted');
        if (!(await folder(false))) throw new NoteError(404, 'not_found');
        const note = await read(id, gone);
        await move(gone, fileOf(id));
        return note;
      }),
  };
}

/** The routes under `/api/notes` and `/api/hidden`. The server checks the Host, Origin, session, CSRF and tab tokens before this. */
export async function notesRequest(store: NoteStore, method: string, rest: string, body: unknown): Promise<{ status: number; body: unknown }> {
  const [, id, action, ...extra] = rest.split('/');
  const note = async (status: number, work: Promise<Note>) => ({ status, body: { schema: 1, note: await work } });
  try {
    if (method === 'GET' && id === undefined) return { status: 200, body: await store.list() };
    if (method === 'POST' && id === undefined) return await note(201, store.create(body));
    if (id !== undefined && extra.length === 0) {
      if (method === 'PUT' && action === undefined) return await note(200, store.update(id, body));
      if (method === 'DELETE' && action === undefined) return await note(200, store.remove(id));
      if (method === 'POST' && action === 'restore') return await note(200, store.restore(id));
    }
    return { status: 404, body: { schema: 1, error: 'not_found' } };
  } catch (e) {
    // A file system error can hold a path: the page gets no more than a code.
    const known = e instanceof NoteError;
    return { status: known ? e.status : 500, body: { schema: 1, error: known ? e.code : 'notes_failed' } };
  }
}
