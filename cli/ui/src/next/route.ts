import { useEffect, useMemo, useState } from 'react';

/** Hash routes. A drawer (`stage`, `blocked`, `changes`, `hidden`) opens over Today, so its page is `today`. */
export type Page = 'today' | 'item' | 'plans' | 'plan' | 'notes' | 'learn';
export type Drawer = 'stage' | 'blocked' | 'changes' | 'hidden';
export interface Route {
  page: Page;
  drawer: Drawer | null;
  /** The parts after the name, decoded: `#/plan/<id>/<step>` gives `[id, step]`. */
  args: string[];
}

const PAGES: readonly string[] = ['today', 'item', 'plans', 'plan', 'notes', 'learn'];
const DRAWERS: readonly string[] = ['stage', 'blocked', 'changes', 'hidden'];

/** The guide that holds an anchor of the guide data (`g-<kind>-<name>`). */
function anchorParts(anchor: string): string[] {
  if (!anchor.startsWith('g-')) return ['learn', /^guide-(agents|skills|hooks|runtimes)$/.exec(anchor)?.[1] ?? 'commands'];
  const kind = anchor.split('-')[1];
  const guide = kind === 'agent' ? 'agents' : kind === 'hook' ? 'hooks' : kind === 'command' ? 'commands' : 'skills';
  // A hook entry has its place in the event behind its name: the event alone opens the first one.
  return ['learn', guide, guide === 'hooks' && !/-\d+$/.test(anchor) ? `${anchor}-0` : anchor];
}

/** An address of the hub as it was before: a bookmark opens the nearest page of this one. */
function fromOld(parts: string[]): string[] {
  const [head, a, b] = parts;
  if (head === 'inbox') return a ? ['item', a] : [];
  if (head === 'overview' || head === 'benchmarks') return [];
  if (head === 'activity') return ['changes'];
  if (head === 'repo') return b === 'sessions' ? [] : ['plans'];
  if (head !== 'guide') return parts;
  if (a === 'wall') return ['learn', 'wall-poster'];
  if (a === 'map') return ['learn', 'map'];
  if (a !== 'details') return ['learn', 'at-a-glance'];
  return b ? anchorParts(b) : ['learn', 'commands'];
}

export function parseRoute(hash: string): Route {
  let parts: string[];
  try {
    parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  } catch {
    parts = [];
  }
  const [head = 'today', ...args] = fromOld(parts);
  if (DRAWERS.includes(head)) return { page: 'today', drawer: head as Drawer, args };
  return PAGES.includes(head) ? { page: head as Page, drawer: null, args } : { page: 'today', drawer: null, args: [] };
}

const href = (...parts: string[]): string => `#/${parts.map(encodeURIComponent).join('/')}`;
export const itemHref = (id: string): string => href('item', id);
export const planHref = (id: string, step?: string): string => (step === undefined ? href('plan', id) : href('plan', id, step));
export const stageHref = (stage: string): string => href('stage', stage);
export const guideAnchorHref = (anchor: string): string => href(...anchorParts(anchor));

/** The attributes of a link that leaves the hub. */
export const outside = (to: string): { target?: string; rel?: string } =>
  to.startsWith('#') ? {} : { target: '_blank', rel: 'noreferrer noopener' };

export const go = (to: string): void => {
  window.location.hash = to;
};
/** Change the page with no new entry in the history, for J and K on the item page. */
export const replace = (to: string): void => window.location.replace(to);

export function useRoute(): Route {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const on = (): void => setHash(window.location.hash);
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return useMemo(() => parseRoute(hash), [hash]);
}
