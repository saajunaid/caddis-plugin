import { ACTION_LABEL, type ActionName } from '../../actions/model';
import { repoLabel } from '../../inbox/derive';
import type { HubState } from '../../types';
import type { HubModel, PlanView, PrView, Status, StepView, WaitItem } from '../model';
import { planHref } from '../route';
import { prNote, STAGES, type StageId } from '../stages';
import { clockText, dayText } from '../text';
import type { PipeCard, StageDef } from '../today/Pipeline';

/** What the plan pages derive from the model. Pure. */

export interface Step extends StepView {
  /** The state on the page: a step whose pull request waits for the owner waits for the owner. */
  now: Status;
  waits: WaitItem | null;
  /** The pull requests of the step that the hub holds. */
  pulls: PrView[];
}

export function stepsOf(plan: PlanView, model: HubModel): Step[] {
  return plan.steps.map((s) => {
    const pulls = model.prs.filter((p) => p.repo === plan.repo && s.prs.includes(p.number));
    const waits = model.waiting.find((w) => pulls.some((p) => p.id === w.id)) ?? null;
    return { ...s, pulls, waits, now: waits ? 'you' : s.status };
  });
}

/** The order of the segments of a bar. */
export const ORDER: Status[] = ['done', 'review', 'run', 'you', 'pause', 'block', 'todo'];
export type Counts = Record<Status, number>;

export function tally(steps: Step[]): Counts {
  const counts: Counts = { done: 0, review: 0, run: 0, you: 0, pause: 0, block: 0, todo: 0 };
  for (const s of steps) counts[s.now] += 1;
  return counts;
}

export const addCounts = (all: Counts[]): Counts =>
  all.reduce((sum, c) => {
    for (const k of ORDER) sum[k] += c[k];
    return sum;
  }, tally([]));

/** "2 running", "1 waits for you": the open states of a plan, in words. */
export function flags(c: Counts): [Status, string][] {
  const words: [Status, string][] = [
    ['run', 'running'],
    ['review', 'in review'],
    ['you', c.you === 1 ? 'waits for you' : 'wait for you'],
    ['pause', 'paused'],
    ['block', 'blocked'],
  ];
  return words.filter(([k]) => c[k] > 0).map(([k, word]) => [k, `${c[k]} ${word}`]);
}

/** The step that a plan is about now: what waits, then what is in review or runs, then the first that is not done. */
export function currentStep(steps: Step[]): Step | null {
  for (const status of ['you', 'review', 'run', 'pause', 'block', 'todo'] as const) {
    const found = steps.find((s) => s.now === status);
    if (found) return found;
  }
  return null;
}

// ---- the pipeline of one plan ----

/** A plan has no release stage: releases belong to a repo, not to a step. */
export const PLAN_STAGES: StageDef[] = STAGES.filter((s) => s.id !== 'prod').map((s) => (s.id === 'done' ? { ...s, name: 'Done' } : s));

function stageFor(s: Step, open: PrView | undefined): StageId {
  if (s.now === 'done') return 'done';
  if (open) return open.stage;
  if (s.now === 'run' || s.now === 'pause') return 'code';
  return s.now === 'review' || s.now === 'you' ? 'review' : 'plan';
}

export function planCards(plan: PlanView, steps: Step[]): PipeCard[] {
  const cards = steps.map((s): PipeCard => {
    const open = s.pulls.find((p) => p.stage !== 'done');
    const numbers = s.prs.map((n) => `#${n}`).join(', ');
    const sub = s.why ?? (open ? `#${open.number}: ${prNote(open)}` : numbers || s.note || s.tracker);
    return {
      id: `step:${plan.id}#${s.key}`,
      stage: stageFor(s, open),
      status: s.now,
      label: `Phase ${s.key}`,
      title: s.title,
      sub,
      changedAt: null,
      href: planHref(plan.id, s.key),
      checks: open && s.now !== 'done' ? open.checks : null,
      times: null,
    };
  });
  // In "Done" the last step stands in front.
  return [...cards.filter((c) => c.stage !== 'done'), ...cards.filter((c) => c.stage === 'done').reverse()];
}

// ---- the time bars ----

/** `sx`: the pull request was open, and the hub does not know in which stage. */
export type Tone = 's1' | 's2' | 's3' | 'sx';
export const TONE_WORD: Record<Tone, string> = { s1: 'Tests', s2: 'Review', s3: 'Merge', sx: 'Open, stage not known' };

export interface Bar {
  segments: { from: number; to: number; tone: Tone }[];
  merged: number[];
}

const time = (iso: string | null): number | null => (iso && Number.isFinite(Date.parse(iso)) ? Date.parse(iso) : null);

export function barOf(pulls: PrView[], now: number): Bar {
  const bar: Bar = { segments: [], merged: [] };
  for (const pr of pulls) {
    const opened = time(pr.times.opened);
    const merged = time(pr.times.merged);
    if (merged !== null) bar.merged.push(merged);
    if (opened === null) continue;
    let from = opened;
    const until = (to: number | null, tone: Tone): void => {
      if (to === null || to <= from) return;
      bar.segments.push({ from, to, tone });
      from = to;
    };
    const green = time(pr.times.testsGreen);
    const reviewed = time(pr.times.reviewed);
    until(green, 's1');
    until(reviewed, 's2');
    const open: Tone = pr.stage === 'tests' ? 's1' : 's2';
    until(merged ?? now, reviewed !== null ? 's3' : merged === null ? open : green !== null ? 's2' : 'sx');
  }
  return bar;
}

export interface Timeline {
  from: number;
  to: number;
  bars: Map<string, Bar>;
}

/** null: the hub knows no time of this plan, so the page draws no bars. */
export function timeline(steps: Step[], now: number): Timeline | null {
  const bars = new Map(steps.map((s) => [s.key, barOf(s.pulls, now)]));
  const points = [...bars.values()].flatMap((b) => [...b.merged, ...b.segments.flatMap((x) => [x.from, x.to])]);
  if (points.length === 0) return null;
  const from = Math.min(...points);
  return { from, to: Math.max(...points, from + 3_600_000), bars };
}

export const percent = (line: Pick<Timeline, 'from' | 'to'>, at: number): number =>
  Math.round((1000 * (at - line.from)) / (line.to - line.from)) / 10;

const THREE_DAYS_MS = 72 * 3_600_000;

/** One day: clock times at the start, the middle and the end. Longer: only the two ends, so the words never meet. */
export function axisOf(line: Pick<Timeline, 'from' | 'to'>): { at: number; label: string }[] {
  const oneDay = new Date(line.from).toDateString() === new Date(line.to).toDateString();
  const marks = oneDay ? [line.from, (line.from + line.to) / 2, line.to] : [line.from, line.to];
  return marks.map((at) => {
    const iso = new Date(at).toISOString();
    if (oneDay) return { at, label: clockText(iso) };
    return { at, label: line.to - line.from < THREE_DAYS_MS ? `${dayText(iso)}, ${clockText(iso)}` : dayText(iso) };
  });
}

export function barLabel(s: Step): string {
  if (s.pulls.length === 0) return 'No times known';
  return s.pulls
    .map((p) => (p.times.merged ? `#${p.number} merged ${dayText(p.times.merged)}` : `#${p.number} open${p.times.opened ? ` since ${dayText(p.times.opened)}` : ''}`))
    .join(', ');
}

// ---- what the owner decided ----

export interface Decision {
  at: string;
  title: string;
  text: string | null;
}

/** The owner's clicks in the hub on the pull requests of this plan, newest first. `plan.decisions` is the plan file's list. */
export function decisionsOf(plan: PlanView, state: HubState): Decision[] {
  const repo = state.repos.find((r) => repoLabel(r) === plan.repo);
  const prs = new Set(plan.steps.flatMap((s) => s.prs));
  return (state.audit ?? [])
    .filter((a) => repo?.repo_id && a.repo === repo.repo_id && a.pr !== null && prs.has(a.pr))
    .filter((a) => Object.hasOwn(ACTION_LABEL, a.action ?? '') && a.result !== 'refused' && a.result !== 'failed')
    .map((a) => ({ at: a.at, title: `${ACTION_LABEL[a.action as ActionName]} #${a.pr}`, text: a.what }))
    .reverse();
}
