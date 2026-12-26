/**
 * The last visit of this device. A visit ends after 30 minutes without the page in front. The new visit compares
 * with what the old one saw last. The first visit has nothing to compare with, so nothing is marked as new.
 */
import { useEffect, useState } from 'react';
import { browserStore, readJson, writeJson, type Store } from '../../inbox/store';
import type { HubModel } from '../model';
import { snapshotOf, type Snapshot } from './changes';

export const SEEN_KEY = 'caddis-next-visit';
export const VISIT_GAP_MS = 30 * 60_000;
const TICK_MS = 30_000;

export interface Visit {
  /** When the page was last in front (ms). */
  front: number;
  /** When the visit before this one ended (ms). null: this is the first visit. */
  seen: number | null;
  /** What the visit before this one saw last. */
  base: Snapshot;
  /** What this visit saw last. */
  last: Snapshot;
}

export function readVisit(store: Store | null = browserStore()): Visit | null {
  const v = readJson(SEEN_KEY, store) as Partial<Visit> | null;
  if (!v || typeof v.front !== 'number') return null;
  return { front: v.front, seen: typeof v.seen === 'number' ? v.seen : null, base: v.base ?? {}, last: v.last ?? {} };
}

/** The visit at time `now`, when the page is in front. */
export function nextVisit(old: Visit | null, now: number): Visit {
  if (!old) return { front: now, seen: null, base: {}, last: {} };
  if (now - old.front <= VISIT_GAP_MS) return { ...old, front: now };
  return { front: now, seen: old.front, base: old.last, last: old.last };
}

export interface Seen {
  /** The ISO time of the last visit, or null for none. */
  seenAt: string | null;
  /** What that visit saw last. */
  base: Snapshot;
}

/**
 * The last visit and what it saw, both from one `nextVisit` result: a tab that opens in the background has not
 * written its visit yet. It also records what the page shows now.
 */
export function useSeenAt(model: HubModel | null): Seen {
  const [visit, setVisit] = useState(() => nextVisit(readVisit(), Date.now()));
  useEffect(() => {
    const touch = (): void => {
      if (document.visibilityState === 'hidden') return;
      const next = nextVisit(readVisit(), Date.now());
      // With a source that does not answer, a thing that is missing now was still seen.
      if (model) next.last = model.gaps.length > 0 ? { ...next.last, ...snapshotOf(model) } : snapshotOf(model);
      writeJson(SEEN_KEY, next, browserStore());
      setVisit((old) => (old.seen === next.seen ? old : next));
    };
    touch();
    const id = window.setInterval(touch, TICK_MS);
    document.addEventListener('visibilitychange', touch);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', touch);
    };
  }, [model]);
  return { seenAt: visit.seen === null ? null : new Date(visit.seen).toISOString(), base: visit.base };
}
