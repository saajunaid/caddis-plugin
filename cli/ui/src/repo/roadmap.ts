import { ageText } from '../shell/format';
import type { HubState, RepoState } from '../types';

const asArray = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

/**
 * The repo Roadmap tab model (R45-R49). Pure, so vitest checks every row of the parity checklist.
 * The data is the collector's `roadmaps_json` and `plans_json` output (Python parsers, L7). The UI never reads a
 * roadmap, a plan or a Tracker file.
 */
export type Tile = 'todo' | 'in-progress' | 'done' | 'moved' | 'blocked';
export type Tone = 'good' | 'warn' | 'bad' | 'muted';

export const TILE_LABEL: Record<Tile, string> = {
  todo: 'to do',
  'in-progress': 'in progress',
  done: 'done',
  moved: 'moved',
  blocked: 'blocked',
};
const FINISHED = new Set(['done', 'not-needed']);

export const NO_ROADMAP_TEXT = 'No roadmap or plan';
export const NO_ROADMAP_HINT = '/caddis:roadmap';

export interface PrLink {
  number: number;
  /** Built from the repo's GitHub slot (R46). Null when the hub has no slot. */
  url: string | null;
  /** "in review" or "merged" from the slot, else null. */
  stage: 'in review' | 'merged' | null;
  /** The required-check state of an open PR. */
  detail: string | null;
}
export interface PhaseView {
  ref: string;
  plan: string;
  num: number;
  name: string;
  model: string;
  lane: string;
  risk: string;
  highRisk: boolean;
  tracker: string;
  tile: Tile;
  prs: PrLink[];
  /** The one-line stage: the PR stages, else the tile label (R46). */
  stage: string;
}
export interface Blocker {
  milestone: string;
  type: string;
  reason: string;
  check: string;
}
export interface MilestoneView {
  id: string;
  status: string;
  owner: string;
  target: string | null;
  depends: string[];
  phases: PhaseView[];
  blockers: Blocker[];
  done: number;
  total: number;
  tone: 'done' | 'wait' | 'block' | 'prog' | 'todo';
}
export interface PlanLane {
  plan: string;
  done: number;
  total: number;
}
export interface RunnerView {
  running: { batch: string; since: string | null; host: string | null; pid: string | null } | null;
  staleBatch: string | null;
  lastStop: string | null;
  /** UTC time of the last stop record, shown as local time (L22). */
  lastStopAt: string | null;
  /** The stop reason alone, for the list card. */
  stopReason: string | null;
  errors: string[];
  next: string | null;
}
export interface Kpis {
  phasesDone: number;
  phasesTotal: number;
  milestonesDone: number;
  milestonesTotal: number;
  inProgress: string[];
  highRisk: number;
  next: string;
}
export interface Board {
  now: MilestoneView[];
  next: MilestoneView[];
  later: MilestoneView[];
}
export interface RoadmapModel {
  slug: string;
  kind: 'roadmap' | 'plan';
  branch: string | null;
  originCommit: string | null;
  milestones: MilestoneView[];
  lanes: PlanLane[];
  /** Open owner gates (the `waiting` key, else the unfinished milestones' owner-gate blockers). */
  gates: Blocker[];
  blockers: Blocker[];
  kpis: Kpis;
  board: Board;
  runner: RunnerView;
  /** Why the detail keys are missing (the collector's `detail_error`), or null. */
  detailError: string | null;
}
export interface RoadmapError {
  slug: string;
  error: string;
}
export interface PlanRow {
  phase: string;
  status: string;
  /** The collector's state for the Status cell (caddis_status.py); `todo` when the data has none. */
  state: Tile;
  key: string;
  milestone: string | null;
}
export interface PlanView {
  path: string;
  title: string;
  rows: PlanRow[];
  phases: Record<string, { title: string; text?: string }>;
  open: number;
  /** Unix time of the plan's last change (collector `changed_at`); null when unknown. */
  changedAt: number | null;
  /** The open PR whose branch Tracker this plan shows (collector `overlay`); null when the plan comes from main. */
  overlay?: PlanOverlay | null;
  /** The first paragraph under `## Goal` in the plan file; not set when the plan or the collector gives none. */
  goal?: string;
  /** The owner decisions of the plan file; not set when the collector is too old to read them. */
  decisions?: PlanDecision[];
}
export interface PlanDecision {
  text: string;
  /** The date in the heading of the list, as written. */
  date: string | null;
}
export interface PlanOverlay {
  pr: number;
  draft: boolean;
  also: number[];
}
/** The badge text of a plan that shows a PR branch Tracker. */
export function overlayLabel(o: PlanOverlay): string {
  const also = o.also.length > 0 ? `; also ${o.also.map((n) => `#${n}`).join(', ')}` : '';
  return `on branch (${o.draft ? 'draft ' : ''}PR #${o.pr}${also})`;
}
const isPrNumber = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v > 0;
/** The PR number, draft flag and other PR numbers of a plan's `overlay`, or null. Never the branch name. */
function planOverlay(raw: unknown): PlanOverlay | null {
  const o = rec(raw);
  if (!isPrNumber(o.pr)) return null;
  return { pr: o.pr, draft: o.draft === true, also: asArray(o.also).filter(isPrNumber) };
}
/** The kanban columns of a plan board. A `moved` row sits in Done, greyed. */
export type PlanColumn = 'todo' | 'in-progress' | 'blocked' | 'done';
export const PLAN_COLUMNS: { key: PlanColumn; label: string }[] = [
  { key: 'todo', label: 'To do' },
  { key: 'in-progress', label: 'In progress' },
  { key: 'blocked', label: 'Blocked' },
  { key: 'done', label: 'Done' },
];
export function planColumns(p: PlanView): Record<PlanColumn, PlanRow[]> {
  const cols: Record<PlanColumn, PlanRow[]> = { todo: [], 'in-progress': [], blocked: [], done: [] };
  for (const row of p.rows) cols[row.state === 'moved' ? 'done' : row.state].push(row);
  return cols;
}
/** The KPI line of one plan board: rows per column and the share done (moved counts as done). */
export interface PlanKpis {
  total: number;
  done: number;
  inProgress: number;
  blocked: number;
  todo: number;
  pct: number;
}
export function planKpis(p: PlanView): PlanKpis {
  const cols = planColumns(p);
  const total = p.rows.length;
  const done = cols.done.length;
  return {
    total,
    done,
    inProgress: cols['in-progress'].length,
    blocked: cols.blocked.length,
    todo: cols.todo.length,
    pct: total === 0 ? 0 : Math.round((done / total) * 100),
  };
}
/** The path of the board that starts open: the plan with open rows that changed last. Null when none is open. */
export function initiallyOpenPlan(plans: PlanView[]): string | null {
  let best: PlanView | null = null;
  for (const p of plans) {
    if (p.open === 0 || p.rows.length === 0) continue;
    if (!best || (p.changedAt ?? -1) > (best.changedAt ?? -1)) best = p;
  }
  return best ? best.path : null;
}
export interface RepoRoadmaps {
  mode: 'roadmaps' | 'plans' | 'none' | 'error';
  roadmaps: RoadmapModel[];
  errors: RoadmapError[];
  plans: PlanView[];
  /** Open plans with Tracker rows that no roadmap names, shown as boards under the roadmaps. */
  otherPlans: PlanView[];
  /** The collector's error for this repo, shown instead of data. */
  repoError: string | null;
  /** Finished plans from `origin/<default>:.caddis/plans/done`, in the collector's order (newest first). */
  done: DonePlanView[];
}

/** One finished plan (plan D5). `closedAt` is Unix seconds, or null when no add commit was found. */
export interface DonePlanView {
  path: string;
  title: string;
  closedAt: number | null;
  phases: number;
  pr: PrLink | null;
}
/** The Done plans section shows this many rows, then a "Show all N" button. */
export const DONE_SHOWN = 10;

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const str = (v: unknown): string => (typeof v === 'string' ? v : '');
const strOrNull = (v: unknown): string | null => (typeof v === 'string' && v ? v : null);
const int = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) ? v : 0);

const TILES = new Set<string>(['todo', 'in-progress', 'done', 'moved', 'blocked']);

function prLinks(repo: RepoState, numbers: unknown): PrLink[] {
  const gh = repo.github;
  return [...new Set(asArray(numbers).filter((n): n is number => typeof n === 'number' && Number.isInteger(n)))].map((n) => {
    const open = gh?.prs?.find((p) => p.number === n);
    const merged = gh?.merges?.some((m) => m.number === n) ?? false;
    return {
      number: n,
      url: gh?.repo ? `https://github.com/${gh.repo}/pull/${n}` : null,
      stage: open ? 'in review' : merged ? 'merged' : null,
      detail: open ? `required checks ${open.required_state}` : null,
    };
  });
}

export function stageOf(prs: PrLink[], tile: Tile): string {
  const stages = prs.filter((l) => l.stage).map((l) => `#${l.number} ${l.stage}${l.detail ? ` (${l.detail})` : ''}`);
  return stages.length ? stages.join(', ') : TILE_LABEL[tile];
}

export function phaseMeta(p: Pick<PhaseView, 'model' | 'lane' | 'risk'>): string {
  return [p.model && `model ${p.model}`, p.lane && `lane ${p.lane.split(' ')[0]}`, p.risk && `risk ${p.risk}`].filter(Boolean).join(' · ');
}

function phaseView(repo: RepoState, raw: unknown): PhaseView {
  const p = rec(raw);
  const ref = str(p.ref);
  const hash = ref.lastIndexOf('#');
  const state = str(p.state);
  const tile: Tile = TILES.has(str(p.tile)) ? (str(p.tile) as Tile) : state === 'done' ? 'done' : 'todo';
  const risk = str(p.risk);
  const prs = prLinks(repo, p.prs);
  return {
    ref,
    plan: str(p.plan) || (hash > 0 ? ref.slice(0, hash) : ''),
    num: int(p.num) || (hash > 0 ? Number(ref.slice(hash + 1)) || 0 : 0),
    name: str(p.name) || ref,
    model: str(p.model),
    lane: str(p.lane),
    risk,
    highRisk: risk.toLowerCase().includes('high'),
    tracker: str(p.tracker),
    tile,
    prs,
    stage: stageOf(prs, tile),
  };
}

const blockerOf = (milestone: string, raw: unknown): Blocker => {
  const b = rec(raw);
  return { milestone, type: str(b.type), reason: str(b.reason), check: str(b.check) };
};

function msTone(status: string, blockers: Blocker[]): MilestoneView['tone'] {
  if (FINISHED.has(status)) return 'done';
  if (blockers.some((b) => b.type === 'owner-gate')) return 'wait';
  if (blockers.length || status === 'blocked') return 'block';
  return status === 'in-progress' ? 'prog' : 'todo';
}

const isDone = (t: Tile): boolean => t === 'done' || t === 'moved';

function runnerView(raw: unknown, next: string | null): RunnerView {
  const r = rec(raw);
  const lock = rec(r.lock);
  const stale = rec(r.stale_lock);
  const stop = rec(r.last_stop);
  let lastStop: string | null = null;
  if (str(stop.reason) === 'running') lastStop = 'running now';
  else if (str(stop.reason)) lastStop = `${str(stop.reason)}${stop.exit !== undefined && stop.exit !== null ? ` (exit ${String(stop.exit)})` : ''}`;
  return {
    running: Object.keys(lock).length
      ? { batch: String(lock.batch ?? ''), since: strOrNull(lock.started_utc), host: strOrNull(lock.host), pid: lock.pid === undefined ? null : String(lock.pid) }
      : null,
    staleBatch: Object.keys(stale).length ? String(stale.batch ?? '') : null,
    lastStop,
    lastStopAt: strOrNull(stop.utc),
    stopReason: str(stop.reason) || null,
    errors: asArray(r.errors).map(String),
    next,
  };
}

function buildBoard(milestones: MilestoneView[]): Board {
  const status = new Map(milestones.map((m) => [m.id, m.status]));
  const board: Board = { now: [], next: [], later: [] };
  for (const m of milestones) {
    if (FINISHED.has(m.status)) continue;
    const ready = m.depends.every((d) => FINISHED.has(status.get(d) ?? ''));
    if (m.status === 'in-progress' || (ready && m.blockers.length === 0)) board.now.push(m);
    else if (m.depends.some((d) => board.now.some((n) => n.id === d))) board.next.push(m);
    else board.later.push(m);
  }
  return board;
}

export function roadmapModel(repo: RepoState, raw: unknown): RoadmapModel {
  const r = rec(raw);
  const milestones: MilestoneView[] = asArray(r.milestones).map((mRaw) => {
    const m = rec(mRaw);
    const id = str(m.id);
    const blockers = asArray(m.blockers).map((b) => blockerOf(id, b));
    const phases = asArray(m.phases).map((p) => phaseView(repo, p));
    const status = str(m.status);
    return {
      id,
      status,
      owner: str(m.owner) || 'runner',
      target: strOrNull(m.target),
      depends: asArray(m.depends).map(String),
      phases,
      blockers,
      done: phases.filter((p) => isDone(p.tile)).length,
      total: phases.length,
      tone: msTone(status, blockers),
    };
  });
  const phases = milestones.flatMap((m) => m.phases);
  const nxt = rec(r.next);
  const nextText = Object.keys(nxt).length ? `${str(nxt.milestone)} ${str(nxt.plan)}#${String(nxt.phase)}` : null;
  const lanes: PlanLane[] = (asArray(r.lanes).length ? asArray(r.lanes).map(String) : [...new Set(phases.map((p) => p.plan))]).map((plan) => ({
    plan,
    done: phases.filter((p) => p.plan === plan && isDone(p.tile)).length,
    total: phases.filter((p) => p.plan === plan).length,
  }));
  const blockers = milestones.flatMap((m) => m.blockers);
  const gates = Array.isArray(r.waiting)
    ? asArray(r.waiting).map((w) => blockerOf(str(rec(w).milestone), { ...rec(w), type: 'owner-gate' }))
    : milestones.filter((m) => !FINISHED.has(m.status)).flatMap((m) => m.blockers.filter((b) => b.type === 'owner-gate'));
  return {
    slug: str(r.roadmap),
    kind: 'roadmap',
    branch: strOrNull(r.branch),
    originCommit: strOrNull(r.origin_commit),
    milestones,
    lanes,
    gates,
    blockers,
    kpis: {
      phasesDone: phases.filter((p) => isDone(p.tile)).length,
      phasesTotal: phases.length,
      milestonesDone: int(r.done) || milestones.filter((m) => FINISHED.has(m.status)).length,
      milestonesTotal: int(r.total) || milestones.length,
      inProgress: phases.filter((p) => p.tile === 'in-progress').map((p) => p.ref),
      highRisk: phases.filter((p) => p.highRisk).length,
      next: nextText ?? 'none ready',
    },
    board: buildBoard(milestones),
    runner: runnerView(r.runner, nextText),
    detailError: strOrNull(r.detail_error),
  };
}

const tileOf = (v: unknown): Tile => (typeof v === 'string' && TILES.has(v) ? (v as Tile) : 'todo');
const defaultKey = (phase: string): string => phase.trim().split(/\s+/)[0]?.toLowerCase() ?? '';

/** The file stem of a plan path: the name a roadmap lane uses. */
export function planStemOf(path: string): string {
  return (path.split('/').pop() ?? '').replace(/\.md$/, '');
}

export function planRoadmapModel(repo: RepoState, plan: PlanView): RoadmapModel {
  const slug = planStemOf(plan.path);
  const msIds: string[] = [];
  let hasUnassigned = false;
  for (const row of plan.rows) {
    const ms = row.milestone?.trim() || null;
    if (ms) {
      if (!msIds.includes(ms)) msIds.push(ms);
    } else {
      hasUnassigned = true;
    }
  }
  if (hasUnassigned || msIds.length === 0) {
    if (!msIds.includes('Phases')) msIds.push('Phases');
  }
  const byMs = new Map<string, PhaseView[]>(msIds.map((id) => [id, []]));
  const allPhases: PhaseView[] = plan.rows.map((row, index) => {
    const key = row.key || defaultKey(row.phase);
    const prNums = Array.from(row.status.matchAll(/#(\d+)/g), (m) => Number(m[1]));
    const prs = prLinks(repo, prNums);
    const tile = row.state;
    const pv: PhaseView = {
      ref: `${slug}#${key}`,
      plan: slug,
      num: index + 1,
      name: row.phase,
      model: '',
      lane: '',
      risk: '',
      highRisk: false,
      tracker: row.status,
      tile,
      prs,
      stage: stageOf(prs, tile),
    };
    const msId = row.milestone?.trim() || 'Phases';
    byMs.get(msId)?.push(pv);
    return pv;
  });
  const milestones: MilestoneView[] = msIds.map((id, i) => {
    const phases = byMs.get(id) ?? [];
    const done = phases.filter((p) => isDone(p.tile)).length;
    const total = phases.length;
    const status =
      total > 0 && done === total
        ? 'done'
        : phases.some((p) => p.tile === 'in-progress' || isDone(p.tile))
          ? 'in-progress'
          : 'todo';
    return {
      id,
      status,
      owner: '',
      target: null,
      depends: i > 0 ? [msIds[i - 1]!] : [],
      phases,
      blockers: [],
      done,
      total,
      tone: msTone(status, []),
    };
  });
  const phasesDone = allPhases.filter((p) => isDone(p.tile)).length;
  const phasesTotal = allPhases.length;
  return {
    slug,
    kind: 'plan',
    branch: null,
    originCommit: null,
    milestones,
    lanes: [{ plan: slug, done: phasesDone, total: phasesTotal }],
    gates: [],
    blockers: [],
    kpis: {
      phasesDone,
      phasesTotal,
      milestonesDone: milestones.filter((m) => FINISHED.has(m.status)).length,
      milestonesTotal: milestones.length,
      inProgress: allPhases.filter((p) => p.tile === 'in-progress').map((p) => p.ref),
      highRisk: 0,
      next: allPhases.find((p) => !isDone(p.tile))?.name ?? '',
    },
    board: buildBoard(milestones),
    runner: { running: null, staleBatch: null, lastStop: null, lastStopAt: null, stopReason: null, errors: [], next: null },
    detailError: null,
  };
}

export function phaseDetail(
  m: RoadmapModel,
  plans: PlanView[],
  ref: string,
): { title: string; text: string | null; hasSection: boolean; planPath: string | null; key: string; phase: PhaseView } | null {
  const phase = m.milestones.flatMap((ms) => ms.phases).find((p) => p.ref === ref);
  if (!phase) return null;
  const plan = plans.find((p) => planStemOf(p.path) === phase.plan);
  const hash = ref.lastIndexOf('#');
  const key = (hash >= 0 ? ref.slice(hash + 1) : ref).toLowerCase();
  const hasSection = Boolean(plan?.phases && Object.prototype.hasOwnProperty.call(plan.phases, key));
  const sec = hasSection ? plan?.phases[key] : undefined;
  return {
    title: sec?.title ? sec.title : phase.name,
    text: typeof sec?.text === 'string' && sec.text.length > 0 ? sec.text : null,
    hasSection,
    planPath: plan?.path ?? null,
    key,
    phase,
  };
}

function planViews(raw: unknown): PlanView[] {
  return asArray(rec(raw).plans)
    .map((p) => rec(p))
    .filter((p) => !p.error && !['done', 'closed', 'archived'].includes(str(p.status).toLowerCase()))
    .map((p) => {
      const phases: Record<string, { title: string; text?: string }> = {};
      for (const [k, v] of Object.entries(rec(p.phases))) {
        const sec = rec(v);
        phases[k] = typeof sec.text === 'string' ? { title: str(sec.title), text: sec.text } : { title: str(sec.title) };
      }
      return {
        path: str(p.path),
        title: str(p.title) || str(p.path),
        rows: asArray(p.tracker).map((t) => {
          const r = rec(t);
          const phase = str(r.phase);
          return {
            phase,
            status: str(r.status),
            state: tileOf(r.state),
            key: str(r.key) || defaultKey(phase),
            milestone: str(r.milestone).trim() || null,
          };
        }),
        phases,
        open: int(p.open_rows),
        changedAt: typeof p.changed_at === 'number' && Number.isFinite(p.changed_at) ? p.changed_at : null,
        overlay: planOverlay(p.overlay),
        ...(str(p.goal) && { goal: str(p.goal) }),
        ...(Array.isArray(p.decisions) && {
          decisions: p.decisions.map((d) => ({ text: str(rec(d).text), date: str(rec(d).date) || null })).filter((d) => d.text),
        }),
      };
    });
}

/** Finished plans of a repo. A row with an error is skipped; an error or unchanged slot gives none. */
export function donePlanViews(repo: RepoState): DonePlanView[] {
  return asArray(rec(rec(repo.plans).done).plans)
    .map((p) => rec(p))
    .filter((p) => !p.error && str(p.path))
    .map((p) => ({
      path: str(p.path),
      title: str(p.title) || str(p.path),
      closedAt: typeof p.closed_at === 'number' && Number.isFinite(p.closed_at) ? p.closed_at : null,
      phases: int(p.phases),
      pr: typeof p.pr === 'number' && Number.isInteger(p.pr) && p.pr > 0 ? (prLinks(repo, [p.pr])[0] ?? null) : null,
    }));
}

/** The Roadmap tab model of one repo (R48, R49). */
export function deriveRoadmaps(repo: RepoState): RepoRoadmaps {
  const slot = rec(repo.roadmaps);
  const repoError = strOrNull(repo.error) ?? strOrNull(slot.error);
  const roadmaps: RoadmapModel[] = [];
  const errors: RoadmapError[] = [];
  for (const raw of asArray(slot.roadmaps)) {
    const e = rec(raw);
    if (str(e.error)) errors.push({ slug: str(e.roadmap), error: str(e.error) });
    else if (str(e.roadmap)) roadmaps.push(roadmapModel(repo, e));
  }
  const plans = planViews(repo.plans);
  const named = new Set(roadmaps.flatMap((r) => r.lanes.map((l) => l.plan)));
  const otherPlans = plans.filter((p) => p.rows.length > 0 && p.open > 0 && !named.has(planStemOf(p.path)));
  const base = { roadmaps, errors, plans, otherPlans, repoError, done: donePlanViews(repo) };
  if (roadmaps.length || errors.length) return { mode: 'roadmaps', ...base };
  if (repoError && !repo.roadmaps && !repo.plans) return { mode: 'error', ...base };
  if (plans.length) return { mode: 'plans', ...base };
  return { mode: repoError ? 'error' : 'none', ...base };
}

/** One roadmap opens directly; several, or any read error, show the list (R48). */
export const opensDirectly = (m: RepoRoadmaps): boolean => m.mode === 'roadmaps' && m.roadmaps.length === 1 && m.errors.length === 0;

export interface ListRow {
  slug: string;
  branch: string | null;
  milestonesDone: number;
  milestonesTotal: number;
  phasesDone: number;
  phasesTotal: number;
  pct: number;
  next: string;
  runner: string;
  gates: number;
  dots: { id: string; status: string }[];
  tone: 'wait' | 'block' | 'done' | 'prog' | 'todo';
}

/** The list card of one roadmap (parity P17). */
export function listRow(m: RoadmapModel): ListRow {
  const blocked = m.milestones.flatMap((x) => x.phases).filter((p) => p.tile === 'blocked').length;
  const { phasesDone, phasesTotal } = m.kpis;
  const tone = m.gates.length ? 'wait' : blocked ? 'block' : phasesTotal && phasesDone >= phasesTotal ? 'done' : m.kpis.inProgress.length || phasesDone ? 'prog' : 'todo';
  const run = m.runner;
  return {
    slug: m.slug,
    branch: m.branch,
    milestonesDone: m.kpis.milestonesDone,
    milestonesTotal: m.kpis.milestonesTotal,
    phasesDone,
    phasesTotal,
    pct: phasesTotal ? Math.round((100 * phasesDone) / phasesTotal) : 0,
    next: m.runner.next ?? 'none ready',
    runner: run.running || run.stopReason === 'running' ? 'running' : run.stopReason ? `stopped: ${run.stopReason}` : 'idle',
    gates: m.gates.length,
    dots: m.milestones.map((x) => ({ id: x.id, status: x.status })),
    tone,
  };
}

export interface ReadyGate {
  roadmap: string;
  milestone: string;
  reason: string;
  check: string;
  /** Stable across polls: roadmap, milestone and the gate's place among that milestone's gates. */
  id: string;
}

/**
 * Owner gates of unfinished milestones whose dependencies are all finished: the gates the owner can act on now (P24).
 * One that waits behind an open dependency is not an Inbox item yet. It leaves this list when the roadmap no longer
 * names it (the gate is recorded) or its milestone is finished.
 */
export function readyGates(repo: RepoState): ReadyGate[] {
  const out: ReadyGate[] = [];
  for (const r of deriveRoadmaps(repo).roadmaps) {
    const status = new Map(r.milestones.map((m) => [m.id, m.status]));
    for (const m of r.milestones) {
      if (FINISHED.has(m.status) || !m.depends.every((d) => FINISHED.has(status.get(d) ?? ''))) continue;
      m.blockers
        .filter((b) => b.type === 'owner-gate')
        .forEach((b, i) => out.push({ roadmap: r.slug, milestone: m.id, reason: b.reason, check: b.check, id: `${r.slug}:${m.id}:${i}` }));
    }
  }
  return out;
}

/** Open owner gates over every roadmap of a repo: the Roadmap tab label count (parity P3). */
export const gateCount = (m: RepoRoadmaps): number => m.roadmaps.reduce((n, r) => n + r.gates.length, 0);

export interface Match {
  /** Milestone ids to show, and to open. */
  milestones: Set<string>;
  /** Phase refs to show. */
  phases: Set<string>;
  count: number;
}

const has = (hay: string, q: string): boolean => hay.toLowerCase().includes(q);

/**
 * Search (parity P16). A phase matches on its ref, name, model, lane, risk, Tracker cell and PR numbers; a milestone on
 * its id, status, owner and target. A milestone that matches shows all its phases. Empty text gives null (no filter).
 */
export function filterRoadmap(m: RoadmapModel, text: string): Match | null {
  const q = text.trim().toLowerCase();
  if (!q) return null;
  const out: Match = { milestones: new Set(), phases: new Set(), count: 0 };
  for (const ms of m.milestones) {
    const own = has([ms.id, ms.status, ms.owner, ms.target ?? ''].join(' '), q);
    let hit = false;
    for (const p of ms.phases) {
      const match = has([p.ref, p.name, p.model, p.lane, p.risk, p.tracker, p.prs.map((x) => `#${x.number}`).join(' ')].join(' '), q);
      if (match || own) {
        out.phases.add(p.ref);
        hit = true;
      }
      if (match) out.count += 1;
    }
    if (own) out.count += 1;
    if (own || hit) out.milestones.add(ms.id);
  }
  return out;
}

/** The label of the Roadmap tab: the gate count joins it (parity P3). */
export function roadmapTabLabel(repo: RepoState): string {
  const n = gateCount(deriveRoadmaps(repo));
  return n > 0 ? `Roadmap · ${n} gate${n === 1 ? '' : 's'}` : 'Roadmap';
}

/** The data of the Roadmap tab is old when the collector source is down or stale (spec section 6). */
export const collectorStale = (state: HubState): boolean => !state.sources.collector.ok || state.sources.collector.stale;

export const OLD_FETCH_S = 24 * 3600;

/** The branch progress note of the plans slot: how many plans show a PR branch, or why the overlay is off. */
function overlayText(raw: unknown): string {
  if (!raw) return '';
  const o = rec(raw);
  const count = typeof o.count === 'number' ? o.count : 0;
  if (o.state === 'on') return count === 1 ? ' · 1 plan from a PR branch' : count > 1 ? ` · ${count} plans from PR branches` : '';
  if (o.state === 'off') return ` · branch progress off (${str(o.reason) || 'unknown'})`;
  return '';
}

export function planSourceText(slot: unknown, nowMs: number): { text: string; old: boolean } | null {
  const s = rec(slot);
  const source = str(s.source);
  if (!source) return null;
  if (source === 'working-tree') {
    return { text: 'Plans from the working tree (no origin branch found)', old: false };
  }
  const commit = str(s.commit).slice(0, 7);
  const commitAt = typeof s.commit_at === 'number' ? s.commit_at : null;
  const at = typeof s.fetched_at === 'number' ? s.fetched_at : null;
  const text =
    `Plans from ${source}` +
    (commit ? ` @ ${commit}` : '') +
    (commitAt !== null ? ` · commit ${ageText(new Date(commitAt * 1000).toISOString(), nowMs)}` : '') +
    (at === null ? ' · fetch time unknown' : ` · last fetch ${ageText(new Date(at * 1000).toISOString(), nowMs)}`) +
    overlayText(s.overlay);
  return { text, old: at !== null && nowMs / 1000 - at > OLD_FETCH_S };
}

export type RoadmapView = 'timeline' | 'board';
export const VIEW_KEY = 'caddis.hub.roadmapView';

export function readView(s: Pick<Storage, 'getItem'> | null): RoadmapView {
  if (!s) return 'timeline';
  try {
    return s.getItem(VIEW_KEY) === 'board' ? 'board' : 'timeline';
  } catch {
    return 'timeline';
  }
}

export function writeView(s: Pick<Storage, 'setItem'> | null, v: RoadmapView): void {
  if (!s) return;
  try {
    s.setItem(VIEW_KEY, v);
  } catch {
    // ignore storage errors
  }
}
