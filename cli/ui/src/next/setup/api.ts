/** Calls of the `/api/setup` routes (`hub/setup.ts`). Imports types only so no Node module enters the bundle. */
import type { SetupAgent, SetupTool, SetupView } from '../../../../src/hub/setup.js';
import { ApiError, apiHeaders, getSession, getTab } from '../../api';

export type { SetupAgent, SetupTool, SetupView };

export interface ScanResult {
  schema: 1;
  root: string | null;
  repos: string[];
}

export const MAX_PATHS = 50;
export const MAX_REPOS = 200;

export const SIGNED_OUT = 'Signed out. Run caddis hub open.';
const REASON: Record<string, string> = {
  sign_in_again: 'Open the hub again to sign in, then try once more.',
  unauthorized: SIGNED_OUT,
  busy: 'Another install is running. Wait until it finishes.',
  nothing_to_do: 'Nothing needs to be installed for this agent right now.',
  already_there: 'Python is already installed on this computer.',
  not_supported: 'The hub can install Python on Windows only.',
  bad_path: 'Enter a full folder path on a local drive, such as C:\\Projects.',
  not_a_folder: 'That path is not a folder on this computer.',
  not_a_project: 'One of those folders is not a git project of yours.',
  bad_request: 'The hub could not use that request.',
  bad_json: 'The hub could not read that request.',
  json_only: 'The hub could not read that request.',
  body_too_large: 'That request is too large.',
  write_failed: 'The hub could not save this change on disk.',
  bad_csrf: 'The hub refused the request. Open the hub again and try once more.',
  bad_origin: 'The hub refused the request. Open the hub again and try once more.',
  bad_host: 'The hub refused the request. Open the hub again and try once more.',
};

let csrf: string | null = null;

export function resetSetupCsrf(): void {
  csrf = null;
}

async function call<T>(method: 'GET' | 'POST', path: string, body?: Record<string, unknown>): Promise<T> {
  const tab = getTab();
  if (!tab) throw new Error(SIGNED_OUT);
  const send = async (): Promise<Response> => {
    if (method !== 'GET' && !csrf) csrf = (await getSession()).csrf_token;
    const headers = apiHeaders(tab, method === 'GET' ? undefined : csrf!);
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    return fetch(path, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
    });
  };
  let res: Response;
  let data: T & { error?: string };
  try {
    res = await send();
    data = (await res.json().catch(() => ({}))) as T & { error?: string };
    // A 403 can be an old CSRF token after a hub restart, except sign_in_again which needs a fresh login.
    if (res.status === 403 && method !== 'GET' && data.error !== 'sign_in_again') {
      csrf = null;
      res = await send();
      data = (await res.json().catch(() => ({}))) as T & { error?: string };
    }
  } catch (e) {
    throw new Error(e instanceof ApiError && e.status === 401 ? SIGNED_OUT : 'The hub did not answer.');
  }
  if (!res.ok) {
    throw new Error(REASON[data.error ?? ''] ?? (res.status === 401 ? SIGNED_OUT : `The hub answered ${res.status}.`));
  }
  return data;
}

export const getSetup = (fresh = false): Promise<SetupView> => call('GET', fresh ? '/api/setup?fresh=1' : '/api/setup');

export const scanSetupRepos = (root: string): Promise<ScanResult> => {
  const trimmed = root.trim();
  return call('GET', trimmed ? `/api/setup/scan?root=${encodeURIComponent(trimmed)}` : '/api/setup/scan');
};

export const installAgent = (agent: string): Promise<{ schema: 1; running: string }> =>
  call('POST', '/api/setup/install', { agent });

export const installPython = (): Promise<{ schema: 1; running: string }> =>
  call('POST', '/api/setup/python', {});

export async function addSetupRepos(paths: string[]): Promise<string[]> {
  let latest: string[] | null = null;
  for (let i = 0; i < paths.length; i += MAX_PATHS) {
    const part = paths.slice(i, i + MAX_PATHS);
    try {
      latest = (await call<{ repos: string[] }>('POST', '/api/setup/repos', { paths: part })).repos;
    } catch (e) {
      throw latest ? new Error(`${(e as Error).message} Some projects are added already.`) : e;
    }
  }
  return latest ?? [];
}
