import { readFileSync } from 'node:fs';
import { writeJsonAtomic } from './config.js';
import { prefsPath } from './paths.js';

export const MAX_PREFS_BODY_BYTES = 2048;

export interface SavedPrefs {
  schema: 1;
  effects: 'full' | 'calm' | 'off';
  robot: boolean;
  board: boolean;
  theme: 'dark' | 'light' | 'system';
  notices: boolean;
  setupDone: boolean;
}

export interface PrefsStore {
  read(): SavedPrefs;
  change(body: unknown): { status: number; body: unknown };
}

type PrefKey = Exclude<keyof SavedPrefs, 'schema'>;

const EFFECTS: ReadonlySet<string> = new Set(['full', 'calm', 'off']);
const THEMES: ReadonlySet<string> = new Set(['dark', 'light', 'system']);

const VALIDATORS: Record<PrefKey, (v: unknown) => boolean> = {
  effects: (v) => typeof v === 'string' && EFFECTS.has(v),
  robot: (v) => typeof v === 'boolean',
  board: (v) => typeof v === 'boolean',
  theme: (v) => typeof v === 'string' && THEMES.has(v),
  notices: (v) => typeof v === 'boolean',
  setupDone: (v) => typeof v === 'boolean',
};

function defaultPrefs(): SavedPrefs {
  return {
    schema: 1,
    effects: 'full',
    robot: true,
    board: false,
    theme: 'system',
    notices: true,
    setupDone: false,
  };
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  if (typeof v !== 'object' || v === null || Array.isArray(v)) return false;
  const proto = Object.getPrototypeOf(v);
  return proto === Object.prototype || proto === null;
}

function normalizePrefs(raw: unknown): SavedPrefs {
  const d = defaultPrefs();
  if (!isPlainObject(raw) || (raw.schema !== undefined && raw.schema !== 1)) return d;
  if (typeof raw.effects === 'string' && EFFECTS.has(raw.effects)) d.effects = raw.effects as SavedPrefs['effects'];
  if (typeof raw.robot === 'boolean') d.robot = raw.robot;
  if (typeof raw.board === 'boolean') d.board = raw.board;
  if (typeof raw.theme === 'string' && THEMES.has(raw.theme)) d.theme = raw.theme as SavedPrefs['theme'];
  if (typeof raw.notices === 'boolean') d.notices = raw.notices;
  if (typeof raw.setupDone === 'boolean') d.setupDone = raw.setupDone;
  return d;
}

export function createPrefs(home?: string): PrefsStore {
  const file = (): string => prefsPath(home);

  function read(): SavedPrefs {
    try {
      return normalizePrefs(JSON.parse(readFileSync(file(), 'utf8')));
    } catch {
      return defaultPrefs();
    }
  }

  function change(body: unknown): { status: number; body: unknown } {
    if (!isPlainObject(body)) return { status: 400, body: { schema: 1, error: 'bad_request' } };
    for (const [k, v] of Object.entries(body)) {
      if (!Object.hasOwn(VALIDATORS, k) || !VALIDATORS[k as PrefKey](v)) {
        return { status: 400, body: { schema: 1, error: 'bad_request' } };
      }
    }
    const next: SavedPrefs = { ...read() };
    if (typeof body.effects === 'string') next.effects = body.effects as SavedPrefs['effects'];
    if (typeof body.robot === 'boolean') next.robot = body.robot;
    if (typeof body.board === 'boolean') next.board = body.board;
    if (typeof body.theme === 'string') next.theme = body.theme as SavedPrefs['theme'];
    if (typeof body.notices === 'boolean') next.notices = body.notices;
    if (typeof body.setupDone === 'boolean') next.setupDone = body.setupDone;
    try {
      writeJsonAtomic(file(), next);
    } catch {
      return { status: 500, body: { schema: 1, error: 'write_failed' } };
    }
    return { status: 200, body: next };
  }

  return { read, change };
}
