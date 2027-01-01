import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { Release } from '../../../src/hub/prod.js';
import { postAction } from '../api';
import { useActions } from '../actions/useActions';
import { useInbox } from '../inbox/useInbox';
import { tryCopy } from '../shell/clipboard';
import type { HubState } from '../types';
import { useHubState, type HubStateResult } from '../useHubState';
import { answerNote, buildModel, type Approved, type HubModel, type WaitItem } from './model';
import { addNote, deleteNote, useNotes } from './notes/api';
import { useNews, useNotices, type Notices } from './notices';
import { usePrefs, type Prefs } from './prefs';
import type { Snapshot } from './replay/changes';
import { useSeenAt } from './replay/seen';
import { go, itemHref, replace, useRoute, type Route } from './route';
import { inApp } from './savedPrefs';

/** The PROD answer in progress. "Approved" is not a step: it exists only after the server said so (`model.cards`). */
export type ProdStep =
  | { id: string; step: 'checking' }
  | { id: string; step: 'confirm'; release: Release; shownAt: number }
  | { id: string; step: 'approving'; release: Release }
  | { id: string; step: 'refused'; reason: string };

export interface Hub {
  /** The raw state, for data that the model does not hold yet (guide, sessions, spend). */
  state: HubState;
  model: HubModel;
  now: number;
  /** The last read failed: the page shows the data of `model.readAt`. */
  offline: boolean;
  refresh: () => void;
  route: Route;
  prefs: Prefs;
  setPrefs: (change: Partial<Prefs>) => void;

  /** The item in the top panel and on the item page. null: nothing needs the owner, and nothing was chosen. */
  selected: WaitItem | null;
  /** The items that J and K walk: what needs the owner, then the older ones while their group is open. */
  list: WaitItem[];
  olderOpen: boolean;
  setOlderOpen: (open: boolean) => void;
  /** Put an older item away, in this hub only. `false`: show it again. */
  hide: (item: WaitItem, away: boolean) => Promise<void>;
  select: (id: string) => void;
  /** Go to the next (1) or the previous (-1) item. */
  step: (by: 1 | -1) => void;
  /** Press answer number `index` of the selected item. */
  answer: (index: number) => void;
  prod: ProdStep | null;
  confirmProd: () => void;
  cancelProd: () => void;
  /** What happened to the last answer of an item, or null. */
  noteOf: (item: WaitItem) => { text: string; tone: string } | null;

  /** A moment of the past (ms) that the pipeline shows, for Replay. null: now. No answer can be given in the past. */
  at: number | null;
  setAt: (at: number | null) => void;
  /** When the owner last looked (ISO). Cards that changed later have a dot. null: no dots. */
  seenAt: string | null;
  /** What the visit of `seenAt` saw last. */
  seenBase: Snapshot;
  /** The release that was approved just now: the pipeline plays its moment once. */
  moment: string | null;
  endMoment: () => void;
  toast: Toast | null;
  notices: Omit<Notices, 'toggle'> & { toggle: () => void };
}
type Toast = { text: string; undo?: () => void };

const Context = createContext<Hub | null>(null);

export function useHub(): Hub {
  const hub = useContext(Context);
  if (!hub) throw new Error('useHub needs HubProvider');
  return hub;
}

/** A double click must not confirm: the second button takes no press in this time. */
export const CONFIRM_GUARD_MS = 400;
const TOAST_MS = 6000;
const CLOCK_MS = 30_000;

function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), CLOCK_MS);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

/** The two steps of a release: check, then confirm the same run and commit. The server repeats every check. */
function useProd(refresh: () => void, onApproved: (item: WaitItem, at: string) => void) {
  const [prod, setProd] = useState<ProdStep | null>(null);
  const busy = useRef(false);

  const send = useCallback(
    async (item: WaitItem, release: Release | null): Promise<void> => {
      if (busy.current || item.runId === null) return;
      busy.current = true;
      const run = { repo: item.repo, run_id: item.runId };
      setProd(release ? { id: item.id, step: 'approving', release } : { id: item.id, step: 'checking' });
      const r = await postAction(release ? { ...run, action: 'approve_prod', head_sha: release.head_sha } : { ...run, action: 'check_prod' })
        .catch(() => ({ ok: false as const, reason: 'The hub did not answer. Open the run to see its state.' }));
      busy.current = false;
      if (!r.ok) {
        setProd({ id: item.id, step: 'refused', reason: r.reason });
        refresh();
      } else if (release) {
        setProd(null);
        onApproved(item, r.request.created_at || new Date().toISOString());
        refresh();
      } else {
        const found = (r.request as { release?: Release }).release;
        setProd(found?.head_sha
          ? { id: item.id, step: 'confirm', release: found, shownAt: performance.now() }
          : { id: item.id, step: 'refused', reason: 'The hub did not say which commit goes live. Try again.' });
      }
    },
    [refresh, onApproved],
  );
  /** Leave the question. A request that is on its way goes on. */
  const cancel = useCallback(() => setProd((p) => (p?.step === 'approving' || p?.step === 'checking' ? p : null)), []);
  return { prod, send, cancel };
}

export function HubProvider({ children, fallback }: { children: ReactNode; fallback: (r: HubStateResult) => JSX.Element }): JSX.Element {
  const notices = useNotices();
  const result = useHubState(notices.on && !inApp());
  const { state, error, refresh } = result;
  const now = useNow();
  const route = useRoute();
  const [prefs, setPrefs] = usePrefs();
  const act = useActions(refresh);
  const inbox = useInbox(state, now);
  const [approved, setApproved] = useState<Approved>({});
  const [chosen, setChosen] = useState<string | null>(null);
  const [at, setAt] = useState<number | null>(null);
  const [moment, setMoment] = useState<string | null>(null);
  const [toast, setToast] = useState<Toast | null>(null);
  /** null: the owner did not press the fold, so it is open only for a chosen item in it. */
  const [fold, setFold] = useState<boolean | null>(null);
  const away = useNotes('hidden');

  const items = inbox.model.items;
  const marks = useMemo(() => new Set(away.list?.notes.map((n) => n.text)), [away.list]);
  const model = useMemo(() => (state ? buildModel(state, items, now, approved, marks) : null), [state, items, now, approved, marks]);
  const { seenAt, base: seenBase } = useSeenAt(model);
  useNews(notices.on, model?.waiting ?? null, error);

  // An approved release that left the list can come back: somebody ran the same run again. Then it waits again.
  useEffect(() => {
    const left = Object.keys(approved).filter((id) => !approved[id]!.left && !items.some((i) => i.id === id));
    if (left.length > 0) setApproved((old) => ({ ...old, ...Object.fromEntries(left.map((id) => [id, { ...old[id]!, left: true }])) }));
  }, [items, approved]);

  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), TOAST_MS);
    return () => window.clearTimeout(id);
  }, [toast]);

  const onApproved = useCallback((item: WaitItem, time: string) => {
    const title = item.title.replace(/^Release “(.*)” to PROD$/, '$1');
    // The moment plays in the pipeline, so the item page gives way to Today.
    if (window.location.hash.startsWith('#/item/')) go('#/today');
    setApproved((old) => ({ ...old, [item.id]: { title, repo: item.repo, at: time } }));
    setMoment(item.id);
    setToast({ text: `Release approved: ${title}. It runs now.` });
  }, []);
  const { prod, send, cancel } = useProd(refresh, onApproved);

  const waiting = model?.waiting ?? [];
  const older = model?.older ?? [];
  const onItem = route.page === 'item';
  const wanted = onItem ? (route.args[0] ?? null) : chosen;
  const inOlder = older.some((w) => w.id === wanted);
  const olderOpen = fold ?? inOlder;
  const setOlderOpen = (open: boolean): void => {
    setFold(open);
    if (!open && !waiting.some((w) => w.id === chosen)) setChosen(null);
  };
  // The item page keeps its item in the list, also with the fold closed.
  const list = olderOpen || (onItem && inOlder) ? [...waiting, ...older] : waiting;
  const found = list.findIndex((w) => w.id === wanted);
  // An answered item leaves the list: the one that takes its place comes forward. An item page says that it is answered.
  const lastIndex = useRef(0);
  // With nothing chosen, an older item never comes forward by itself.
  const index = found >= 0 ? found : wanted === null ? Math.min(0, waiting.length - 1) : Math.min(lastIndex.current, list.length - 1);
  useEffect(() => {
    if (found >= 0) lastIndex.current = found;
  }, [found]);
  const selected = onItem && found < 0 ? (model?.hidden.find((w) => w.id === wanted) ?? null) : (list[index] ?? null);

  const select = (id: string): void => {
    if (id !== prod?.id) cancel();
    setChosen(id);
    if (onItem) replace(itemHref(id));
  };
  const step = (by: 1 | -1): void => {
    const next = onItem && found < 0 ? null : list[index + by];
    if (next) select(next.id);
  };
  /** The items with a change on its way: a second click does nothing. */
  const hiding = useRef(new Set<string>());
  const hide = async (item: WaitItem, put: boolean): Promise<void> => {
    if (hiding.current.has(item.id)) return;
    hiding.current.add(item.id);
    const notes = away.list?.notes.filter((n) => n.text === item.mark) ?? [];
    const ok = await away.run(() => (put ? addNote({ text: item.mark, repo: item.repo }, 'hidden') : Promise.all(notes.map((n) => deleteNote(n.id, 'hidden')))));
    hiding.current.delete(item.id);
    if (!ok) setToast({ text: 'It did not work: the hub could not save this.' });
    else setToast(put ? { text: 'Hidden here only. Nothing is deleted.', undo: () => void hideNow.current(item, false) } : { text: 'It is in the list again.' });
  };
  /** "Undo" comes after the next read, so it needs the list of that moment. */
  const hideNow = useRef(hide);
  hideNow.current = hide;
  const answer = (i: number): void => {
    const a = selected?.answers[i];
    if (!selected || !a || at !== null) return;
    if (a.kind === 'prod') void send(selected, null);
    else if (a.kind === 'act') act.run(a.spec);
    else if (a.kind === 'open' && /^https?:/.test(a.href)) window.open(a.href, '_blank', 'noopener,noreferrer');
    else if (a.kind === 'copy') void tryCopy(a.text).then((ok) => setToast({ text: !ok ? 'The browser did not allow the copy.' : selected.kind === 'waiting' ? `Copied: ${a.text}` : 'Copied. Paste it in a chat.' }));
    else if (a.kind === 'skip') {
      const next = list[index + 1] ?? list[0];
      if (next) select(next.id);
    }
  };
  const confirmProd = (): void => {
    if (prod?.step !== 'confirm' || selected?.id !== prod.id || at !== null || performance.now() - prod.shownAt < CONFIRM_GUARD_MS) return;
    void send(selected, prod.release);
  };

  if (!state || !model || error === 'unauthorized' || error === 'restarted') return fallback(result);
  const hub: Hub = {
    state, model, now, offline: error === 'network', refresh, route, prefs, setPrefs, selected, list, olderOpen, setOlderOpen, hide, select, step, answer,
    prod, confirmProd, cancelProd: cancel, noteOf: (item) => answerNote(state, item, act.local), at, setAt, seenAt, seenBase,
    moment, endMoment: () => setMoment(null), toast,
    notices: { ...notices, toggle: () => void notices.toggle(waiting).then((text) => setToast({ text })) },
  };
  return <Context.Provider value={hub}>{children}</Context.Provider>;
}
