import type { SavedPrefs } from '../../src/hub/prefs.js';
import type { ActionBody } from './actions/model';
import type { HubState } from './types';

export type { SavedPrefs };

export const TAB_KEY = 'caddis-hub-tab';
export const TAB_HEADER = 'X-Caddis-Hub-Tab';
export const CSRF_HEADER = 'X-CSRF-Token';

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export interface SessionInfo {
  schema: number;
  csrf_token: string;
  versions: Record<string, string>;
}

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;
interface LocLike {
  hash: string;
  pathname: string;
  search: string;
}
interface HistLike {
  replaceState(data: unknown, unused: string, url?: string | URL | null): void;
}

function safeStorage(): StorageLike | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

let memoryTab: string | null = null;

/**
 * Run once at start. The login redirect sends `/#tab=<token>`. Read the token, keep it in localStorage: the origin is the page name of this hub start, so the token goes nowhere else; a new tab needs no new login.
 * (and in memory, in case storage is blocked), then remove the hash so it stays out of history and screenshots.
 */
export function captureTab(
  loc: LocLike = window.location,
  hist: HistLike = window.history,
  storage: StorageLike | null = safeStorage(),
): void {
  const m = /(?:^#|&)tab=([^&]+)/.exec(loc.hash);
  if (!m?.[1]) return;
  let token: string;
  try {
    token = decodeURIComponent(m[1]);
  } catch {
    return; // a malformed `%` gives no token; the page shows the sign-in notice
  }
  memoryTab = token;
  try {
    storage?.setItem(TAB_KEY, token);
  } catch {
    /* the in-memory copy still works */
  }
  hist.replaceState(null, '', loc.pathname + loc.search);
}

export function getTab(storage: StorageLike | null = safeStorage()): string | null {
  try {
    return storage?.getItem(TAB_KEY) || memoryTab;
  } catch {
    return memoryTab;
  }
}

/** Headers for every /api request. Later tasks add the CSRF header with `csrf`. */
export function apiHeaders(tab: string | null, csrf?: string): Record<string, string> {
  const h: Record<string, string> = { Accept: 'application/json' };
  if (tab) h[TAB_HEADER] = tab;
  if (csrf) h[CSRF_HEADER] = csrf;
  return h;
}

async function getJson<T>(path: string): Promise<T> {
  const tab = getTab();
  // No token: do not call the API. The page shows the sign-in text.
  if (!tab) throw new ApiError(401, 'no tab token');
  const res = await fetch(path, { headers: apiHeaders(tab), credentials: 'same-origin', cache: 'no-store' });
  if (!res.ok) throw new ApiError(res.status, `${path} answered ${res.status}`);
  return (await res.json()) as T;
}

export const getSession = (): Promise<SessionInfo> => getJson<SessionInfo>('/api/session');
export const getState = (): Promise<HubState> => getJson<HubState>('/api/state');

export interface PlanPhaseSection {
  schema: number;
  title: string;
  text: string;
}

export const getPlanPhase = (repo: string, plan: string, key: string): Promise<PlanPhaseSection> =>
  getJson<PlanPhaseSection>(
    '/api/plan-phase?repo=' +
      encodeURIComponent(repo) +
      '&plan=' +
      encodeURIComponent(plan) +
      '&key=' +
      encodeURIComponent(key),
  );

export const getGuides = (): Promise<{ guides: { repo: string; name: string; title: string }[] }> => getJson('/api/guides');
export const getGuide = (repo: string, name: string): Promise<{ title: string; text: string }> =>
  getJson(`/api/guide?repo=${encodeURIComponent(repo)}&name=${encodeURIComponent(name)}`);

let csrfCache: string | null = null;

/** The session's CSRF token, read once from `/api/session` and kept for this page. */
async function csrfToken(): Promise<string> {
  if (!csrfCache) csrfCache = (await getSession()).csrf_token;
  return csrfCache;
}

export interface ActionAccepted {
  ok: true;
  request: { id: string; created_at: string };
}
export interface ActionRefused {
  ok: false;
  status: number;
  error: string;
  reason: string;
}

/**
 * Send one owner action (R32). The browser adds Origin; the page adds the CSRF and tab headers. A 403 can mean the
 * CSRF token is old (a hub restart): the page reads a new one and tries once more. Never throws.
 */
export async function postAction(body: ActionBody): Promise<ActionAccepted | ActionRefused> {
  const tab = getTab();
  if (!tab) return { ok: false, status: 401, error: 'unauthorized', reason: 'Signed out. Run caddis hub open.' };
  // A lost answer does not say that nothing happened: the approval can be on GitHub already.
  const look = body.action === 'approve_prod' ? ' Open the run to see its state.' : '';
  const send = async (): Promise<Response> =>
    fetch('/api/actions', {
      method: 'POST',
      headers: { ...apiHeaders(tab, await csrfToken()), 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      credentials: 'same-origin',
      cache: 'no-store',
    });
  try {
    let res = await send();
    if (res.status === 403) {
      csrfCache = null;
      res = await send();
    }
    const data = (await res.json().catch(() => ({}))) as Record<string, unknown>;
    if (res.status === 202 && data.request && typeof data.request === 'object') {
      return { ok: true, request: data.request as ActionAccepted['request'] };
    }
    return {
      ok: false,
      status: res.status,
      error: typeof data.error === 'string' ? data.error : 'failed',
      reason: typeof data.reason === 'string' ? data.reason : `The hub answered ${res.status}.${look}`,
    };
  } catch (e) {
    if (e instanceof ApiError && e.status === 403) return { ok: false, status: 403, error: 'restarted', reason: 'The hub was restarted. Run caddis hub open.' };
    return { ok: false, status: 0, error: 'network', reason: `The hub did not answer.${look}` };
  }
}

export interface SyncOutcome {
  ok: boolean;
  error?: string;
}

/**
 * "Sync now": ask the hub to fetch every repo and refresh every source (`POST /api/hub/sync`). The browser adds
 * Origin; the page adds the CSRF and tab headers. A 403 can mean the CSRF token is old (a hub restart): the page
 * reads a new one and tries once more. Never throws.
 */
export async function postSync(): Promise<SyncOutcome> {
  const send = async (tab: string): Promise<Response> =>
    fetch('/api/hub/sync', {
      method: 'POST',
      headers: apiHeaders(tab, await csrfToken()),
      credentials: 'same-origin',
      cache: 'no-store',
    });
  try {
    const tab = getTab();
    if (!tab) return { ok: false, error: 'Signed out. Run caddis hub open.' };
    let res = await send(tab);
    if (res.status === 403) {
      csrfCache = null;
      res = await send(tab);
    }
    if (res.ok) return { ok: true };
    return { ok: false, error: res.status === 401 ? 'Signed out. Run caddis hub open.' : `The hub answered ${res.status}.` };
  } catch {
    return { ok: false, error: 'The hub did not answer.' };
  }
}

/**
 * Read the saved choices of this hub (`GET /api/prefs`). Any missing token, non-200 status or failure gives null,
 * never a throw.
 */
export async function getPrefs(signal?: AbortSignal): Promise<SavedPrefs | null> {
  const tab = getTab();
  if (!tab) return null;
  try {
    const res = await fetch('/api/prefs', {
      headers: apiHeaders(tab),
      credentials: 'same-origin',
      cache: 'no-store',
      ...(signal ? { signal } : {}),
    });
    if (res.status !== 200) return null;
    const data: unknown = await res.json();
    if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
    const raw = data as { schema?: unknown };
    if (raw.schema !== undefined && raw.schema !== 1) return null;
    return data as SavedPrefs;
  } catch {
    return null;
  }
}

/**
 * Save changed choices on disk (`POST /api/prefs`). A 403 refreshes the CSRF token and tries once more. Never throws.
 */
export async function postPrefs(change: Partial<Omit<SavedPrefs, 'schema'>>): Promise<boolean> {
  const tab = getTab();
  if (!tab) return false;
  const send = async (): Promise<Response> =>
    fetch('/api/prefs', {
      method: 'POST',
      headers: { ...apiHeaders(tab, await csrfToken()), 'Content-Type': 'application/json' },
      body: JSON.stringify(change),
      credentials: 'same-origin',
      cache: 'no-store',
    });
  try {
    let res = await send();
    if (res.status === 403) {
      csrfCache = null;
      res = await send();
    }
    return res.status === 200;
  } catch {
    return false;
  }
}
