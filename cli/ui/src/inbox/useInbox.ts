import { useEffect, useMemo, useState } from 'react';
import type { HubState } from '../types';
import { deriveInbox, reconcile, withFrozen, type History, type InboxItem, type InboxModel } from './derive';
import { loadHistory, saveHistory } from './store';

export interface InboxApi {
  model: InboxModel;
}

const EMPTY: InboxModel = {
  items: [],
  tiles: { waitingOnYou: 0, blockedMerges: 0, inQueue: 0, workingSessions: 0, lastDeploy: null },
};

/** One place for the derived items and the resolved history. */
export function useInbox(state: HubState | null, nowMs: number): InboxApi {
  const live = useMemo(() => (state ? deriveInbox(state, nowMs) : EMPTY), [state, nowMs]);
  const [history, setHistory] = useState<History>(() => loadHistory());
  // Items of a failing or stale source stay open (marked stale) until the source is back.
  const model = useMemo<InboxModel>(() => {
    if (!state) return live;
    const items = withFrozen(history.open, live.items, state);
    const count = (f: (i: InboxItem) => boolean): number => items.filter(f).length;
    return {
      items,
      tiles: {
        ...live.tiles,
        waitingOnYou: count((i) => i.folder === 'needs'),
        blockedMerges: count((i) => i.kind === 'blocked-merge'),
      },
    };
  }, [state, live, history.open]);

  // Only reconcile against real data: before the first state, an empty list would resolve nothing anyway.
  useEffect(() => {
    if (!state) return;
    setHistory((prev) => {
      const next = reconcile(prev, withFrozen(prev.open, live.items, state), Date.now());
      saveHistory(next);
      return next;
    });
  }, [state, live]);

  return { model };
}

export type { InboxItem };
