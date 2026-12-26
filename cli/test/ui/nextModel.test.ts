import { describe, expect, it } from 'vitest';
import { deriveInbox } from '../../ui/src/inbox/derive';
import { answerNote, buildModel, countChecks, GROUPS, type Approved, type HubModel } from '../../ui/src/next/model';
import { itemHref, parseRoute, planHref } from '../../ui/src/next/route';
import { STAGES, stageAt } from '../../ui/src/next/stages';
import { ageText, clockText, plainTitle } from '../../ui/src/next/text';
import type { HubState } from '../../ui/src/types';
import { SAMPLE_NOW, sampleState, type Json } from './nextSample';

const now = Date.parse(SAMPLE_NOW);
const RELEASE = 'prod:acme/shop:501';

function model(change?: (s: Json) => void, approved: Approved = {}): HubModel {
  const state = sampleState(change) as HubState;
  return buildModel(state, deriveInbox(state, now).items, now, approved);
}
const stageOf = (m: HubModel, id: string) => m.cards.find((c) => c.id === id)?.stage;
const shopPr = (s: Json, n: number): Json => s.repos[0].github.prs.find((p: Json) => p.number === n);

describe('stages', () => {
  it('puts each piece of work in one stage', () => {
    const m = model();
    expect(stageOf(m, 'pr:acme/shop:212')).toBe('review');
    expect(stageOf(m, 'pr:acme/shop:213')).toBe('merge');
    expect(stageOf(m, 'pr:acme/shop:214')).toBe('tests');
    expect(stageOf(m, 'pr:acme/shop:209')).toBe('done');
    expect(stageOf(m, RELEASE)).toBe('prod');
    expect(stageOf(m, 'step:acme/shop/p-shop#4')).toBe('code');
    expect(stageOf(m, 'step:acme/shop/p-shop#5')).toBe('plan');
    expect(new Set(m.cards.map((c) => c.id)).size).toBe(m.cards.length);
    // Step 3 has an open pull request: that card shows it.
    expect(stageOf(m, 'step:acme/shop/p-shop#3')).toBeUndefined();
  });

  it('has the same numbers in the headline and in the stages', () => {
    const m = model();
    const count = (stage: string): number => m.cards.filter((c) => c.stage === stage).length;
    expect(m.counts).toEqual({ waiting: m.waiting.length, running: count('code'), review: count('review'), blocked: m.blocked.length });
  });

  it('keeps a red pull request in review while other checks run, and never says that it can merge', () => {
    const m = model((s) => {
      shopPr(s, 214).checks.push({ name: 'e2e', status: 'completed', conclusion: 'failure', required: true });
      shopPr(s, 214).reviewed_at = '2026-10-24T10:40:00Z';
    });
    expect(stageOf(m, 'pr:acme/shop:214')).toBe('review');
    expect(m.prs.find((p) => p.number === 214)?.checks).toEqual({ pass: 2, fail: 1, run: 1, failed: ['e2e'] });
  });

  it('keeps a reviewed draft in review', () => {
    const m = model((s) => Object.assign(shopPr(s, 217), { draft: true, reviewed_at: '2026-10-24T10:00:00Z' }));
    expect(stageOf(m, 'pr:acme/shop:217')).toBe('review');
  });

  it('puts the newest change in front', () => {
    const times = model().cards.filter((c) => c.stage === 'review').map((c) => c.changedAt ?? '');
    expect(times).toEqual([...times].sort().reverse());
  });

  it('has one card for a pull request that merges while the hub reads', () => {
    const m = model((s) => { s.repos[0].github.merged.push({ ...s.repos[0].github.merged[0], number: 213 }); });
    expect(m.prs.filter((p) => p.number === 213).map((p) => p.stage)).toEqual(['done']);
    expect(m.cards.filter((c) => c.id === 'pr:acme/shop:213')).toHaveLength(1);
  });

  it('never puts a draft in merge, also when the list says that it can merge', () => {
    expect(stageOf(model((s) => { shopPr(s, 213).draft = true; }), 'pr:acme/shop:213')).toBe('review');
  });

  it('shows only today in "Done today"', () => {
    const m = model((s) => { s.repos[0].github.merged[0].merged_at = '2026-10-23T10:00:00Z'; });
    expect(stageOf(m, 'pr:acme/shop:209')).toBeUndefined();
    expect(m.prs.some((p) => p.number === 209)).toBe(true);
  });

  it('works with a hub that does not send the new fields', () => {
    const m = model((s) => {
      for (const r of s.repos) {
        delete r.github.merged;
        for (const p of r.github.prs) for (const k of ['created_at', 'tests_green_at', 'reviewed_at']) delete p[k];
      }
      delete s.inbox;
    });
    expect(stageOf(m, 'pr:acme/shop:209')).toBe('done');
    expect(m.prs.find((p) => p.number === 213)?.times).toEqual({ opened: null, testsGreen: null, reviewed: null, merged: null });
  });

  it('knows where a pull request was in the past', () => {
    const at = (iso: string) => stageAt({ opened: '2026-10-24T08:00:00Z', testsGreen: '2026-10-24T08:20:00Z', reviewed: '2026-10-24T09:00:00Z', merged: '2026-10-24T09:30:00Z' }, Date.parse(iso));
    expect(['07:59', '08:00', '08:20', '09:00', '09:30'].map((t) => at(`2026-10-24T${t}:00Z`))).toEqual([null, 'tests', 'review', 'merge', 'done']);
    const unknown = { opened: '2026-10-24T08:00:00Z', testsGreen: null, reviewed: null, merged: null };
    expect(stageAt(unknown, Date.parse('2026-10-24T08:01:00Z'))).toBe('review');
    expect(STAGES).toHaveLength(7);
  });
});

describe('what a repo gives and the model must not misread', () => {
  it('shows a merged pull request once also with an older hub', () => {
    const m = model((s) => {
      delete s.repos[0].github.merged;
      s.repos[0].github.merges = [{ number: 213, title: 'search filters', merged_at: '2026-10-24T10:40:00Z' }];
    });
    expect(m.prs.filter((p) => p.id === 'pr:acme/shop:213').map((p) => p.stage)).toEqual(['done']);
  });

  it('does not count checks as green while one is red', () => {
    const m = model((s) => shopPr(s, 213).checks.push({ name: 'e2e', status: 'completed', conclusion: 'failure', required: true }));
    const facts = m.waiting.find((w) => w.id === 'pr:acme/shop:213')!.facts;
    expect(facts.find(([name]) => name === 'Checks')![1]).toBe('1 check red');
  });

  it('never gives a Copy button with no words', () => {
    const state = sampleState() as HubState;
    const items = deriveInbox(state, now).items.map((i) => ({ ...i, cmd: '' }));
    const labels = buildModel(state, items, now, {}).waiting.flatMap((w) => w.answers).filter((a) => a.kind === 'copy').map((a) => a.label);
    expect(labels.length).toBeGreaterThan(0);
    expect(labels.filter((l) => l.trim() === 'Copy')).toEqual([]);
  });

  it('reads "#4" after a plan name as a step, not as a pull request', () => {
    const m = model((s) => (s.repos[0].plans.plans[0].tracker[4].status = 'not started, after p-docs#212, fix-pr#212 and PR#214'));
    const step = m.plans.find((p) => p.id === 'acme/shop/p-shop')!.steps[4]!;
    expect(step.prs).toEqual([214]);
  });
});

describe('what waits for the owner', () => {
  it('lists the release first, then the groups in their order', () => {
    const kinds = model().waiting.map((w) => w.kind);
    const order = GROUPS.flatMap((g) => g.kinds);
    expect(kinds[0]).toBe('prod');
    expect(kinds).toEqual([...kinds].sort((a, b) => order.indexOf(a) - order.indexOf(b)));
  });

  it('offers the release only when the run is clean', () => {
    expect(model().waiting[0]?.answers.map((a) => a.kind)).toEqual(['prod', 'skip']);
    const dirty = model((s) => { s.inbox.items[0].answers = []; s.inbox.items[0].why = 'a job is red'; }).waiting[0]!;
    expect(dirty.answers.map((a) => a.kind)).toEqual(['open', 'skip']);
    expect(dirty.why).toBe('A job is red.');
  });

  it('takes an approved release out of the list and shows it as done', () => {
    const m = model(undefined, { [RELEASE]: { title: 'Search filters', repo: 'acme/shop', at: SAMPLE_NOW } });
    expect(m.waiting.some((w) => w.id === RELEASE)).toBe(false);
    expect(m.cards.filter((c) => c.id === RELEASE).map((c) => c.stage)).toEqual(['done']);
  });

  it('has one card for a release that is in the audit log and still waits', () => {
    const audit = (s: Json): void => { s.audit.push({ at: SAMPLE_NOW, request_id: null, repo: 'acme__shop', pr: null, action: 'approve_prod', what: 'run 501 at cccccccc', result: 'done', reason: null }); };
    expect(model(audit).cards.filter((c) => c.id === RELEASE).map((c) => c.stage)).toEqual(['prod']);
    const gone = model((s) => { audit(s); s.inbox.items = []; });
    expect(gone.cards.filter((c) => c.id === RELEASE).map((c) => c.stage)).toEqual(['done']);
  });

  it('lets an approved run wait again when it comes back, and forgets an approval of yesterday', () => {
    const approved = { title: 'Search filters', repo: 'acme/shop', at: SAMPLE_NOW, left: true };
    const again = model(undefined, { [RELEASE]: approved });
    expect(again.waiting[0]?.id).toBe(RELEASE);
    expect(again.cards.filter((c) => c.id === RELEASE).map((c) => c.stage)).toEqual(['prod']);
    const old = model((s) => { s.inbox.items = []; }, { [RELEASE]: { ...approved, at: '2026-10-23T09:00:00Z' } });
    expect(stageOf(old, RELEASE)).toBeUndefined();
  });

  it('says so when the source gives no reason', () => {
    expect(model((s) => { s.inbox.items[0].why = ''; }).waiting[0]?.why).toBe('The source gives no reason.');
  });

  it('gives no answer note before an answer', () => {
    const state = sampleState() as HubState;
    expect(answerNote(state, model().waiting[0]!, {})).toBeNull();
  });
});

describe('plans and gaps', () => {
  it('gives a blocked step its reason and a link', () => {
    const b = model().blocked.find((x) => x.id === 'acme/shop/p-side#a2' || x.id === 'acme/shop/p-side#A2')!;
    expect(b.why).toBe('ETL');
    expect(b.href).toContain('#/plan/');
  });

  it('says what it could not read', () => {
    expect(model().gaps).toEqual([]);
    const m = model((s) => {
      s.sources.github = { ok: false, last_ok_at: '2026-10-24T09:00:00Z', last_error: 'no network', stale: true };
      s.inbox.errors = [{ source: 'PRs', repo: 'acme/shop', message: 'rate limit' }];
    });
    expect(m.gaps).toEqual([
      { what: 'GitHub', why: 'no network', since: '2026-10-24T09:00:00Z' },
      { what: 'acme/shop', why: 'rate limit', since: null },
    ]);
  });

  it('does not count review-check and skipped checks', () => {
    const c = (name: string, conclusion: string | null) => ({ name, status: conclusion ? 'completed' : 'queued', conclusion });
    expect(countChecks([c('review-check', null), c('docs', 'skipped'), c('unit', 'success'), c('e2e', null)])).toEqual({ pass: 1, fail: 0, run: 1, failed: [] });
  });
});

describe('links and words', () => {
  it('keeps an id with slashes in a link', () => {
    expect(parseRoute(itemHref(RELEASE))).toEqual({ page: 'item', drawer: null, args: [RELEASE] });
    expect(parseRoute(planHref('acme/shop/p-shop', '4'))).toEqual({ page: 'plan', drawer: null, args: ['acme/shop/p-shop', '4'] });
    expect(parseRoute('#/stage/review')).toEqual({ page: 'today', drawer: 'stage', args: ['review'] });
    expect(parseRoute('#/nothing')).toEqual({ page: 'today', drawer: null, args: [] });
    expect(parseRoute('#/plan/%zz').page).toBe('today');
  });

  it('counts days by the calendar and is honest about a missing time', () => {
    expect(ageText('2026-10-23', now, true)).toBe('1 day ago');
    expect(ageText(null, now)).toBe('');
    expect(clockText(null)).toBe('not known');
    expect(plainTitle('feat(cart): save the `basket` (#214)')).toBe('Save the basket');
  });
});

describe('the title of a release', () => {
  it('has at most 80 characters in total', () => {
    const m = model((s) => { s.inbox.items[0].title = 'search '.repeat(30); });
    const title = m.waiting[0]!.title;
    expect(title.length).toBeLessThanOrEqual(80);
    expect(title).toMatch(/^Release “Search .*…” to PROD$/);
  });
});
