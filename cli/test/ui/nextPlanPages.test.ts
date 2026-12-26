// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createElement, type ComponentType } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, getPlanPhase, postAction } from '../../ui/src/api';
import { HubProvider, useHub } from '../../ui/src/next/hub';
import ItemPage from '../../ui/src/next/item/ItemPage';
import PlanPage from '../../ui/src/next/plans/PlanPage';
import PlansPage from '../../ui/src/next/plans/PlansPage';
import { itemHref, planHref } from '../../ui/src/next/route';
import { SEEN_KEY } from '../../ui/src/next/replay/seen';
import { Today } from '../../ui/src/next/today/Today';
import { stageUnder, type Layout } from '../../ui/src/next/today/place';
import { SAMPLE_NOW, SAMPLE_SHA, sampleState, type Json } from './nextSample';

const current = vi.hoisted(() => {
  // The effects ask the system about less motion when their module loads.
  window.matchMedia = ((query: string) => ({ matches: true, media: query, addEventListener: () => undefined, removeEventListener: () => undefined })) as never;
  return { state: null as unknown, hidden: [] as string[], run: async (_work: unknown): Promise<boolean> => true };
});
vi.mock('../../ui/src/useHubState', () => ({ useHubState: () => ({ state: current.state, error: null, loading: false, refresh: () => undefined }) }));
vi.mock('../../ui/src/api', async (load) => ({
  ...(await load<typeof import('../../ui/src/api')>()),
  getPlanPhase: vi.fn(),
  postAction: vi.fn(),
}));
vi.mock('../../ui/src/next/notes/api', async (load) => ({
  ...(await load<typeof import('../../ui/src/next/notes/api')>()),
  useNotes: () => ({ list: { notes: current.hidden.map((text) => ({ id: text, text })) }, error: null, reload: async () => undefined, run: (work: unknown) => current.run(work) }),
}));
const phase = vi.mocked(getPlanPhase);
const post = vi.mocked(postAction);

/** The step of the J and K keys, which the shell calls. */
const useNext = { step: (_by: 1 | -1): void => undefined };
const Probe = () => {
  useNext.step = useHub().step;
  return null;
};
function show(page: ComponentType, hash: string, change?: (s: Json) => void): void {
  current.state = sampleState(change);
  window.location.hash = hash;
  render(createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(page) }));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(SAMPLE_NOW));
  localStorage.clear();
  current.hidden = [];
  current.run = async () => true;
  post.mockReset();
  phase.mockReset();
  phase.mockResolvedValue({ schema: 1, title: 'Search filters', text: '**Model:** opus\n**Reverse:** revert the PR.\n- add the `filter` row' });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('the item page', () => {
  it('shows the list, the release, what the hub checked and what the button does', () => {
    show(ItemPage, itemHref('prod:acme/shop:501'));
    expect(screen.getAllByTestId('wait-item')).toHaveLength(7);
    const sheet = within(screen.getByTestId('sheet'));
    expect(sheet.getByRole('heading', { level: 1 }).textContent).toBe('Release “Search filters” to PROD');
    expect(sheet.getByText('What the hub checked')).toBeTruthy();
    expect(sheet.getByText(/Not read yet/)).toBeTruthy();
    expect(sheet.getByText('When you approve')).toBeTruthy();
    expect(sheet.getByTestId('answer-1').textContent).toContain('Approve release');
    expect(sheet.getByText('Open the run on GitHub').getAttribute('href')).toContain('/actions/runs/501');
  });

  it('the checked commits show under "What goes live", and the answers stay at the bottom', async () => {
    const release = { run_id: 501, head_sha: SAMPLE_SHA, facts: ['Title: Search filters', 'Database change: db/1.sql'], commits: ['abc1 search filters'] };
    post.mockResolvedValue({ ok: true, request: { id: 'prod-501', created_at: '', release } } as never);
    show(ItemPage, itemHref('prod:acme/shop:501'));
    fireEvent.click(screen.getByTestId('answer-1'));
    const box = await screen.findByTestId('prod-confirm');
    expect(box.textContent).toContain('abc1 search filters');
    expect(box.textContent).toContain('db/1.sql');
    expect(screen.getByTestId('prod-yes').closest('footer')!.className).toContain('cf');
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('a question shows its whole text and options, and the arrows move to the next item', async () => {
    show(ItemPage, itemHref('question:acme/shop:catalog-q1'));
    const sheet = within(screen.getByTestId('sheet'));
    expect(sheet.getByText('Which currency do we show first? The catalog has two prices for each product.')).toBeTruthy();
    expect(within(sheet.getByRole('list', { name: 'Your options' })).getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByTestId('sheet').querySelector('.pos')!.textContent).toBe('6 of 7');
    fireEvent.click(sheet.getByLabelText('Next item'));
    await waitFor(() => expect(window.location.hash).toBe(itemHref('pr:acme/shop:213')));
  });

  it('a pull request of a plan step shows its checks and the text of the step', async () => {
    show(ItemPage, itemHref('pr:acme/shop:213'));
    expect(screen.getByRole('list', { name: 'Checks' }).children.length).toBeGreaterThan(0);
    expect(screen.getByText('Phase 3: Search filters').getAttribute('href')).toBe(planHref('acme/shop/p-shop', '3'));
    expect(await screen.findByText('filter')).toBeTruthy();
    expect(phase).toHaveBeenCalledWith(expect.any(String), '.caddis/plans/p-shop.md', '3');
  });

  it('an item that is gone says so and gives the way on', () => {
    show(ItemPage, itemHref('question:acme/shop:old'));
    expect(screen.getByRole('heading', { level: 1 }).textContent).toContain('answered, or it is gone');
    expect(screen.getByText('Back to Today')).toBeTruthy();
  });
});

describe('the older items', () => {
  const OLD = '2026-09-01T09:00:00Z';
  const old = (s: Json): void => { s.inbox.items[1].since = OLD; };
  /** Only one old question is left, so nothing needs the owner now. */
  const onlyOld = (s: Json): void => {
    old(s);
    s.inbox.items = [s.inbox.items[1]];
    s.sessions = [];
    s.repos = [];
  };
  const fold = () => screen.getByRole('button', { name: /^Older, maybe finished/ });
  // The pipeline asks for its size, which this DOM does not have.
  beforeEach(() => vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} }));
  afterEach(() => vi.unstubAllGlobals());

  it('close again after one was chosen, also when nothing waits', () => {
    for (const change of [old, onlyOld]) {
      show(Today, '#/today', change);
      const panel = () => document.querySelector('.ask')!.textContent;
      const top = panel();
      fireEvent.click(fold());
      fireEvent.click(screen.getByTestId('older-item'));
      expect(panel()).toContain('Older, maybe finished');
      fireEvent.click(fold());
      expect(fold().getAttribute('aria-expanded')).toBe('false');
      expect(screen.queryByTestId('older-item')).toBeNull();
      expect(panel()).toBe(top);
      cleanup();
    }
  });

  it('close beside the item page, and the page keeps its item', () => {
    show(ItemPage, itemHref('question:acme/shop:catalog-q1'), old);
    expect(fold().getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(fold());
    expect(screen.queryByTestId('older-item')).toBeNull();
    expect(screen.getByTestId('sheet').querySelector('.pos')!.textContent).toBe('7 of 7');
  });

  it('a hidden item has no "Not now", and its keys do nothing when the list is empty', () => {
    current.hidden = [`question:acme/shop:catalog-q1\n${OLD}`];
    show(ItemPage, itemHref('question:acme/shop:catalog-q1'), onlyOld);
    expect(screen.getByTestId('sheet').querySelector('.pos')!.textContent).toBe('Hidden');
    expect(screen.queryByText('Not now')).toBeNull();
    expect(screen.getByRole('button', { name: /^Show again/ })).toBeTruthy();
    expect(screen.queryByTestId('answer-2')).toBeNull();
  });

  it('a hidden item has no next item, also when others wait', () => {
    current.hidden = [`question:acme/shop:catalog-q1\n${OLD}`];
    const hash = itemHref('question:acme/shop:catalog-q1');
    show(() => createElement('div', null, createElement(ItemPage), createElement('button', { onClick: () => useNext.step(1) }, 'step'), createElement(Probe)), hash, old);
    fireEvent.click(screen.getByText('step'));
    expect(window.location.hash).toBe(hash);
  });
});

describe('the plans pages', () => {
  it('lists the open plans with their bars, and folds the finished ones', () => {
    show(PlansPage, '#/plans', (s) => (s.repos[0].plans.done = { plans: [{ path: '.caddis/plans/done/p-old.md', title: 'Old basket', closed_at: 1760000000, phases: 3, pr: null }] }));
    const rows = screen.getAllByTestId('plan-row');
    const shop = rows.find((r) => r.textContent!.includes('p-shop'))!;
    expect(shop.getAttribute('href')).toBe(planHref('acme/shop/p-shop'));
    expect(within(shop).getByRole('img').getAttribute('aria-label')).toBe('2 done, 1 running, 1 waits for you, 1 not started');
    expect(shop.textContent).toContain('Waits for you: phase 3');
    const finished = screen.getByText('Finished (1)').closest('details')!;
    expect(finished.open).toBe(false);
    expect(finished.textContent).toContain('Old basket');
  });

  it('says that no plan is open', () => {
    show(PlansPage, '#/plans', (s) => s.repos.forEach((r: Json) => { r.plans = null; r.roadmaps = null; }));
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('0 open plans');
    expect(screen.queryAllByTestId('plan-row')).toHaveLength(0);
  });

  it('opens the step that waits, with its text, pull request and facts', async () => {
    show(PlanPage, planHref('acme/shop/p-shop'));
    const open = screen.getAllByTestId('step').find((b) => b.getAttribute('aria-expanded') === 'true')!;
    expect(open.textContent).toContain('Search filters');
    expect(screen.getByRole('status').textContent).toBe('Reading the plan…');
    expect(await screen.findByText('filter')).toBeTruthy();
    const body = within(open.closest('section')!);
    expect(body.getByText('revert the PR')).toBeTruthy();
    expect(body.getByText('This phase waits for you: Merge #213: Search filters')).toBeTruthy();
    expect(body.getByText('not known')).toBeTruthy();
    expect(screen.getByText('What you decided')).toBeTruthy();
  });

  it('shows the goal and the decisions of the plan file, the earlier ones folded', () => {
    show(PlanPage, planHref('acme/shop/p-shop'), (s) => {
      const plan = s.repos[0].plans.plans[0];
      plan.goal = 'Shoppers pay in one step.';
      plan.decisions = Array.from({ length: 8 }, (_, i) => ({ text: `Choice ${i + 1}`, date: i ? null : '24 Dec' }));
    });
    expect(screen.getByText('Shoppers pay in one step.')).toBeTruthy();
    const earlier = screen.getByText('2 earlier').closest('details')!;
    expect(earlier.open).toBe(false);
    expect(earlier.textContent).toContain('Choice 1');
    expect(earlier.textContent).toContain('24 Dec');
    expect(screen.getByText('Choice 8')).toBeTruthy();
    expect(screen.queryByText(/not known\./)).toBeNull();
  });

  it('says that the goal and the decisions are not known with an older collector', () => {
    show(PlanPage, planHref('acme/shop/p-shop'));
    expect(screen.getByText('Goal: not known.')).toBeTruthy();
    expect(screen.getByText('Decisions in the plan file: not known.')).toBeTruthy();
  });

  it('marks the steps that changed since the last visit, with the old state struck out', () => {
    localStorage.setItem(SEEN_KEY, JSON.stringify({
      front: Date.parse(SAMPLE_NOW), seen: Date.parse('2026-10-24T09:00:00Z'), base: { 'step:acme/shop/p-shop#2': 'run' }, last: {},
    }));
    show(PlanPage, planHref('acme/shop/p-shop'));
    const step = screen.getAllByTestId('step')[1]!;
    expect(step.closest('section')!.classList.contains('chg')).toBe(true);
    expect(step.querySelector('s')!.textContent).toBe('Running');
    expect(step.textContent).toContain('Changed since ');
    fireEvent.click(screen.getByRole('button', { name: /^Changed since/ }));
    expect(screen.getAllByTestId('step')).toHaveLength(1);
  });

  it('marks the changed steps at once also in a tab that opens in the background', () => {
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    const front = Date.parse(SAMPLE_NOW) - 2 * 3_600_000;
    localStorage.setItem(SEEN_KEY, JSON.stringify({ front, seen: front - 3 * 3_600_000, base: {}, last: { 'step:acme/shop/p-shop#2': 'run' } }));
    show(PlanPage, planHref('acme/shop/p-shop'));
    expect(screen.getAllByTestId('step')[1]!.closest('section')!.classList.contains('chg')).toBe(true);
    hidden.mockRestore();
  });

  it('the board of a plan gives no link to the lists of Today', () => {
    localStorage.setItem('caddis-next-prefs', JSON.stringify({ board: true }));
    show(PlanPage, planHref('acme/shop/p-shop'), (s) => {
      const plan = s.repos[0].plans.plans[0];
      plan.tracker.push(...[6, 7, 8, 9, 10, 11].map((n) => ({ phase: String(n), status: 'not started', state: 'todo' })));
    });
    const board = within(screen.getByTestId('board'));
    expect(board.queryByRole('link', { name: /^All / })).toBeNull();
    expect(board.getByText('2 more, in the plan below')).toBeTruthy();
  });

  it('J opens the next step, and "Open only" hides the finished ones', async () => {
    show(PlanPage, planHref('acme/shop/p-shop', '3'));
    fireEvent.keyDown(document, { key: 'j' });
    await waitFor(() => expect(window.location.hash).toBe(planHref('acme/shop/p-shop', '4')));
    expect(screen.getAllByTestId('step')).toHaveLength(5);
    fireEvent.click(screen.getByText('Open only'));
    expect(screen.getAllByTestId('step')).toHaveLength(3);
  });

  it('says when the text cannot be read, and reads it again', async () => {
    phase.mockReset();
    phase.mockRejectedValueOnce(new ApiError(500, 'no')).mockRejectedValueOnce(new ApiError(404, 'none'));
    show(PlanPage, planHref('acme/shop/p-shop', '4'));
    fireEvent.click(await screen.findByText('Try again'));
    expect(await screen.findByText('The plan has no text for this step.')).toBeTruthy();
  });

  it('says when a plan is not open', () => {
    show(PlanPage, planHref('acme/shop/nothing'));
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('This plan is not open.');
  });
});

describe('the open fan of a stack', () => {
  it('stays with the pipeline when the page scrolls', () => {
    let top = 500;
    const pipe = { getBoundingClientRect: () => ({ top, bottom: top + 300, left: 0, right: 1000 }) } as unknown as HTMLElement;
    const layout = { fan: { left: 10, right: 200, top: -250, bottom: 300 } } as unknown as Layout;
    const under = (y: number) => stageUnder(pipe, [], new Map(), layout, 'review', 50, y);
    expect(under(300)).toBe('review');
    top = 100;
    expect(under(300)).toBe('review');
    expect(under(600)).toBeNull();
  });
});

describe('small fixes of Today', () => {
  it('takes a second click on "Not needed any more" only when the first has ended', async () => {
    let end = (_ok: boolean): void => undefined;
    const run = vi.fn(() => new Promise<boolean>((r) => (end = r)));
    current.run = run;
    show(Today, '#/today', (s) => { s.inbox.items[1].since = '2026-09-01T09:00:00Z'; });
    fireEvent.click(screen.getByRole('button', { name: /^Older/ }));
    const put = screen.getAllByRole('button', { name: /^Not needed any more/ })[0]!;
    fireEvent.click(put);
    fireEvent.click(put);
    expect(run).toHaveBeenCalledTimes(1);
    await act(async () => end(true));
    fireEvent.click(put);
    expect(run).toHaveBeenCalledTimes(2);
  });

  it('has no empty list of chats', () => {
    show(Today, '#/today', (s) => { s.sessions = []; });
    expect(screen.getByTestId('working').querySelector('ul')).toBeNull();
  });

  it('shows the whole question under a title that is cut', () => {
    const long = 'Which currency do we show first when a product has two prices and the shopper has not chosen a country yet in the shop?';
    show(Today, '#/today', (s) => { s.inbox.items[1].title = long; s.inbox.items[1].since = SAMPLE_NOW; });
    const row = screen.getAllByTestId('wait-item').find((r) => r.querySelector('b')!.textContent!.endsWith('…'))!;
    expect(row.querySelector('.full')!.textContent).toBe(long);
  });
});
