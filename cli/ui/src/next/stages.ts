import { repoLabel, samePath } from '../inbox/derive';
import type { HubState } from '../types';
import type { Approved, Checks, PlanView, PrTimes, PrView, Status, WaitItem } from './model';
import { itemHref, planHref, stageHref } from './route';
import { ageText, clockText, dayText, isToday, plural, repoName } from './text';

/** The seven stages of the pipeline and the cards that stand in them. */
export type StageId = 'plan' | 'code' | 'tests' | 'review' | 'merge' | 'prod' | 'done';
/** `tone` names the colour: `--<tone>` for text and `--f-<tone>` for areas. */
export const STAGES: { id: StageId; name: string; tone: string }[] = [
  { id: 'plan', name: 'Not started', tone: 'todo' },
  { id: 'code', name: 'Code', tone: 'run' },
  { id: 'tests', name: 'Tests', tone: 'tests' },
  { id: 'review', name: 'Review', tone: 'review' },
  { id: 'merge', name: 'Merge', tone: 'you' },
  { id: 'prod', name: 'PROD', tone: 'you' },
  { id: 'done', name: 'Done today', tone: 'done' },
];

export interface Card {
  /** Stable, so a card that changes its stage moves and is not made again. */
  id: string;
  stage: StageId;
  status: Status;
  /** The small first line: "#214, phase 3". */
  label: string;
  title: string;
  sub: string;
  /** The last change. The newest card stands in front. null: not known. */
  changedAt: string | null;
  /** A page of the hub (`#/...`) or a GitHub address. */
  href: string;
  checks: Checks | null;
  times: PrTimes | null;
}

/**
 * Where a pull request was at a moment of the past, for Replay. null: it was not open yet. A time that the hub does not
 * know is passed over: with no test time the PR is in review from the start.
 */
export function stageAt(times: PrTimes, at: number): StageId | null {
  const t = (iso: string | null): number | null => (iso ? Date.parse(iso) : null);
  const [opened, green, reviewed, merged] = [t(times.opened), t(times.testsGreen), t(times.reviewed), t(times.merged)];
  if (merged !== null && at >= merged) return 'done';
  if (opened === null || at < opened) return null;
  if (reviewed !== null && at >= reviewed) return 'merge';
  return green !== null && at < green ? 'tests' : 'review';
}

/** One line about an open pull request. */
export function prNote(pr: PrView): string {
  const { pass, fail, run } = pr.checks;
  const running = run > 0 ? `${plural(run, 'check')} still ${run === 1 ? 'runs' : 'run'}` : '';
  if (fail > 0) return `${plural(fail, 'check')} red${run > 0 ? `, ${run} still ${run === 1 ? 'runs' : 'run'}` : ''}`;
  if (running) return running;
  if (pr.draft) return 'Draft';
  if (pr.times.reviewed) return 'Reviewed, not merged yet';
  return pass > 0 ? 'Checks are green' : 'No checks yet';
}

const BUSY = new Set(['busy', 'running', 'working']);
const APPROVED = 'Approved by you';

interface Input {
  state: HubState;
  plans: PlanView[];
  prs: PrView[];
  waiting: WaitItem[];
  approved: Approved;
  now: number;
}

/** Steps that no open pull request shows: the PR card tells more. */
function stepCards({ state, plans, now }: Input): Card[] {
  return plans.flatMap((p) =>
    p.steps.flatMap((s): Card[] => {
      if (s.status !== 'todo' && s.status !== 'run') return [];
      const run = s.status === 'run';
      const busy = state.sessions.filter((x) => BUSY.has(x.status) && samePath(x.repo_path, p.repoPath)).length;
      const idle = p.changedAt ? `No change since ${dayText(p.changedAt)}` : 'No session works in this repo';
      const sub = !run ? p.name : busy > 0 ? `${plural(busy, 'session')} ${busy === 1 ? 'works' : 'work'} in ${repoName(p.repo)}` : idle;
      return [{
        id: `step:${p.id}#${s.key}`, stage: run ? 'code' : 'plan', status: s.status, label: `Phase ${s.key}`, title: s.title, sub,
        changedAt: isToday(p.changedAt, now) || run ? p.changedAt : null, href: planHref(p.id, s.key), checks: null, times: null,
      }];
    }),
  );
}

/** Sessions that work in a repo with no running step: real work that no plan shows. */
function sessionCards({ state, plans }: Input): Card[] {
  return state.sessions
    .filter((s) => BUSY.has(s.status) && !plans.some((p) => samePath(p.repoPath, s.repo_path) && p.steps.some((x) => x.status === 'run')))
    .map((s) => {
      const repo = state.repos.find((r) => samePath(r.path, s.repo_path));
      return {
        id: `session:${s.session_id}`, stage: 'code', status: 'run', label: 'Session', title: s.name ?? s.session_id.slice(0, 8),
        sub: repo ? `Works in ${repoName(repoLabel(repo))}` : 'No repo', changedAt: null, href: stageHref('code'), checks: null, times: null,
      };
    });
}

function prCards({ prs, waiting, now }: Input): Card[] {
  const waits = new Set(waiting.map((w) => w.id));
  return prs
    .filter((p) => p.stage !== 'done' || isToday(p.times.merged, now))
    .map((p) => {
      const mine = waits.has(p.id);
      const done = p.stage === 'done';
      const sub = done ? `Merged ${clockText(p.times.merged)}` : mine ? [repoName(p.repo), ageText(p.times.opened, now)].filter(Boolean).join(', ') : prNote(p);
      const step = p.step ? `, phase ${p.step.key}` : p.draft ? ', draft' : '';
      const status: Status = done ? 'done' : mine ? 'you' : p.stage === 'tests' ? 'run' : 'review';
      return {
        id: p.id, stage: p.stage, status, label: `#${p.number}${step}`, title: p.title, sub, changedAt: p.updatedAt,
        href: mine ? itemHref(p.id) : p.step ? planHref(p.step.plan, p.step.key) : p.url, checks: done || mine ? null : p.checks, times: p.times,
      };
    });
}

/** Releases that wait, and releases the owner approved today (the audit log, and the answers since the last read). */
function releaseCards({ state, waiting, approved, now }: Input): Card[] {
  const waits = waiting.filter((w) => w.kind === 'prod').map((w): Card => ({
    id: w.id, stage: 'prod', status: 'you', label: 'Release', title: w.title.replace(/^Release “(.*)” to PROD$/, '$1'),
    sub: [repoName(w.repo), ...w.facts.filter(([k]) => k === 'Test on UAT').map(([, v]) => `UAT ${v.toLowerCase()}`)].join(', '),
    changedAt: w.since, href: itemHref(w.id), checks: null, times: null,
  }));
  // One card for one release. What waits wins: a run can wait again after an approval.
  const isWaiting = new Set(waits.map((c) => c.id));
  const done = new Map(Object.entries(approved).filter(([id, r]) => !isWaiting.has(id) && isToday(r.at, now)));
  for (const a of state.audit ?? []) {
    const run = /^run (\d+) at /.exec(a.what ?? '')?.[1];
    const repo = state.repos.find((r) => r.repo_id === a.repo);
    if (a.action !== 'approve_prod' || a.result !== 'done' || !run || !repo || !isToday(a.at, now)) continue;
    const id = `prod:${repoLabel(repo)}:${run}`;
    if (!done.has(id) && !isWaiting.has(id)) done.set(id, { title: `Run ${run}`, repo: repoLabel(repo), at: a.at ?? '' });
  }
  return [
    ...waits,
    ...[...done].map(([id, r]): Card => ({
      id, stage: 'done', status: 'done', label: 'Release', title: r.title, sub: `${APPROVED} ${clockText(r.at)}`,
      changedAt: r.at, href: stageHref('done'), checks: null, times: null,
    })),
  ];
}

/** All cards, the newest change first inside a stage. Cards with no time keep the order of their source. */
export function buildCards(input: Input): Card[] {
  const cards = [...releaseCards(input), ...prCards(input), ...stepCards(input), ...sessionCards(input)];
  return cards.sort((a, b) => (b.changedAt ?? '').localeCompare(a.changedAt ?? ''));
}
