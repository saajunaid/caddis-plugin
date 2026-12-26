import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

// Not `new URL(..., import.meta.url)`: for a DOM test Vite turns that form into a web address.
const FIXTURE = join(dirname(fileURLToPath(import.meta.url)), '../fixtures/hub-state/full.json');

/** The clock of the sample. */
export const SAMPLE_NOW = '2026-10-24T10:50:30Z';
/** The commit of the release that waits, 40 characters. */
export const SAMPLE_SHA = 'c'.repeat(40);

// Plain JSON, as the server sends it. A test changes it in place.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Json = Record<string, any>;

const check = (name: string, conclusion: string | null, ended = '2026-10-24T10:05:00Z') => ({
  name, status: conclusion ? 'completed' : 'in_progress', conclusion, required: true, ...(conclusion ? { completed_at: ended } : {}),
});
const url = (repo: string, n: number): string => `https://github.com/acme/${repo}/pull/${n}`;
const feed = (kind: string, id: string, title: string, more: Json): Json => ({
  id, kind, repo: 'acme/shop', title, why: null, recommendation: null, answers: [], url: null, since: null, run_id: null, ...more,
});

/**
 * A full day in the new hub, on top of the fixture `full`: a release, a question and a session wait, pull requests are
 * in tests, review and merge, steps run, one step is blocked, and two pull requests merged today.
 */
export function sampleState(change?: (s: Json) => void): Json {
  const s = JSON.parse(readFileSync(FIXTURE, 'utf8')) as Json;
  const [shop, billing] = s.repos as [Json, Json];
  const pr = (n: number): Json => shop.github.prs.find((p: Json) => p.number === n);

  // 213: green and reviewed. 214: tests run. 212: one red check. 217 and later: a stack in review.
  Object.assign(pr(213), { url: url('shop', 213), created_at: '2026-10-24T08:10:00Z', tests_green_at: '2026-10-24T09:20:00Z', reviewed_at: '2026-10-24T10:00:00Z' });
  Object.assign(pr(214), { url: url('shop', 214), created_at: '2026-10-24T10:30:00Z', checks: [check('unit', 'success'), check('lint', 'success'), check('browser', null)] });
  Object.assign(pr(212), { url: url('shop', 212), created_at: '2026-10-23T16:00:00Z' });
  shop.coordinator.queue = shop.coordinator.queue.filter((q: Json) => q.pr === 212 || q.pr === 215);
  const stack = ['Gift cards at checkout', 'Cache the product list', 'Fix the tax label', 'Show stock by store', 'Faster image load', 'Address book', 'Clean up the cart API'];
  stack.forEach((title, i) => shop.github.prs.push({
    number: 217 + i, title, head_sha: String(i).repeat(40), author: 'demo-author', draft: false, url: url('shop', 217 + i),
    updated_at: `2026-10-24T0${2 + i}:10:00Z`, created_at: `2026-10-24T0${1 + i}:00:00Z`, tests_green_at: `2026-10-24T0${1 + i}:40:00Z`, reviewed_at: null,
    checks: [check('unit', 'success'), check('lint', 'success')], required_state: 'pass',
  }));
  shop.github.merged = [
    { number: 209, title: 'checkout copy', url: url('shop', 209), created_at: '2026-10-24T07:00:00Z', merged_at: '2026-10-24T10:32:00Z', tests_green_at: '2026-10-24T08:00:00Z', reviewed_at: '2026-10-24T09:40:00Z' },
  ];
  billing.github.merged = [
    { number: 75, title: 'tax rounding', url: url('billing', 75), created_at: '2026-10-23T15:00:00Z', merged_at: '2026-10-24T07:50:00Z', tests_green_at: null, reviewed_at: null },
  ];
  // Phase 4 runs with no pull request yet.
  shop.roadmaps.roadmaps[0].milestones[1].phases[1] = { ...shop.roadmaps.roadmaps[0].milestones[1].phases[1], tile: 'in-progress', tracker: 'in progress' };
  shop.plans.plans[0].tracker[3] = { phase: '4', status: 'in progress', state: 'in-progress' };

  // One chat works on it.
  shop.plans.plans[0].changed_at = Date.parse('2026-10-24T09:00:00Z') / 1000;
  s.sessions.find((x: Json) => x.session_id === 'demo-session-web').live = {
    work: 'p-shop', phase: '4', goal: 'Save the basket on the server', branch: 'feat/basket', updated_at: '2026-10-24T10:48:00Z',
  };

  s.inbox = {
    items: [
      feed('prod', 'prod:acme/shop:501', 'Search filters', {
        why: 'Every earlier job is green.', answers: ['Approve'], url: 'https://github.com/acme/shop/actions/runs/501',
        since: '2026-10-24T10:40:00Z', run_id: 501, head_sha: SAMPLE_SHA, uat: 'passed',
      }),
      feed('question', 'question:acme/shop:catalog-q1', 'Which currency do we show first? The catalog has two prices for each product.', {
        why: 'Phase 5 needs the answer.', answers: ['Euro', 'The currency of the visitor'], recommendation: 'The currency of the visitor', since: '2026-10-24T09:50:00Z',
      }),
      feed('pr', 'pr:acme/shop:213', '#213 search filters', { url: url('shop', 213), since: '2026-10-24T10:00:00Z' }),
    ],
    errors: [],
  };
  change?.(s);
  return s;
}
