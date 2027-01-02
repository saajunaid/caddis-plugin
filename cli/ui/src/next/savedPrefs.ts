import { getPrefs, postPrefs, type SavedPrefs } from '../api';
import { browserStore, readJson, writeJson } from '../inbox/store';
import { loadTheme, saveTheme, type ThemeChoice } from '../shell/theme';

declare global {
  interface Window {
    __CADDIS_APP__?: boolean;
  }
}

export const NOTICES_KEY = 'caddis-next-notices';
export const inApp = (): boolean => window.__CADDIS_APP__ === true;

const PREFS_KEY = 'caddis-next-prefs';
const PREF_KEYS = ['effects', 'robot', 'board', 'theme', 'notices', 'setupDone'] as const;
type PrefKey = (typeof PREF_KEYS)[number];
type PrefPatch = Partial<Pick<SavedPrefs, PrefKey>>;

interface BrowserPrefs {
  effects: 'full' | 'calm' | 'off';
  robot: boolean;
  board: boolean;
}

function baseBrowserPrefs(raw: unknown): BrowserPrefs {
  const p = (raw && typeof raw === 'object' ? raw : {}) as Partial<BrowserPrefs>;
  return {
    effects: p.effects === 'calm' || p.effects === 'off' ? p.effects : 'full',
    robot: p.robot !== false,
    board: p.board === true,
  };
}

const isStartHash = (hash: string): boolean => hash === '' || hash === '#' || hash === '#/';

/**
 * Seed browser storage from `/api/prefs` before the first render, capped at `capMs`.
 * Any non-200 answer, timeout or failure leaves storage untouched and never throws.
 */
export async function seedPrefs(capMs = 500): Promise<void> {
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  let done = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => {
      done = true;
      try {
        controller?.abort();
      } catch {
        /* ignore */
      }
      resolve(null);
    }, capMs);
  });
  try {
    const prefs = await Promise.race([getPrefs(controller?.signal), timeout]);
    if (done || !prefs) return;
    if (inApp() && prefs.setupDone === false && isStartHash(window.location.hash)) {
      window.location.hash = '#/setup';
    }
    const store = browserStore();
    const base = baseBrowserPrefs(readJson(PREFS_KEY, store));
    const next: BrowserPrefs = {
      effects:
        prefs.effects === 'full' || prefs.effects === 'calm' || prefs.effects === 'off'
          ? prefs.effects
          : base.effects,
      robot: typeof prefs.robot === 'boolean' ? prefs.robot : base.robot,
      board: typeof prefs.board === 'boolean' ? prefs.board : base.board,
    };
    writeJson(PREFS_KEY, next, store);
    if (inApp() && typeof prefs.notices === 'boolean') writeJson(NOTICES_KEY, prefs.notices, store);
    const theme: ThemeChoice =
      prefs.theme === 'dark' || prefs.theme === 'light' || prefs.theme === 'system'
        ? prefs.theme
        : loadTheme(store);
    saveTheme(theme, store);
  } catch {
    /* never throw */
  } finally {
    done = true;
    if (timer !== undefined) clearTimeout(timer);
  }
}

let pending: PrefPatch | null = null;
let sending = false;

function cleanPatch(change: Partial<SavedPrefs>): PrefPatch | null {
  if (!change || typeof change !== 'object' || Array.isArray(change)) return null;
  const out: PrefPatch = {};
  let has = false;
  for (const k of PREF_KEYS) {
    if (change[k] !== undefined) {
      (out as Record<PrefKey, unknown>)[k] = change[k];
      has = true;
    }
  }
  return has ? out : null;
}

async function flush(): Promise<void> {
  if (sending) return;
  sending = true;
  try {
    while (pending) {
      const batch = pending;
      pending = null;
      try {
        await postPrefs(batch);
      } catch {
        /* never throw or block later changes */
      }
    }
  } finally {
    sending = false;
  }
}

/**
 * Persist only the changed keys to `/api/prefs`. Serializes in-flight writes so rapid changes never overwrite each
 * other, and never throws or breaks the page when a save fails.
 */
export function savePrefs(change: Partial<SavedPrefs>): void {
  try {
    const patch = cleanPatch(change);
    if (!patch) return;
    pending = pending ? { ...pending, ...patch } : patch;
    void flush();
  } catch {
    /* never throw */
  }
}
