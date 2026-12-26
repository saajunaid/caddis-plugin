/**
 * "Since you last looked": what the page shows now against what it showed at the end of the last visit. Pure.
 * A step has no time of its own, so the old state is the one this device saw. Nothing is guessed.
 */
import { planStemOf } from '../../repo/roadmap';
import { STATUS_LABEL, type HubModel, type Status } from '../model';
import { itemHref, planHref } from '../route';
import type { StageId } from '../stages';
import { plural } from '../text';

/** The state of each step, pull request and waiting item, by id. */
export type Snapshot = Record<string, string>;

const stepId = (plan: string, key: string): string => `step:${plan}#${key}`;

/** A step that nobody works on now is still "in progress" in its plan, so a pause is no change. */
const written = (s: Status): Status => (s === 'pause' ? 'run' : s);

export const snapshotOf = (model: HubModel): Snapshot =>
  Object.fromEntries([
    ...model.plans.flatMap((p) => p.steps.map((s) => [stepId(p.id, s.key), written(s.status)])),
    ...model.prs.map((p) => [p.id, p.stage]),
    ...model.waiting.map((w) => [`wait:${w.id}`, 'you']),
  ]);

const PR_STATE: Record<StageId, string> = {
  plan: 'Not started', code: 'Code', tests: 'In tests', review: 'In review', merge: 'Ready to merge', prod: 'PROD', done: 'Merged',
};

export interface Change {
  id: string;
  tone: Status;
  title: string;
  label: string;
  at: string | null;
  /** The words of the old state. null: it is new. */
  from: string | null;
  to: string;
  href: string;
  kind: 'phase' | 'opened' | 'merged' | 'release' | 'waiting' | 'other';
  step?: { plan: string; key: string; from: Status; to: Status };
}

/** Times with and without milliseconds or an offset do not compare as text. No time: the oldest. */
const ms = (iso: string | null): number => (iso ? Date.parse(iso) : 0);

function stepChanges(base: Snapshot, model: HubModel): Change[] {
  const out: Change[] = [];
  for (const p of model.plans) {
    for (const s of p.steps) {
      const old = base[stepId(p.id, s.key)] as Status | undefined;
      if (old === undefined || old === written(s.status)) continue;
      out.push({
        id: stepId(p.id, s.key), tone: s.status, title: s.title, label: `${p.name}, step ${s.key}`, at: null, from: STATUS_LABEL[old],
        to: STATUS_LABEL[s.status], href: planHref(p.id, s.key), kind: s.status === 'done' ? 'phase' : 'other',
        step: { plan: p.id, key: s.key, from: old, to: s.status },
      });
    }
  }
  // A plan that is finished has left the list of plans, with all its steps.
  for (const d of model.donePlans) {
    const plan = `${d.repo}/${planStemOf(d.path)}`;
    const open = Object.entries(base).some(([id, status]) => id.startsWith(`step:${plan}#`) && status !== 'done');
    if (!open || model.plans.some((p) => p.id === plan)) continue;
    const at = d.closedAt === null ? null : new Date(d.closedAt * 1000).toISOString();
    out.push({ id: `plan:${plan}`, tone: 'done', title: d.title, label: 'Plan', at, from: 'Open', to: 'Done', href: '#/plans', kind: 'other' });
  }
  return out;
}

function prChanges(base: Snapshot, model: HubModel, since: string): Change[] {
  return model.prs.flatMap((p): Change[] => {
    const old = base[p.id] as StageId | undefined;
    const done = p.stage === 'done';
    if (old === p.stage) return [];
    // One that this device did not see is new only when its own time says so.
    const time = done ? p.times.merged : p.times.opened;
    if (old === undefined && (time === null ? done : ms(time) <= ms(since))) return [];
    return [{
      id: p.id, tone: done ? 'done' : p.stage === 'tests' ? 'run' : 'review', title: p.title, label: `#${p.number}${p.draft ? ', draft' : ''}`,
      at: p.times.merged ?? p.updatedAt, from: old === undefined ? null : PR_STATE[old], to: PR_STATE[p.stage],
      href: p.step ? planHref(p.step.plan, p.step.key) : p.url, kind: done ? 'merged' : old === undefined ? 'opened' : 'other',
    }];
  });
}

/** The changes, the newest first. Those with no time come last. */
export function changesSince(base: Snapshot, model: HubModel, since: string): Change[] {
  // A visit that never saw data gives nothing to compare with: else everything would be new.
  if (Object.keys(base).length === 0) return [];
  const out = [...stepChanges(base, model), ...prChanges(base, model, since)];
  for (const w of model.waiting) {
    if (base[`wait:${w.id}`] || (w.since !== null && ms(w.since) <= ms(since)) || out.some((c) => c.id === w.id)) continue;
    out.push({ id: w.id, tone: 'you', title: w.title, label: w.label, at: w.since, from: null, to: 'Needs you', href: itemHref(w.id), kind: 'waiting' });
  }
  for (const c of model.cards) {
    if (!c.id.startsWith('prod:') || c.status !== 'done' || c.changedAt === null || ms(c.changedAt) <= ms(since)) continue;
    out.push({ id: c.id, tone: 'done', title: c.title, label: 'Release', at: c.changedAt, from: null, to: 'Approved', href: c.href, kind: 'release' });
  }
  return out.sort((a, b) => ms(b.at) - ms(a.at));
}

const WORDS: [Change['kind'], (n: number) => string][] = [
  ['phase', (n) => `${plural(n, 'step')} done`],
  ['opened', (n) => `${plural(n, 'pull request')} opened`],
  ['merged', (n) => `${plural(n, 'pull request')} merged`],
  ['release', (n) => `${plural(n, 'release')} approved`],
  ['waiting', (n) => `${n} new for you`],
];

/** The words of the headline: two kinds at most, then the count of the rest. */
export function summary(changes: Change[]): string {
  const parts = WORDS.map(([kind, words]) => {
    const n = changes.filter((c) => c.kind === kind).length;
    return { n, text: n > 0 ? words(n) : '' };
  }).filter((p) => p.n > 0).slice(0, 2);
  if (parts.length === 0) return plural(changes.length, 'change');
  const rest = changes.length - parts.reduce((sum, p) => sum + p.n, 0);
  return [...parts.map((p) => p.text), ...(rest > 0 ? [`${rest} more`] : [])].join(', ');
}
