/** The calls of the notes routes (hub/notes.ts). A write sends the CSRF and tab headers, as every action does. */
import { useCallback, useEffect, useState } from 'react';
import type { Note, NoteList } from '../../../../src/hub/notes.js';
import { ApiError, apiHeaders, getSession, getTab } from '../../api';

export type { Note, NoteList };
export type NoteInput = Partial<Pick<Note, 'text' | 'done' | 'repo' | 'plan'>>;

export const MAX_NOTE_BYTES = 20 * 1024;
export const textBytes = (text: string): number => new Blob([text]).size;

const SIGNED_OUT = 'Signed out. Run caddis hub open.';
const REASON: Record<string, string> = {
  note_too_large: 'The note is larger than 20 KB.',
  empty_note: 'The note is empty.',
  not_found: 'This note is not there any more.',
  not_a_plain_file: 'The file of this note is a link, so the hub leaves it alone.',
  notes_folder_is_not_a_folder: 'The notes folder is a link or a file, so the hub leaves it alone.',
  unauthorized: SIGNED_OUT,
};

let csrf: string | null = null;

async function call<T>(method: string, path: string, body?: NoteInput): Promise<T> {
  const tab = getTab();
  if (!tab) throw new Error(SIGNED_OUT);
  const send = async (): Promise<Response> => {
    if (method !== 'GET' && !csrf) csrf = (await getSession()).csrf_token;
    const headers = apiHeaders(tab, method === 'GET' ? undefined : csrf!);
    if (body) headers['Content-Type'] = 'application/json';
    return fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined, credentials: 'same-origin', cache: 'no-store' });
  };
  let res: Response;
  try {
    res = await send();
    // A 403 can be an old CSRF token, after a restart of the hub.
    if (res.status === 403 && method !== 'GET') {
      csrf = null;
      res = await send();
    }
  } catch (e) {
    // The call for the token can say that the session is over.
    throw new Error(e instanceof ApiError && e.status === 401 ? SIGNED_OUT : 'The hub did not answer.');
  }
  const data = (await res.json().catch(() => ({}))) as T & { error?: string };
  if (!res.ok) throw new Error(REASON[data.error ?? ''] ?? `The hub answered ${res.status}.`);
  return data;
}

/** The items that the owner put away are notes in a store of their own. */
export type Store = 'notes' | 'hidden';
const at = (id: string, store: Store = 'notes'): string => `/api/${store}/${encodeURIComponent(id)}`;
export const getNotes = (store: Store = 'notes'): Promise<NoteList> => call('GET', `/api/${store}`);
export const addNote = (input: NoteInput, store: Store = 'notes'): Promise<unknown> => call('POST', `/api/${store}`, input);
export const changeNote = (id: string, input: NoteInput): Promise<unknown> => call('PUT', at(id), input);
export const deleteNote = (id: string, store: Store = 'notes'): Promise<unknown> => call('DELETE', at(id, store));
export const restoreNote = (id: string): Promise<unknown> => call('POST', `${at(id)}/restore`);

export interface Notes {
  /** null until the first read. */
  list: NoteList | null;
  error: string | null;
  reload: () => Promise<void>;
  /** Do one write and read the list again. False: it did not work, and `error` says why. */
  run: (work: () => Promise<unknown>) => Promise<boolean>;
}

const reason = (e: unknown): string => (e instanceof Error ? e.message : String(e));

export function useNotes(store: Store = 'notes'): Notes {
  const [list, setList] = useState<NoteList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      const next = await getNotes(store);
      setList(next);
      setError(null);
    } catch (e) {
      setError(reason(e));
    }
  }, [store]);
  useEffect(() => void reload(), [reload]);
  const run = useCallback(
    async (work: () => Promise<unknown>) => {
      try {
        await work();
      } catch (e) {
        setError(reason(e));
        return false;
      }
      await reload();
      return true;
    },
    [reload],
  );
  return { list, error, reload, run };
}
