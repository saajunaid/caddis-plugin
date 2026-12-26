import { repoLabel, samePath } from '../inbox/derive';
import { ageText as clockAge } from '../shell/format';
import type { HubState } from '../types';
import type { PlanView, PrView } from './model';
import { itemHref, planHref } from './route';
import { prNote } from './stages';
import { dayText, isToday } from './text';

/** Who works on what now. Pure. A guess never becomes a fact: a chat row says only what its live file or its branch says. */

const HOUR_MS = 3_600_000;
/** A step runs while its open pull request changed in this time, also with no chat. */
const PR_RUNS_MS = 24 * HOUR_MS;
/** A step can belong to a busy chat that names no work when its plan file changed in this time. */
const PLAN_RUNS_MS = 48 * HOUR_MS;

export const isRecent = (iso: string | null, now: number, ms: number): boolean => iso !== null && now - Date.parse(iso) <= ms;

/** A chat of a repo that is still open. `id` is its session id. */
export interface Chat {
  id: string;
  name: string;
  repo: string;
  /** `run`: it is busy. `you`: it waits for the owner. `idle`: open, and nothing happens. */
  state: 'run' | 'you' | 'idle';
  /** What it works on, in words. */
  text: string;
  goal: string | null;
  /** "5 min ago". Empty: not known. */
  age: string;
  href: string | null;
  /** A step card of the pipeline shows this chat, so it needs no card of its own. */
  onStep: boolean;
}

/** The words of a live file. Empty is not known. */
const word = (v: string | null | undefined): string | null => v?.trim() || null;

const BUSY = new Set(['busy', 'running', 'working']);
const OVER = new Set(['done', 'failed', 'stopped']);
const ORDER = { run: 0, you: 1, idle: 2 };

/** The open chats, and the plans with the steps that really run. Every other step "in progress" is paused. */
export function readWork(state: HubState, plans: PlanView[], prs: PrView[], now: number): { chats: Chat[]; plans: PlanView[] } {
  const chats = new Map<string, Chat>();
  /** The chat of a step, by `<plan id>#<step>`. One chat takes one step, and one step takes one chat. */
  const held = new Map<string, { chat: string; note: string }>();
  const hold = (id: string, chat: Chat, words: string): void => {
    if (chat.state !== 'run' || held.has(id)) return;
    held.set(id, { chat: chat.id, note: `${chat.name} ${words}` });
    chat.onStep = true;
  };
  const unnamed: [Chat, PlanView[]][] = [];
  // Chats that name a phase take their step first. A chat with no phase takes a step that is free then.
  const sessions = [...state.sessions].sort((a, b) => Number(!word(a.live?.phase)) - Number(!word(b.live?.phase)));
  const order = state.sessions.map((s) => s.session_id);
  for (const s of sessions) {
    const repo = state.repos.find((r) => samePath(r.path, s.repo_path));
    if (!repo || OVER.has(s.status) || chats.has(s.session_id)) continue;
    const label = repoLabel(repo);
    const mine = plans.filter((p) => samePath(p.repoPath, repo.path));
    const live = s.live;
    const work = word(live?.work);
    const onBranch = work?.startsWith('branch.') ? word(work.slice(7)) : null;
    const named = work?.startsWith('branch.') ? null : work;
    const phase = word(live?.phase)?.replace(/^(phase|step)\s+/i, '') ?? null;
    const plan = mine.find((p) => p.name === named);
    const step = plan?.steps.find((x) => (phase === null ? x.status === 'run' && !held.has(`${plan.id}#${x.key}`) : x.key.toLowerCase() === phase.toLowerCase()));
    const branch = word(live?.branch) ?? onBranch;
    // `prs` says which are open: one that merged between two reads of GitHub is in the open list too.
    const numbers = branch === null ? [] : (repo.github?.prs ?? []).filter((p) => p.head_ref === branch).map((p) => p.number);
    const pr = prs.find((p) => p.repo === label && numbers.includes(p.number) && p.stage !== 'done');
    const doing = BUSY.has(s.status) ? 'run' : s.waiting_class === 'owner' ? 'you' : 'idle';
    const chat: Chat = {
      id: s.session_id, name: s.name ?? s.session_id.slice(0, 8), repo: label, goal: live?.goal ?? null, onStep: false,
      state: doing,
      age: [doing === 'run' ? null : s.waiting_since, live?.updated_at].flatMap((t) => (t ? [clockAge(t, now)] : []))[0] ?? '',
      text: named !== null ? `${named}${phase === null || step?.status === 'done' ? '' : `, phase ${phase}`}${step && step.status !== 'done' ? `: ${step.title}` : ''}`
        : pr ? `#${pr.number}: ${pr.title}`
          : branch !== null && !/^(main|master)$/.test(branch) ? `Branch ${branch}` : 'Its work is not named',
      href: doing === 'you' ? itemHref(`waiting:${s.session_id}`) : plan ? planHref(plan.id, step?.status === 'done' ? undefined : step?.key) : (pr?.url ?? null),
    };
    chats.set(chat.id, chat);
    if (plan && step && (step.status === 'run' || step.status === 'todo')) hold(`${plan.id}#${step.key}`, chat, 'works on it');
    if (named === null && !pr) unnamed.push([chat, mine]);
  }
  for (const [chat, mine] of unnamed) {
    const free = mine.filter((p) => isRecent(p.changedAt, now, PLAN_RUNS_MS)).flatMap((p) => p.steps.filter((s) => s.status === 'run').map((s) => `${p.id}#${s.key}`));
    const id = free.find((x) => !held.has(x));
    if (id) hold(id, chat, 'works in this repo');
  }
  return {
    chats: [...chats.values()].sort((a, b) => ORDER[a.state] - ORDER[b.state] || order.indexOf(a.id) - order.indexOf(b.id)),
    plans: plans.map((p) => {
      const pr = prs.find((x) => x.repo === p.repo && x.number === p.overlay?.pr && x.stage !== 'done');
      const active = pr && isRecent(pr.updatedAt, now, PR_RUNS_MS) ? pr : null;
      const quiet = p.changedAt && !isToday(p.changedAt, now) ? `No change since ${dayText(p.changedAt)}` : 'No chat works on it now';
      return {
        ...p,
        steps: p.steps.map((s) => {
          const by = held.get(`${p.id}#${s.key}`);
          if (by) return { ...s, ...by, status: 'run' as const };
          if (s.status !== 'run') return s;
          return active ? { ...s, note: `#${active.number}: ${prNote(active)}` } : { ...s, status: 'pause' as const, note: quiet };
        }),
      };
    }),
  };
}
