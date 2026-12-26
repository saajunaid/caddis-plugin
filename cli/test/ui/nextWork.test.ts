import { describe, expect, it } from 'vitest';
import { planHref } from '../../ui/src/next/route';
import { deriveInbox } from '../../ui/src/inbox/derive';
import { buildModel, NEEDS_YOU_MS, type HubModel, type WaitItem } from '../../ui/src/next/model';
import { snapshotOf } from '../../ui/src/next/replay/changes';
import { plainWords, questionTitle } from '../../ui/src/next/text';
import type { HubState } from '../../ui/src/types';
import { SAMPLE_NOW, sampleState, type Json } from './nextSample';

/** What needs the owner now, what is older, and who works on what. */
const now = Date.parse(SAMPLE_NOW);
const DAY = 24 * 3_600_000;
const ago = (days: number): string => new Date(now - days * DAY).toISOString();

function model(change?: (s: Json) => void, hidden: string[] = []): HubModel {
  const state = sampleState(change) as HubState;
  return buildModel(state, deriveInbox(state, now).items, now, {}, new Set(hidden));
}
const pick = (list: WaitItem[], id: string): WaitItem | undefined => list.find((w) => w.id.includes(id));
const shopPr = (s: Json, n: number): Json => s.repos[0].github.prs.find((p: Json) => p.number === n);
const web = (s: Json): Json => s.sessions.find((x: Json) => x.session_id === 'demo-session-web');
const chat = (m: HubModel, id: string) => m.chats.find((c) => c.id === id);
const card = (m: HubModel, id: string) => m.cards.find((c) => c.id === id);
const STEP = 'step:acme/shop/p-shop#4';

describe('what needs the owner now', () => {
  it('takes a gate, a question or a pull request only for 14 days', () => {
    expect(NEEDS_YOU_MS).toBe(14 * DAY);
    const at = (days: number) => model((s) => {
      s.repos[0].relays.relays[0].updated_at = ago(days);
      s.inbox.items[1].since = ago(days);
      shopPr(s, 213).updated_at = ago(days);
    });
    for (const id of ['shop-schema', 'catalog-q1', 'pr:acme/shop:213']) {
      expect(pick(at(13.9).waiting, id), id).toBeTruthy();
      expect(pick(at(14.1).waiting, id), id).toBeUndefined();
      expect(pick(at(14.1).older, id)?.group, id).toBe('older');
    }
    expect(at(14.1).counts.waiting).toBe(at(13.9).counts.waiting - 3);
  });

  it('keeps a release and a chat at any age', () => {
    const m = model((s) => {
      s.inbox.items[0].since = ago(40);
      for (const x of s.sessions) if (x.waiting_since) x.waiting_since = ago(40);
    });
    expect(m.waiting.filter((w) => w.kind === 'prod' || w.kind === 'waiting')).toHaveLength(3);
  });

  it('puts an item with no known date to the older ones, and dates a roadmap gate by its plans', () => {
    expect(pick(model((s) => { s.inbox.items[1].since = null; }).older, 'catalog-q1')).toBeTruthy();
    const gate = (changed: number | undefined) => model((s) => {
      const [road] = s.repos[0].roadmaps.roadmaps;
      for (const m of road.milestones) m.depends = [];
      const phases = road.milestones[2].phases as Json[];
      phases.push({ ...road.milestones[1].phases[1], ref: 'p-shop#5', plan: 'p-shop' });
      s.repos[0].plans.plans[0].changed_at = changed;
    });
    expect(pick(gate(now / 1000 - 3600).waiting, 'rmgate')?.title).toMatch(/^Decide: .+, step S3$/);
    expect(pick(gate(now / 1000 - 40 * 86_400).older, 'rmgate')).toBeTruthy();
    expect(pick(gate(undefined).older, 'rmgate')).toBeTruthy();
  });

  it('dates a gate by its plans also when they are all done, in their folder or closed', () => {
    const gate = (days: number, closed: boolean) => model((s) => {
      const [road] = s.repos[0].roadmaps.roadmaps;
      for (const m of road.milestones) {
        m.depends = [];
        for (const p of m.phases) Object.assign(p, { tile: 'done', tracker: 'done' });
      }
      road.milestones[2].phases = [{ ...road.milestones[1].phases[1], ref: 'p-shop#5', plan: 'p-shop' }];
      const { plans } = s.repos[0].plans;
      for (const row of plans[0].tracker) Object.assign(row, { status: 'done', state: 'done' });
      plans[0].changed_at = now / 1000 - days * 86_400;
      if (closed) s.repos[0].plans = { ...s.repos[0].plans, plans: [], done: { plans: [{ path: '.caddis/plans/done/p-shop.md', title: 'Shop', closed_at: plans[0].changed_at, phases: 5, pr: null }] } };
    });
    for (const closed of [false, true]) {
      expect(gate(1, closed).plans.some((p) => p.name === 'p-shop')).toBe(false);
      expect(pick(gate(1, closed).waiting, 'rmgate')?.since, String(closed)).toBe(ago(1));
      expect(pick(gate(15, closed).older, 'rmgate'), String(closed)).toBeTruthy();
    }
  });

  it('numbers a pull request also when its title has no number', () => {
    const m = model((s) => { s.inbox.items[2].title = 'search filters'; });
    expect(pick(m.waiting, 'pr:')?.title).toBe('Merge #213: Search filters');
  });

  it('gives a hidden item no "Not now"', () => {
    const old = (s: Json) => { s.inbox.items[1].since = ago(40); };
    const { mark, answers } = pick(model(old).older, 'catalog-q1')!;
    expect(answers.map((a) => a.kind)).toContain('skip');
    expect(pick(model(old, [mark]).hidden, 'catalog-q1')!.answers.map((a) => a.kind)).toEqual(['copy']);
  });

  it('leaves a green docs pull request to a session', () => {
    for (const title of ['#213 docs(plan): search filters', '#213 docs: search filters']) {
      const m = model((s) => { s.inbox.items[2].title = title; });
      expect(pick(m.waiting, 'pr:')).toBeUndefined();
      expect(pick(m.older, 'pr:')).toMatchObject({ title: '#213: Search filters', why: 'A session can merge this.' });
      expect(card(m, 'pr:acme/shop:213')?.status).toBe('review');
    }
  });

  it('never lists a coordinator that does not answer, and gives a question to copy in the place of dead buttons', () => {
    const m = model((s) => {
      s.repos[0].coordinator.responding = false;
      s.repos[0].coordinator.status = 'down';
      s.repos[0].actions.enabled = false;
    });
    expect([...m.waiting, ...m.older].filter((w) => /coordinator|hub/.test(w.kind))).toEqual([]);
    for (const [id, file, what] of [['shop-schema', '.caddis/relay/shop-schema.md', 'P2-OG1'], ['billing-export', '.caddis/relay/billing-export.md', 'what blocks it'], ['catalog-q1', '.caddis/', 'Which currency']] as const) {
      const [copy] = pick(m.waiting, id)!.answers;
      expect(copy).toMatchObject({ kind: 'copy', label: 'Copy the question' });
      const { text } = copy as { text: string };
      expect(text).toContain(file);
      expect(text).toContain(what);
      expect(text).toContain('ask me with the question tool');
    }
    // A coordinator that answers keeps its buttons.
    expect(pick(model().waiting, 'shop-schema')!.answers.map((a) => a.kind)).toContain('act');
  });

  it('names the parked file and the number of a question', () => {
    const m = model((s) => { s.inbox.items[1].why = 'parked in .caddis/parking-lot/catalog.md item 3'; });
    expect((pick(m.waiting, 'catalog-q1')!.answers[0] as { text: string }).text).toMatch(/read \.caddis\/parking-lot\/catalog\.md and find question 3: "Which/);
  });

  it('hides an older item until it changes, and never one that needs the owner now', () => {
    const old = (since: string) => (s: Json): void => { s.inbox.items[1].since = since; };
    const { mark } = pick(model(old('2026-09-01')).older, 'catalog-q1')!;
    const m = model(old('2026-09-01'), [mark]);
    expect(pick(m.older, 'catalog-q1')).toBeUndefined();
    expect(pick(m.hidden, 'catalog-q1')?.group).toBe('hidden');
    expect(pick(model(old('2026-09-02'), [mark]).older, 'catalog-q1')).toBeTruthy();
    const fresh = pick(model().waiting, 'catalog-q1')!;
    expect(pick(model(undefined, [fresh.mark]).waiting, 'catalog-q1')).toBeTruthy();
  });
});

describe('titles say what to do', () => {
  it('has no command, no path and no code of a list', () => {
    expect(questionTitle('Old mirror `git.demo:80/acme/shop`. Archive it, or leave it?')).toBe('Old mirror shop: Archive it, or leave it?');
    expect(questionTitle('check_basket hook. Keep it?')).toBe('check_basket hook: Keep it?');
    expect(questionTitle('AB-12 (also C3) - Run the line plan (goes last).')).toBe('Decide: Run the line plan (goes last)');
    expect(questionTitle('AB-12 - Give `docs/how/to-run.md` to the team. Repo: shop.')).toBe('Decide: Give to-run to the team');
    expect(questionTitle('Run `npm run build --all` first. Is it safe?')).toBe('Run a command first: Is it safe?');
    expect(questionTitle('Which currency do we show first? Two prices.')).toBe('Which currency do we show first?');
    expect(plainWords('see `~/.demo/hooks/check.p')).toBe('see check');
    expect(plainWords('and/or, 24/10/2026, acme/shop')).toBe('and/or, 24/10/2026, acme/shop');
    expect(questionTitle(`${'very long words '.repeat(12)}?`).length).toBeLessThanOrEqual(80);
  });

  it('keeps the words of the source for the item page', () => {
    const { waiting } = model();
    expect(pick(waiting, 'shop-schema')).toMatchObject({ title: 'Decide: shop schema, step P2-OG1', source: { text: 'Gate P2-OG1: owner approval needed' } });
    expect(pick(waiting, 'billing-export')?.title).toBe('Decide: billing export');
    expect(pick(waiting, 'pr:')?.title).toBe('Merge #213: Search filters');
    expect(pick(waiting, 'demo-session-api')?.title).toBe('Answer the chat demo-session-api');
    for (const w of waiting) expect(w.title.length).toBeLessThanOrEqual(80);
  });
});

describe('working now', () => {
  it('lists the busy chats, then the ones that wait for the owner, then the idle ones', () => {
    const m = model();
    expect(m.chats.map((c) => [c.name, c.state])).toEqual([
      ['demo-session-web', 'run'], ['demo-session-api', 'you'], ['demo-session-export', 'you'], ['demo-session-peer', 'idle'], ['demo-session-new', 'idle'],
    ]);
    expect(chat(m, 'demo-session-web')).toMatchObject({ repo: 'acme/shop', goal: 'Save the basket on the server', age: '2 min ago', onStep: true });
    expect(chat(m, 'demo-session-web')!.text).toMatch(/^p-shop, phase 4: \S/);
    expect(chat(m, 'demo-session-api')?.href).toContain('#/item/waiting');
  });

  it('says a pull request or a branch when there is no named work, and is honest when there is nothing', () => {
    const text = (live: Json | undefined, change?: (s: Json) => void) => chat(model((s) => { web(s).live = live; change?.(s); }), 'demo-session-web')!.text;
    const on = (branch: string | null): Json => ({ work: branch && `branch.${branch}`, phase: null, goal: null, branch, updated_at: null });
    expect(text(on('feat/filters'), (s) => { shopPr(s, 217).head_ref = 'feat/filters'; })).toBe('#217: Gift cards at checkout');
    expect(text(on('feat/filters'))).toBe('Branch feat/filters');
    expect(text(on('main'))).toBe('Its work is not named');
    expect(text(undefined)).toBe('Its work is not named');
    expect(text({ ...on(null), work: 'p-other', phase: '2' })).toBe('p-other, phase 2');
    expect(text({ ...on(null), work: 'p-shop', phase: '1' })).toBe('p-shop'); // that phase is done, so the chat works on something else
  });

  it('shows no chat outside the repos of the owner and none that ended', () => {
    const m = model((s) => {
      web(s).repo_path = '/tmp/demo';
      s.sessions[0].status = 'done';
    });
    expect(m.chats.map((c) => c.id)).not.toContain('demo-session-web');
    expect(m.chats.map((c) => c.id)).not.toContain('demo-session-api');
    expect(card(m, 'session:demo-session-web')).toBeUndefined();
  });
});

describe('a chat that works', () => {
  it('links to its plan, also when an old question is still on it', () => {
    const m = model((s) => Object.assign(web(s), { status: 'busy', waiting_class: 'owner', waiting_since: ago(3) }));
    expect(chat(m, 'demo-session-web')).toMatchObject({ state: 'run', href: expect.stringContaining('#/plan') });
    expect(chat(m, 'demo-session-web')?.age).toBe('2 min ago');
  });
});

describe('running, paused and in review', () => {
  it('names the open pull request of a branch, not one that merged between two reads', () => {
    const m = model((s) => {
      web(s).live = { ...web(s).live, work: null, phase: null };
      shopPr(s, 218).head_ref = 'feat/basket';
      s.repos[0].github.prs.unshift({ ...shopPr(s, 217), number: 209, head_ref: 'feat/basket' });
    });
    expect(chat(m, 'demo-session-web')?.text).toMatch(/^#218: /);
  });

  it('counts one piece of work once: the chat and its step are one card', () => {
    const m = model();
    expect(card(m, STEP)).toMatchObject({ status: 'run', sub: 'demo-session-web works on it' });
    expect(card(m, 'session:demo-session-web')).toBeUndefined();
    expect(m.counts.running).toBe(1);
  });

  it('gives a second chat on the same step a card of its own', () => {
    const m = model((s) => s.sessions.push({ ...web(s), session_id: 'demo-two', name: 'demo-two' }));
    expect(m.counts.running).toBe(2);
    expect(card(m, 'session:demo-two')?.status).toBe('run');
  });

  it('pauses a step that nobody works on', () => {
    const m = model((s) => { s.sessions = []; });
    expect(card(m, STEP)).toMatchObject({ stage: 'code', status: 'pause', sub: 'No chat works on it now' });
    expect(m.counts.running).toBe(0);
    // It is the same work as before in "Since you last looked".
    expect(snapshotOf(m)[STEP]).toBe('run');
  });

  it('gives a step to a busy chat with no named work only when the plan changed in 48 hours', () => {
    const with_ = (hours: number) => model((s) => {
      delete web(s).live;
      s.repos[0].plans.plans[0].changed_at = now / 1000 - hours * 3600;
    });
    expect(card(with_(47), STEP)).toMatchObject({ status: 'run', sub: 'demo-session-web works in this repo' });
    expect(with_(47).counts.running).toBe(1);
    expect(card(with_(49), STEP)).toMatchObject({ status: 'pause', sub: 'No change since 22 October' });
    expect(card(with_(49), 'session:demo-session-web')?.status).toBe('run');
    expect(with_(49).counts.running).toBe(1);
  });

  it('does not take a step for a chat that works on another plan', () => {
    const m = model((s) => { web(s).live = { ...web(s).live, work: 'p-other', phase: null }; });
    expect(card(m, STEP)?.status).toBe('pause');
    expect(m.counts.running).toBe(1);
  });

  it('lets a step run with no chat while the pull request of its plan changed in 24 hours', () => {
    const with_ = (hours: number, draft: boolean) => model((s) => {
      s.sessions = [];
      s.repos[0].plans.plans[0].overlay = { pr: 218, draft, also: [] };
      Object.assign(shopPr(s, 218), { draft, updated_at: new Date(now - hours * 3_600_000).toISOString() });
    });
    expect(card(with_(23, true), STEP)?.status).toBe('run');
    expect(card(with_(23, true), 'pr:acme/shop:218')).toBeUndefined();
    // An open pull request that is no draft tells more than the step.
    expect(card(with_(23, false), STEP)).toBeUndefined();
    expect(card(with_(23, false), 'pr:acme/shop:218')?.status).toBe('review');
    expect(card(with_(25, true), STEP)?.status).toBe('pause');
    expect(card(with_(25, false), STEP)).toBeUndefined();
    expect(card(with_(25, false), 'pr:acme/shop:218')?.status).toBe('review');
    expect(card(with_(25, true), 'pr:acme/shop:218')).toBeTruthy();
  });

  it('counts a review for 14 days, and puts the older ones behind', () => {
    const all = model().counts.review;
    const m = model((s) => { shopPr(s, 223).updated_at = '2026-10-01T09:00:00Z'; });
    expect(m.counts.review).toBe(all - 1);
    expect(m.cards.filter((c) => c.stage === 'review').at(-1)).toMatchObject({ id: 'pr:acme/shop:223', status: 'pause', sub: 'No change since 1 October' });
  });
});

describe('which step a chat takes', () => {
  const two = (first: Json, second: Json) => (s: Json) => {
    const plan = s.repos[0].plans.plans[0];
    plan.tracker[4] = { phase: '5', status: 'in progress', state: 'in-progress' };
    Object.assign(web(s), first);
    s.sessions.push({ ...web(s), session_id: 'demo-two', name: 'demo-two', ...second });
  };
  const live = (more: Json) => ({ live: { work: 'p-shop', phase: null, branch: null, ...more } });

  it('lets a chat that names a phase take it first; a chat with no phase takes a free one', () => {
    const m = model(two(live({}), live({ phase: '4' })));
    expect(chat(m, 'demo-two')?.href).toBe(planHref('acme/shop/p-shop', '4'));
    expect(chat(m, 'demo-session-web')?.href).toBe(planHref('acme/shop/p-shop', '5'));
    expect(m.chats.map((c) => c.id).indexOf('demo-session-web')).toBeLessThan(m.chats.map((c) => c.id).indexOf('demo-two'));
  });

  it('trims the words of a live file, and reads empty ones as not known', () => {
    const spaced = model((s) => { web(s).live = { work: ' p-shop ', phase: ' phase 4 ', branch: ' ' }; });
    expect(chat(spaced, 'demo-session-web')?.href).toBe(planHref('acme/shop/p-shop', '4'));
    const empty = model((s) => { web(s).live = { work: 'branch.', phase: '', branch: '' }; });
    expect(chat(empty, 'demo-session-web')?.text).toBe('Its work is not named');
  });

  it('links to the plan, not to a step that is done', () => {
    const m = model((s) => { web(s).live = { work: 'p-shop', phase: '1', branch: null }; });
    expect(chat(m, 'demo-session-web')?.href).toBe(planHref('acme/shop/p-shop'));
  });
});
