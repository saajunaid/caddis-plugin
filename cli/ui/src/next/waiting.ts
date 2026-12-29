import { deriveInbox, emptyHistory, reconcile, withFrozen } from '../inbox/derive';
import type { HubState } from '../types';
import { itemHref } from './href';
import { buildModel } from './model';

/** One waiting item for waiting.json, with no React so the hub can run it. */
export interface WaitLine {
  id: string;
  kind: string;
  label: string;
  title: string;
  repo: string;
  href: string;
}

const MAX_LINES = 50;

export function createWaitingReader(): (state: HubState, hiddenMarks: ReadonlySet<string>, now: number) => WaitLine[] {
  let history = emptyHistory();
  return (state, hiddenMarks, now) => {
    const items = withFrozen(history.open, deriveInbox(state, now).items, state);
    history = reconcile(history, items, now);
    return buildModel(state, items, now, {}, hiddenMarks)
      .waiting.slice(0, MAX_LINES)
      .map((w) => ({
        id: w.id,
        kind: w.kind,
        label: w.label,
        title: w.title,
        repo: w.repo,
        href: itemHref(w.id),
      }));
  };
}
