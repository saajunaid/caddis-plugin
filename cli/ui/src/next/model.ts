import { statusLine, ownerDisabledReason, ownerSpecs, type ActionSpec } from '../actions/model';
import { queueOf, repoLabel, samePath, type InboxItem, type ItemKind } from '../inbox/derive';
import type { LocalAction } from '../actions/useActions';
import { deriveRoadmaps, planStemOf, type DonePlanView, type PhaseView, type PlanDecision, type PlanOverlay, type PlanView as PlanFile } from '../repo/roadmap';
import type { HubState, RepoState } from '../types';
import { planHref } from './route';
import { activeIn, buildCards, prNote, type Card, type StageId } from './stages';
import { ageText, cut, dayText, plainTitle, plainWords, questionTitle } from './text';
import { isRecent, readWork, type Chat } from './work';

/**
 * The view model that every page of the new hub reads. Pure: one state snapshot and one clock in, plain data out.
 * A value the hub does not know is `null`. A page shows that as "not known"; it never guesses.
 */
export type Status = 'you' | 'run' | 'review' | 'done' | 'block' | 'todo' | 'pause';

export const STATUS_LABEL: Record<Status, string> = {
  you: 'Waits for you',
  run: 'Running',
  review: 'In review',
  done: 'Done',
  block: 'Blocked',
  todo: 'Not started',
  pause: 'Paused',
};

/** What waits and did not change in this time is maybe finished. It leaves "Needs you now" and the count of the reviews. */
export const NEEDS_YOU_MS = 14 * 24 * 3_600_000;

/** When a pull request reached each point. ISO times; null when the hub did not see it. */
export interface PrTimes {
  opened: string | null;
  testsGreen: string | null;
  reviewed: string | null;
  merged: string | null;
}

export interface Checks {
  pass: number;
  fail: number;
  run: number;
  /** Names of the red checks. */
  failed: string[];
}

export interface PrView {
  /** `pr:<owner/repo>:<number>`, also the id of its card and of its waiting item. */
  id: string;
  repo: string;
  number: number;
  title: string;
  url: string;
  draft: boolean;
  stage: StageId;
  checks: Checks;
  times: PrTimes;
  /** The last change on GitHub. */
  updatedAt: string | null;
  /** The plan step this PR belongs to, when a plan names its number. */
  step: { plan: string; key: string; title: string } | null;
}

export interface StepView {
  key: string;
  title: string;
  status: Status;
  /** Why a blocked step waits. */
  why: string | null;
  /** The Status cell of the plan file, as written. */
  tracker: string;
  milestone: string | null;
  model: string;
  risk: string;
  prs: number[];
  /** Why it runs or is paused, in words (work.ts). */
  note?: string;
  /** The session id of the chat that works on it. */
  chat?: string;
}

export interface PlanView {
  /** `<owner/repo>/<file name without .md>`: the id in links. */
  id: string;
  name: string;
  title: string;
  repo: string;
  /** For `getPlanPhase(repoPath, path, step.key)`, which reads the text of one step. path is null for a plan with no file. */
  repoPath: string;
  path: string | null;
  steps: StepView[];
  changedAt: string | null;
  /** The open PR whose branch gives the step states. */
  overlay: PlanOverlay | null;
  /** From the plan file. null: not known (no `## Goal`, no file, or an older collector). */
  goal: string | null;
  /** From the plan file. null: not known (no file, or an older collector). */
  decisions: PlanDecision[] | null;
}

/** What a button does. Only these: the page has no other way to act. */
export type Answer =
  /** The first click checks the release on GitHub. The second one, on the facts it found, approves it (prod.ts). */
  | { kind: 'prod'; label: string }
  | { kind: 'act'; label: string; spec: ActionSpec }
  | { kind: 'open'; label: string; href: string }
  | { kind: 'copy'; label: string; text: string }
  /** Nothing is sent. The next item comes forward. */
  | { kind: 'skip'; label: string };

/** What the source of a waiting item says, as it was written. A part the hub does not hold is empty. */
export interface SourceText {
  /** The full words, when the title holds only a part of them. null: the title says all. */
  text: string | null;
  options: string[];
  lines: [name: string, value: string][];
  /** The checks of a pull request, one by one. */
  checks: { name: string; result: 'pass' | 'fail' | 'run' | 'skip' }[];
}

export interface WaitItem {
  id: string;
  kind: ItemKind;
  /** The kind in words, for example "PROD release". */
  label: string;
  title: string;
  repo: string;
  since: string | null;
  /** `now` needs the owner. `older` is maybe finished, or a session can do it. `hidden` is one that the owner put away. */
  group: 'now' | 'older' | 'hidden';
  /** The id and the date of the last change. A hidden item comes back when this differs. */
  mark: string;
  why: string;
  next: string;
  facts: [name: string, value: string][];
  source: SourceText;
  answers: Answer[];
  url: string | null;
  runId: number | null;
  /** The source of this item could not be read, so it is from the last good read. */
  stale: boolean;
}

export interface BlockedItem {
  id: string;
  title: string;
  why: string;
  repo: string;
  /** The plan or roadmap name. */
  plan: string;
  href: string | null;
}

/** Something the hub could not read. The page says so near the numbers. */
export interface Gap {
  what: string;
  why: string;
  since: string | null;
}

/** A release the server accepted. `at` is the time of the answer. `left`: the list of what waits no longer has it. */
export type Approved = Record<string, { title: string; repo: string; at: string; left?: boolean }>;

export interface HubModel {
  readAt: string;
  /** What needs the owner now. */
  waiting: WaitItem[];
  older: WaitItem[];
  hidden: WaitItem[];
  /** The open chats of the owner's repos. */
  chats: Chat[];
  blocked: BlockedItem[];
  prs: PrView[];
  /** Plans with an open step, the last change first. */
  plans: PlanView[];
  donePlans: (DonePlanView & { repo: string })[];
  cards: Card[];
  counts: { waiting: number; running: number; review: number; blocked: number };
  gaps: Gap[];
}

/** The groups of the waiting list, in order. */
export const GROUPS: { title: string; kinds: ItemKind[] }[] = [
  { title: 'Releases', kinds: ['prod'] },
  { title: 'Chats that wait', kinds: ['waiting'] },
  { title: 'Decisions', kinds: ['owner-gate', 'blocked', 'question'] },
  { title: 'Code to merge', kinds: ['pr'] },
];
const LABEL: Partial<Record<ItemKind, string>> = {
  prod: 'PROD release', waiting: 'Chat', 'owner-gate': 'Decision', blocked: 'Decision', question: 'Decision', pr: 'Code to merge',
};

const NOT_NOW: Answer = { kind: 'skip', label: 'Not now' };
const REVIEW_CHECK = 'review-check';
const RED = new Set(['failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale']);

/** Test checks only: `review-check` tells about the review, and a skipped check tells nothing. */
export function countChecks(checks: { name: string; status: string; conclusion: string | null }[]): Checks {
  const out: Checks = { pass: 0, fail: 0, run: 0, failed: [] };
  for (const c of checks) {
    if (c.name === REVIEW_CHECK || c.conclusion === 'skipped') continue;
    if (c.status !== 'completed') out.run += 1;
    else if (RED.has(c.conclusion ?? '')) {
      out.fail += 1;
      out.failed.push(c.name);
    } else out.pass += 1;
  }
  return out;
}

// ---- plans ----

function stepStatus(repo: RepoState, tile: PhaseView['tile'], tracker: string, prs: number[]): Status {
  if (tile === 'done' || tile === 'moved') return 'done';
  if (tile === 'blocked') return 'block';
  if (repo.github?.prs?.some((p) => prs.includes(p.number))) return 'review';
  // The collector reads an unknown word as "in progress". "pending" is not work that runs.
  return tile === 'in-progress' && !/^pending\b/i.test(tracker) ? 'run' : 'todo';
}

/** "#12" and "PR#12". Not the "#4" of "p-shop#4", which names a step of a plan. */
const prNumbers = (text: string): number[] => [...text.matchAll(/(?<![\w-])(?:PR)?#(\d+)/gi)].map((m) => Number(m[1]));

function planFromFile(repo: RepoState, file: PlanFile, phases: Map<string, PhaseView>): PlanView {
  const name = planStemOf(file.path);
  return {
    id: `${repoLabel(repo)}/${name}`,
    name,
    title: file.title,
    repo: repoLabel(repo),
    repoPath: repo.path,
    path: file.path,
    changedAt: file.changedAt === null ? null : new Date(file.changedAt * 1000).toISOString(),
    overlay: file.overlay ?? null,
    goal: file.goal ?? null,
    decisions: file.decisions ?? null,
    steps: file.rows.map((row) => {
      const phase = phases.get(`${name}#${row.key}`.toLowerCase());
      const prs = [...new Set([...prNumbers(row.status), ...(phase?.prs.map((p) => p.number) ?? [])])];
      const status = stepStatus(repo, row.state, row.status, prs);
      const own = row.phase.slice(row.phase.toLowerCase().startsWith(row.key.toLowerCase()) ? row.key.length : 0).replace(/^[\s.:-]+/, '');
      return {
        key: row.key,
        title: plainTitle(file.phases[row.key]?.title || phase?.name || own) || `Step ${row.key}`,
        status,
        why: status === 'block' ? row.status.replace(/^\W*blocked\W*/i, '').replace(/\)$/, '') || null : null,
        tracker: row.status,
        milestone: row.milestone,
        model: phase?.model ?? '',
        risk: phase?.risk ?? '',
        prs,
      };
    }),
  };
}

/** A plan that only a roadmap names: the hub has its steps, but not its file. */
function planFromRoadmap(repo: RepoState, name: string, phases: PhaseView[]): PlanView {
  return {
    id: `${repoLabel(repo)}/${name}`,
    name,
    title: name,
    repo: repoLabel(repo),
    repoPath: repo.path,
    path: null,
    changedAt: null,
    overlay: null,
    goal: null,
    decisions: null,
    steps: phases.map((p) => {
      const prs = p.prs.map((x) => x.number);
      return {
        key: p.ref.slice(p.ref.lastIndexOf('#') + 1),
        title: plainTitle(p.name),
        status: stepStatus(repo, p.tile, p.tracker, prs),
        why: null,
        tracker: p.tracker,
        milestone: null,
        model: p.model,
        risk: p.risk,
        prs,
      };
    }),
  };
}

/** `gates`: the last change of the plans behind each roadmap gate, by the start of its item id. A gate has no date of its own. */
function readRepoPlans(repo: RepoState): { plans: PlanView[]; blocked: BlockedItem[]; done: DonePlanView[]; gates: [string, string | null][] } {
  const r = deriveRoadmaps(repo);
  const label = repoLabel(repo);
  const phases = r.roadmaps.flatMap((m) => m.milestones).flatMap((m) => m.phases);
  const byRef = new Map(phases.map((p) => [p.ref.toLowerCase(), p]));
  const plans = r.plans.filter((p) => p.rows.length > 0).map((p) => planFromFile(repo, p, byRef));
  const known = new Set(plans.map((p) => p.name));
  for (const name of new Set(phases.map((p) => p.plan))) {
    if (!known.has(name)) plans.push(planFromRoadmap(repo, name, phases.filter((p) => p.plan === name)));
  }
  const blocked: BlockedItem[] = plans.flatMap((p) =>
    p.steps
      .filter((s) => s.status === 'block')
      .map((s) => ({ id: `${p.id}#${s.key}`, title: s.title, why: s.why ?? 'The plan gives no reason.', repo: label, plan: p.name, href: planHref(p.id, s.key) })),
  );
  // An owner gate is an item that waits for the owner. The other blockers wait for something else.
  for (const map of r.roadmaps) {
    for (const m of map.milestones) {
      const why = m.blockers.filter((b) => b.type !== 'owner-gate').map((b) => b.reason);
      if (why.length === 0 || m.tone === 'done') continue;
      const first = m.phases.find((p) => p.tile !== 'done');
      blocked.push({
        id: `${label}/${map.slug}/${m.id}`,
        title: first ? plainTitle(first.name) : m.id,
        why: why.join('. '),
        repo: label,
        plan: map.slug,
        href: first ? planHref(`${label}/${first.plan}`, first.ref.slice(first.ref.lastIndexOf('#') + 1)) : null,
      });
    }
  }
  // Often a gate waits because its plans are done, so the finished and the closed ones count too.
  const dates: [string, string | null][] = [
    ...plans.map((p): [string, string | null] => [p.name, p.changedAt]),
    ...r.done.map((d): [string, string | null] => [planStemOf(d.path), d.closedAt === null ? null : new Date(d.closedAt * 1000).toISOString()]),
  ];
  const gates = r.roadmaps.flatMap((map) => map.milestones.map((m): [string, string | null] => [
    `rmgate:${repo.path}:${map.slug}:${m.id}`,
    dates.flatMap(([name, at]) => (at !== null && m.phases.some((p) => p.plan === name) ? [at] : [])).sort().at(-1) ?? null,
  ]));
  return { plans: plans.filter((p) => p.steps.some((s) => s.status !== 'done')), blocked, done: r.done, gates };
}

// ---- pull requests ----

/** Which stage an open pull request is in now. A red check is not "tests run": somebody must look, so it is in review. */
function openStage(pr: Pick<PrView, 'checks' | 'draft' | 'times'>, canMerge: boolean): StageId {
  if (pr.checks.fail > 0) return 'review';
  if (pr.checks.run > 0) return 'tests';
  return !pr.draft && (canMerge || pr.times.reviewed !== null) ? 'merge' : 'review';
}

function readPrs(state: HubState, plans: PlanView[]): PrView[] {
  const out: PrView[] = [];
  const canMerge = new Set((state.inbox?.items ?? []).filter((i) => i.kind === 'pr').map((i) => i.id));
  const stepOf = (repo: string, n: number): PrView['step'] => {
    for (const p of plans) {
      const s = p.repo === repo ? p.steps.find((x) => x.prs.includes(n)) : undefined;
      if (s) return { plan: p.id, key: s.key, title: s.title };
    }
    return null;
  };
  for (const repo of state.repos) {
    const label = repoLabel(repo);
    const id = (n: number): string => `pr:${label}:${n}`;
    // The hub reads the open list first. A pull request that merges between the two reads is in both: it is merged.
    const merged = new Map((repo.github?.merged ?? []).map((m) => [m.number, m]));
    const queued = new Set(queueOf(repo).filter((q) => q.state !== 'blocked').map((q) => q.pr));
    // A hub that is older than this page has only `merges`.
    for (const m of repo.github?.merges ?? []) {
      if (merged.has(m.number)) continue;
      const url = `https://github.com/${label}/pull/${m.number}`;
      merged.set(m.number, { number: m.number, title: m.title, url, created_at: null, merged_at: m.merged_at, tests_green_at: null, reviewed_at: null });
    }
    for (const p of repo.github?.prs ?? []) {
      if (merged.has(p.number)) continue;
      const checks = countChecks(p.checks);
      const times: PrTimes = { opened: p.created_at ?? null, testsGreen: p.tests_green_at ?? null, reviewed: p.reviewed_at ?? null, merged: null };
      const ready = canMerge.has(id(p.number)) || (queued.has(p.number) && !p.draft);
      out.push({
        id: id(p.number), repo: label, number: p.number, title: plainTitle(p.title), url: p.url, draft: p.draft, checks, times,
        stage: openStage({ checks, draft: p.draft, times }, ready), updatedAt: p.updated_at, step: stepOf(label, p.number),
      });
    }
    for (const m of merged.values()) {
      out.push({
        id: id(m.number), repo: label, number: m.number, title: plainTitle(m.title), url: m.url, draft: false, stage: 'done',
        checks: { pass: 0, fail: 0, run: 0, failed: [] }, updatedAt: m.merged_at, step: stepOf(label, m.number),
        times: { opened: m.created_at, testsGreen: m.tests_green_at, reviewed: m.reviewed_at, merged: m.merged_at },
      });
    }
  }
  return out;
}

// ---- what waits for the owner ----

/** The words for a chat that asks the owner: where the question is written, and which one it is. */
function askPrompt(i: InboxItem): string {
  const gate = /^Roadmap (.+), gate ([^:]+): /.exec(i.title);
  const step = /^owner gate (\S+) /.exec(i.owner?.what ?? '')?.[1];
  const [, parked = 'the files under .caddis/', number] = /(\.caddis\/\S+)(?: item (\d+))?/.exec(i.feed?.why ?? '') ?? [];
  const [file, what] = gate ? [`.caddis/roadmaps/${gate[1]}/`, `the owner gate of milestone ${gate[2]}`]
    : i.cmd.startsWith('.caddis/') ? [i.cmd, step ? `the owner gate ${step}` : 'what blocks it']
      : [parked, `question${number ? ` ${number}` : ''}: "${cut(i.title.replace(/\s+/g, ' '), 200)}"`];
  return `In the repo ${i.repo}, read ${file} and find ${what}. Check if it is still open. If it is, ask me with the question tool, then record my answer.`;
}

function answersOf(state: HubState, i: InboxItem): Answer[] {
  const url = i.feed?.url ?? null;
  if (i.kind === 'prod') {
    // The list gives no answers when the run is not clean: the server would refuse it.
    const clean = i.feed?.run_id != null && i.feed.answers.length > 0;
    const open: Answer[] = url ? [{ kind: 'open', label: 'Open the run', href: url }] : [];
    return [...(clean ? [{ kind: 'prod', label: 'Approve release' } as const] : open), NOT_NOW];
  }
  if (i.kind === 'pr' && url) return [{ kind: 'open', label: 'Open on GitHub', href: url }, NOT_NOW];
  if (i.kind === 'waiting') return [{ kind: 'copy', label: 'Copy the chat name', text: i.cmd || i.title }, NOT_NOW];
  const repo = i.owner ? state.repos.find((r) => samePath(r.path, i.repoPath)) : undefined;
  // With no coordinator that answers, Approve and Decline reach nobody.
  if (i.owner && repo && ownerDisabledReason(repo, i.owner) === null) {
    const specs = ownerSpecs(repo, i.owner);
    if (specs.length > 0) return specs.map((spec) => ({ kind: 'act', label: spec.label, spec }));
  }
  return [{ kind: 'copy', label: 'Copy the question', text: askPrompt(i) }, NOT_NOW];
}

function factsOf(i: InboxItem, prs: PrView[], now: number): WaitItem['facts'] {
  const facts: WaitItem['facts'] = [];
  const f = i.feed;
  if (i.kind === 'prod' && f) {
    facts.push(['Run', `${f.run_id ?? 'not known'}${f.head_sha ? `, commit ${f.head_sha.slice(0, 8)}` : ''}`]);
    facts.push(['Test on UAT', { passed: 'Passed', skipped: 'Skipped', none: 'None for this run' }[f.uat ?? ''] ?? 'Not known']);
  } else facts.push(['Repo', i.repo]);
  const pr = prs.find((p) => p.id === i.id);
  if (pr) facts.push(['Checks', pr.checks.pass > 0 && pr.checks.fail + pr.checks.run === 0 ? `${pr.checks.pass} green` : prNote(pr)]);
  if (f?.answers.length && i.kind === 'question') facts.push(['Your options', f.answers.join(', ')]);
  const advice = f?.recommendation ?? i.owner?.recommendation?.reason;
  if (advice) facts.push(['Advice', advice]);
  if (i.owner?.from) facts.push(['Asked by', i.owner.from]);
  if (i.since) facts.push([i.kind === 'question' ? 'Asked' : 'Since', `${dayText(i.since)}, ${ageText(i.since, now, true)}`]);
  return facts;
}

const result = (c: { status: string; conclusion: string | null }): SourceText['checks'][number]['result'] =>
  c.conclusion === 'skipped' ? 'skip' : c.status !== 'completed' ? 'run' : RED.has(c.conclusion ?? '') ? 'fail' : 'pass';

/** The words and facts of the source that the list has no room for. */
function sourceOf(state: HubState, i: InboxItem): SourceText {
  const f = i.feed;
  const lines: SourceText['lines'] = [];
  const add = (name: string, value: string | null | undefined): void => {
    if (value) lines.push([name, value]);
  };
  const owner = i.owner;
  const advice = owner?.recommendation;
  add('Advice', f?.recommendation ?? (advice ? [advice.decision, advice.reason].filter(Boolean).join(': ') : null));
  add('Evidence', advice?.evidence);
  add('Asked by', owner?.from);
  // The list's own reason says where a question is written. For the other kinds the page says it already.
  if (i.kind === 'question') add('Source note', f?.why);
  if (i.id.startsWith('rmgate:') && i.cmd !== '/caddis:roadmap') add('Check', i.cmd);
  if (i.kind === 'waiting') {
    const session = state.sessions.find((s) => i.id === `waiting:${s.session_id}`);
    add('Waits for', session?.waiting_for ?? f?.why);
    add('Agent', session?.agent);
    add('Folder', session?.cwd);
  }
  if (owner?.source === 'relay' || i.kind === 'blocked') add('Next step', i.next);
  const repo = i.kind === 'pr' ? state.repos.find((r) => repoLabel(r) === i.repo) : undefined;
  const pr = repo?.github?.prs?.find((p) => i.id === `pr:${i.repo}:${p.number}`);
  add('Author', pr?.author);
  add('Branch', pr?.head_ref);
  return {
    text: DECIDE.has(i.kind) ? (i.owner?.source === 'coordinator' ? i.owner.what : i.title) : null,
    options: i.kind === 'question' ? (f?.answers ?? []) : [],
    lines,
    checks: (pr?.checks ?? []).map((c) => ({ name: c.name, result: result(c) })),
  };
}

const DECIDE = new Set<ItemKind>(['owner-gate', 'blocked', 'question']);
/** "p-shop_search" gives "p shop search". */
const spaced = (name: string): string => name.replace(/^branch\.(?:[a-z]+\.)?/, '').replace(/[-_]+/g, ' ');
const isDocs = (title: string): boolean => /^docs(\([^)]*\))?:/i.test(title);
const sentence = (text: string): string => text.charAt(0).toUpperCase() + text.slice(1) + (/[.?!…]$/.test(text) ? '' : '.');

/** What the owner has to do, in plain words, and why. The words of the source stay in `source.text`. */
function wordsOf(i: InboxItem): { title: string; why: string } {
  const why = i.why || 'The source gives no reason.';
  if (i.kind === 'prod') {
    const clean = i.why.startsWith('waits only at approve_prod');
    // The words around the name take 18 of the 80 characters.
    return { title: `Release “${cut(plainTitle(i.title), 62)}” to PROD`, why: clean ? 'Every earlier check is green. The run waits only for you.' : why };
  }
  if (i.kind === 'pr') {
    const name = i.title.replace(/^#\d+ /, '');
    const title = cut(`#${i.id.slice(i.id.lastIndexOf(':') + 1)}: ${plainTitle(name)}`, 74);
    return isDocs(name) ? { title, why: 'A session can merge this' } : { title: `Merge ${title}`, why };
  }
  if (i.kind === 'waiting') return { title: cut(`Answer the chat ${i.cmd || i.title}`), why: 'The chat cannot go on until you answer' };
  const gate = /^Roadmap (.+), gate ([^:]+): (.*)$/s.exec(i.title);
  if (gate) return { title: cut(`Decide: ${spaced(gate[1]!)}, step ${gate[2]}`), why: plainWords(gate[3]!) || why };
  const step = /^owner gate (\S+) \((.+)\)$/.exec(i.owner?.what ?? '');
  if (step) return { title: cut(`Decide: ${spaced(step[2]!)}, step ${step[1]}`), why };
  if (i.kind === 'blocked') return { title: cut(`Decide: ${spaced(i.cmd.endsWith('.md') ? planStemOf(i.cmd) : i.repo)}`), why };
  if (i.kind === 'question') return { title: questionTitle(i.title), why: plainWords(i.title) };
  return { title: cut(`Decide: ${plainWords(i.owner?.what ?? i.title)}`), why };
}

/** `dates`: the last change of each roadmap gate. */
function waitItem(state: HubState, i: InboxItem, prs: PrView[], now: number, dates: Map<string, string | null>, hidden: ReadonlySet<string>): WaitItem {
  const { title, why } = wordsOf(i);
  const changed = prs.find((p) => p.id === i.id)?.updatedAt ?? i.since ?? dates.get(i.id.replace(/:\d+$/, '')) ?? null;
  const mark = `${i.id}\n${changed ?? 'no date'}`;
  // A release and a chat stop until the owner answers, so they are never old.
  const always = i.kind === 'prod' || i.kind === 'waiting';
  const docs = i.kind === 'pr' && isDocs(i.title.replace(/^#\d+ /, ''));
  const group = always || (!docs && isRecent(changed, now, NEEDS_YOU_MS)) ? 'now' : hidden.has(mark) ? 'hidden' : 'older';
  return {
    id: i.id, kind: i.kind, label: LABEL[i.kind] ?? 'Decision', title, repo: i.repo, since: i.since ?? changed, group, mark, why: sentence(why),
    next: i.next, facts: factsOf(i, prs, now), source: sourceOf(state, i), url: i.feed?.url ?? null,
    // A hidden item is put away already.
    answers: answersOf(state, i).filter((a) => group !== 'hidden' || a.kind !== 'skip'), runId: i.feed?.run_id ?? null, stale: i.stale === true,
  };
}

/** The state of the last click on an item, or null. The words come from the present action model. */
export function answerNote(state: HubState, item: WaitItem, local: Record<string, LocalAction>): { text: string; tone: string } | null {
  for (const a of item.answers) {
    const repo = a.kind === 'act' ? state.repos.find((r) => r.repo_id === a.spec.body.repo_id) : undefined;
    const line = a.kind === 'act' && repo ? statusLine(repo, a.spec, local[a.spec.key]) : null;
    if (line) return line;
  }
  return null;
}

// ---- what the hub could not read ----

const SOURCE: Record<string, string> = { collector: 'Plans', agents: 'Sessions', github: 'GitHub', coordinator: 'Merge queues' };

function readGaps(state: HubState): Gap[] {
  const gaps: Gap[] = [];
  for (const [name, s] of Object.entries(state.sources)) {
    if (!s.ok || s.stale) gaps.push({ what: SOURCE[name] ?? name, why: s.last_error ?? 'No answer yet', since: s.last_ok_at });
  }
  for (const r of state.repos) {
    const why = r.github?.error;
    if (why && state.sources.github.ok) gaps.push({ what: `GitHub, ${repoLabel(r)}`, why, since: r.github?.last_ok_at ?? null });
  }
  for (const e of state.inbox?.errors ?? []) gaps.push({ what: e.repo ?? 'What waits for you', why: e.message, since: null });
  return gaps;
}

/**
 * `items` are the open items of `useInbox`, which keeps the items of a source that fails. `approved` are the releases
 * that the server accepted since the last read: they leave the list and are done. `hidden` are the marks of the items that
 * the owner put away.
 */
export function buildModel(state: HubState, items: InboxItem[], now: number, approved: Approved = {}, hidden: ReadonlySet<string> = new Set()): HubModel {
  const read = state.repos.map(readRepoPlans);
  const inFiles = read.flatMap((r) => r.plans).sort((a, b) => (b.changedAt ?? '').localeCompare(a.changedAt ?? ''));
  const blocked = read.flatMap((r) => r.blocked);
  const prs = readPrs(state, inFiles);
  const { chats, plans } = readWork(state, inFiles, prs, now);
  const dates = new Map(read.flatMap((r) => r.gates));
  const order = GROUPS.flatMap((g) => g.kinds);
  // A bot that does not answer and a source that fails are no work for the owner: `gaps` names a source.
  const all = items
    .filter((i) => order.includes(i.kind) && (!approved[i.id] || approved[i.id]!.left))
    .map((i) => waitItem(state, i, prs, now, dates, hidden))
    .sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
  // Two gates of one step have the same words, so the reason tells them apart.
  const same = all.filter((x) => all.some((y) => y !== x && y.title === x.title && y.repo === x.repo));
  for (const w of same) w.title = cut(`${w.title}: ${w.why}`);
  const [waiting, older, away] = (['now', 'older', 'hidden'] as const).map((g) => all.filter((w) => w.group === g)) as [WaitItem[], WaitItem[], WaitItem[]];
  const isOld = (iso: string | null): boolean => iso !== null && !isRecent(iso, now, NEEDS_YOU_MS);
  const cards = buildCards({ state, plans, prs, chats, waiting, items: new Set(all.map((w) => w.id)), isOld, approved, now });
  const count = (stage: StageId): number => activeIn(cards, stage).length;
  return {
    readAt: state.generated_at,
    waiting,
    older,
    hidden: away,
    chats,
    blocked,
    prs,
    plans,
    donePlans: state.repos.flatMap((r, k) => read[k]!.done.map((d) => ({ ...d, repo: repoLabel(r) }))),
    cards,
    counts: { waiting: waiting.length, running: count('code'), review: count('review'), blocked: blocked.length },
    gaps: readGaps(state),
  };
}
