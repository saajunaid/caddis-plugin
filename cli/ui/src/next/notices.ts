import { useCallback, useEffect, useState } from 'react';
import { browserStore, loadIdSet, readJson, saveIdSet, writeJson } from '../inbox/store';
import type { HubStateResult } from '../useHubState';
import type { WaitItem } from './model';
import { go, itemHref } from './route';
import { repoName } from './text';

/** Notices of the browser for new things that need the owner. The hub has a new address at each start, so the choice ends then. */
export interface Notices {
  supported: boolean;
  on: boolean;
  /** Turn it on or off. What already waits then is not news. Gives the line to show to the owner. */
  toggle: (waiting: WaitItem[]) => Promise<string>;
}
const ON_KEY = 'caddis-next-notices';
const TOLD_KEY = 'caddis-next-told';
const MAX_LINES = 4;

const supported = (): boolean => 'Notification' in window;
const stored = (): boolean => supported() && Notification.permission === 'granted' && readJson(ON_KEY, browserStore()) === true;

/** False when the browser refuses. `stay`: the notice stays until the owner closes it, where the browser can do that. */
function show(title: string, body: string, tag: string, to: string | null, stay = false): boolean {
  try {
    const notice = new Notification(title, { body, tag, requireInteraction: stay });
    notice.onclick = () => {
      window.focus();
      if (to) go(to);
      notice.close();
    };
    return true;
  } catch {
    return false;
  }
}

/** One notice for all that is new since the last read. An item that went away and comes back is new again. */
export function tell(waiting: WaitItem[]): void {
  const told = loadIdSet(TOLD_KEY);
  const fresh = waiting.filter((w) => !told.has(w.id));
  saveIdSet(TOLD_KEY, new Set(waiting.map((w) => w.id)));
  const [first] = fresh;
  if (!first) return;
  const stay = fresh.some((w) => w.kind === 'prod');
  if (fresh.length === 1) show(`${first.label}: ${repoName(first.repo)}`, first.title, first.id, itemHref(first.id), stay);
  else show(`${fresh.length} new things need you`, fresh.slice(0, MAX_LINES).map((w) => w.title).join('\n'), first.id, '#/today', stay);
}

export function useNotices(): Notices {
  const [on, setOn] = useState(stored);
  const toggle = useCallback(async (waiting: WaitItem[]): Promise<string> => {
    const save = (next: boolean): void => {
      writeJson(ON_KEY, next, browserStore());
      setOn(next);
    };
    if (on) {
      save(false);
      return 'Notices are off.';
    }
    if ((await Notification.requestPermission()) !== 'granted') return 'The browser does not allow notices from this page. Allow them in its site settings, then try again.';
    if (!show('caddis hub', 'Notices are on. Keep this tab open.', 'caddis-on', null)) return 'This browser cannot show notices from a page.';
    saveIdSet(TOLD_KEY, new Set(waiting.map((w) => w.id)));
    save(true);
    return 'Notices are on while this tab is open. After an update of the hub, turn them on again.';
  }, [on]);

  return { supported: supported(), on, toggle };
}

/** Runs after each read that changed what waits. */
export function useNews(on: boolean, waiting: WaitItem[] | null, error: HubStateResult['error']): void {
  const ids = waiting?.map((w) => w.id).join('\n');
  useEffect(() => {
    if (on && waiting) tell(waiting);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [on, ids]);
  useEffect(() => {
    if (on && error === 'restarted') show('The hub started again', 'This tab gives no more notices. Open the hub again and turn them on.', 'caddis-restart', null, true);
  }, [on, error]);
}
