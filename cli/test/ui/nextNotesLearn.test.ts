// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Note } from '../../src/hub/notes';
import { deriveInbox } from '../../ui/src/inbox/derive';
import type { Hub } from '../../ui/src/next/hub';
import { guideDocs, guideRefs } from '../../ui/src/next/learn/guides';
import LearnPage from '../../ui/src/next/learn/LearnPage';
import { buildModel, type HubModel } from '../../ui/src/next/model';
import NotesPage from '../../ui/src/next/notes/NotesPage';
import { PlanNotes } from '../../ui/src/next/notes/PlanNotes';
import { changesSince, snapshotOf, summary } from '../../ui/src/next/replay/changes';
import { Changes, marksToday, replaySteps, SinceLine, TimeLine } from '../../ui/src/next/replay/Replay';
import { nextVisit, readVisit, SEEN_KEY, useSeenAt, VISIT_GAP_MS } from '../../ui/src/next/replay/seen';
import { parseRoute } from '../../ui/src/next/route';
import { buildHits, findHits, MAX_HITS } from '../../ui/src/next/search/items';
import Search from '../../ui/src/next/search/Search';
import type { HubState } from '../../ui/src/types';
import { SAMPLE_NOW, sampleState, type Json } from './nextSample';

// jsdom has no matchMedia, and the effects ask for it when they load.
vi.hoisted(() => {
  window.matchMedia ??= (query: string) => ({ matches: false, media: query, addEventListener: () => undefined }) as unknown as MediaQueryList;
});

let hub: Hub;
vi.mock('../../ui/src/next/hub', () => ({ useHub: () => hub }));

const now = Date.parse(SAMPLE_NOW);
const guide = (
  JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../fixtures/hub-state/guide.json'), 'utf8')) as Json
).guide;

function modelOf(change?: (s: Json) => void): HubModel {
  const state = sampleState(change) as unknown as HubState;
  return buildModel(state, deriveInbox(state, now).items, now);
}

function setHub(more: Partial<Hub> = {}, hash = ''): void {
  hub = {
    model: modelOf(), state: { guide } as unknown as HubState, now, at: null, setAt: vi.fn(), seenAt: null, seenBase: {}, route: parseRoute(hash),
    prefs: { effects: 'full', robot: true, board: false }, setPrefs: vi.fn(), ...more,
  } as unknown as Hub;
}

// ---- a notes server in memory ----

let stored: Note[];
let calls: string[];
const note = (id: string, text: string, more: Partial<Note> = {}): Note => ({
  id, text, created: '2026-10-23T09:00:00.000Z', changed: '2026-10-23T09:00:00.000Z', done: false, repo: null, plan: null, ...more,
});

function serve(): void {
  const gone = new Map<string, Note>();
  stored = [];
  calls = [];
  const reply = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal('fetch', (url: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET';
    if (url === '/api/session') return reply({ schema: 1, csrf_token: 'csrf', versions: {} });
    calls.push(`${method} ${url}`);
    const [, , , id, action] = url.split('/');
    const input = init.body ? (JSON.parse(String(init.body)) as Partial<Note>) : {};
    if (method === 'POST' && !id) stored.unshift(note(`new-${stored.length}`, input.text!, input));
    if (method === 'PUT') stored = stored.map((n) => (n.id === id ? { ...n, ...input } : n));
    if (method === 'DELETE') {
      gone.set(id!, stored.find((n) => n.id === id)!);
      stored = stored.filter((n) => n.id !== id);
    }
    if (action === 'restore') stored.push(gone.get(id!)!);
    return reply(method === 'GET' ? { schema: 1, notes: stored, unread: 0, more: 0 } : { schema: 1 });
  });
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('caddis-hub-tab', 'tab');
  serve();
  setHub();
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  window.location.hash = '';
});

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('the notes page', () => {
  it('saves a note, shows its text as text, deletes it and brings it back', async () => {
    render(createElement(NotesPage));
    await screen.findByText('No note yet. Write the first one.');
    type('New note', '<img src=x onerror=alert(1)>\nsecond <b>line</b>');
    click('Save note');
    const row = await screen.findByTestId('note');
    expect(row.querySelector('header b')!.textContent).toBe('<img src=x onerror=alert(1)>');
    expect(row.querySelector('img')).toBeNull();
    expect(row.textContent).toContain('second <b>line</b>');
    expect((screen.getByLabelText('New note') as HTMLTextAreaElement).value).toBe('');
    click('Delete');
    await screen.findByText('The note is deleted.');
    expect(screen.queryByTestId('note')).toBeNull();
    click('Undo');
    await screen.findByTestId('note');
    expect(calls).toContain('POST /api/notes/new-0/restore');
  });

  it('ticks off, edits and links a note to a plan', async () => {
    stored = [note('a', 'Count the stock')];
    render(createElement(NotesPage));
    await screen.findByTestId('note');
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('1 note');
    click('Edit');
    const plan = hub.model.plans[0]!;
    type('Change the note', 'Count the stock again');
    fireEvent.change(screen.getAllByLabelText('Link to')[0]!, { target: { value: JSON.stringify([plan.repo, plan.id]) } });
    click('Save changes');
    await screen.findByText('Count the stock again');
    expect(stored[0]).toMatchObject({ plan: plan.id, repo: plan.repo });
    click('Mark as done');
    await screen.findByRole('button', { name: 'Show 1 done note' });
    expect(screen.queryByTestId('note')).toBeNull();
    click('Show 1 done note');
    expect(screen.getByTestId('note').textContent).toContain('Done');
  });

  it('keeps the text and says why when the hub refuses', async () => {
    render(createElement(NotesPage));
    await screen.findByText('No note yet. Write the first one.');
    // The session answers: the test does not need a token that an earlier test left.
    vi.stubGlobal('fetch', (url: string) =>
      Promise.resolve(url === '/api/session' ? new Response('{"csrf_token":"csrf"}') : new Response('{"error":"note_too_large"}', { status: 413 })));
    type('New note', 'a');
    click('Save note');
    expect((await screen.findByRole('alert')).textContent).toContain('larger than 20 KB');
    expect((screen.getByLabelText('New note') as HTMLTextAreaElement).value).toBe('a');
    type('New note', 'a'.repeat(20 * 1024 + 1));
    expect((screen.getByRole('button', { name: 'Save note' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('says signed out when the session ends while a note is saved', async () => {
    render(createElement(NotesPage));
    await screen.findByText('No note yet. Write the first one.');
    vi.stubGlobal('fetch', (url: string) => Promise.resolve(new Response('{}', { status: url === '/api/session' ? 401 : 403 })));
    type('New note', 'a');
    click('Save note');
    expect((await screen.findByRole('alert')).textContent).toContain('Signed out');
  });

  it('opens a done note from its address and scrolls to it', async () => {
    const scrolled: string[] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    stored = [note('a', 'open one'), note('b', 'old one', { done: true })];
    setHub({}, '#/notes/b');
    render(createElement(NotesPage));
    await screen.findByText('old one');
    await waitFor(() => expect(scrolled).toContain('n-b'));
    delete (Element.prototype as Partial<Element>).scrollIntoView;
  });

  it('shows the notes of one plan and adds one', async () => {
    stored = [note('a', 'of this plan', { plan: 'acme/shop/search' }), note('b', 'of no plan')];
    render(createElement(PlanNotes, { repo: 'acme/shop', planId: 'acme/shop/search' }));
    await screen.findByTestId('plan-note');
    expect(screen.getAllByTestId('plan-note')).toHaveLength(1);
    type('New note on this plan', 'another');
    fireEvent.keyDown(screen.getByLabelText('New note on this plan'), { key: 'Enter', ctrlKey: true });
    await waitFor(() => expect(screen.getAllByTestId('plan-note')).toHaveLength(2));
    expect(stored[0]).toMatchObject({ repo: 'acme/shop', plan: 'acme/shop/search' });
  });
});

describe('since you last looked', () => {
  const MINUTE = 60_000;

  it('keeps one visit until the page was away for 30 minutes', () => {
    const first = nextVisit(null, now);
    expect(first.seen).toBeNull();
    const same = nextVisit({ ...first, last: { a: 'run' } }, now + VISIT_GAP_MS);
    expect(same.seen).toBeNull();
    const later = nextVisit(same, same.front + VISIT_GAP_MS + MINUTE);
    expect(later).toMatchObject({ seen: same.front, base: { a: 'run' } });
  });

  it('says nothing on the first visit, and records what the page shows', () => {
    let seen: string | null = 'unset';
    const Probe = (): null => {
      seen = useSeenAt(hub.model).seenAt;
      return null;
    };
    render(createElement(Probe));
    expect(seen).toBeNull();
    expect(readVisit()!.last).toEqual(snapshotOf(hub.model));
    render(createElement(SinceLine));
    expect(screen.queryByRole('link')).toBeNull();
    render(createElement(Changes));
    expect(screen.getByText(/first visit/)).toBeTruthy();
  });

  it('finds the changed steps and pull requests', () => {
    const model = hub.model;
    const plan = model.plans[0]!;
    const step = plan.steps.find((s) => s.status === 'run')!;
    const base = snapshotOf(model);
    const since = new Date(now - MINUTE).toISOString();
    expect(changesSince(base, model, since)).toEqual([]);
    base[`step:${plan.id}#${step.key}`] = 'todo';
    base['pr:acme/shop:209'] = 'review';
    delete base['pr:acme/shop:214'];
    delete base['wait:question:acme/shop:catalog-q1'];
    const all = changesSince(base, model, '2026-10-24T09:00:00Z');
    expect(all.find((c) => c.step)).toMatchObject({ from: 'Not started', to: 'Running', step: { key: step.key } });
    expect(all.find((c) => c.id === 'pr:acme/shop:209')).toMatchObject({ from: 'In review', to: 'Merged', kind: 'merged' });
    expect(all.find((c) => c.id === 'pr:acme/shop:214')).toMatchObject({ from: null, kind: 'opened' });
    expect(all.find((c) => c.kind === 'waiting')).toBeTruthy();
    expect(summary(all)).toBe('1 pull request opened, 1 pull request merged, 2 more');
  });

  it('compares times as times, also with and without milliseconds', () => {
    const base = snapshotOf(hub.model);
    delete base['wait:question:acme/shop:catalog-q1'];
    // The question is from 09:50:00, written with no milliseconds. The visit ended half a second later.
    expect(changesSince(base, hub.model, '2026-10-24T09:50:00.500Z')).toEqual([]);
  });

  it('marks nothing as new that this device cannot date', () => {
    expect(changesSince({}, hub.model, SAMPLE_NOW)).toEqual([]);
  });

  it('shows the headline line and the list', () => {
    const base = { ...snapshotOf(hub.model), 'pr:acme/shop:209': 'merge' };
    localStorage.setItem(SEEN_KEY, JSON.stringify({ front: now, seen: now - 60 * MINUTE, base, last: base }));
    setHub({ seenAt: new Date(now - 60 * MINUTE).toISOString(), seenBase: base });
    render(createElement(SinceLine));
    expect(screen.getByRole('link').getAttribute('href')).toBe('#/changes');
    expect(screen.getByRole('link').textContent).toContain('1 pull request merged');
    render(createElement(Changes));
    expect(screen.getByText('Ready to merge').tagName).toBe('S');
  });
});

describe('replay', () => {
  it('has a mark for each real time of today, and none for a time it does not know', () => {
    const marks = marksToday(hub.model, now);
    const of = (n: number) => marks.filter((m) => m.pr.number === n).map((m) => m.kind);
    expect(of(209)).toEqual(['opened', 'testsGreen', 'reviewed', 'merged']);
    // Opened the day before, no test time and no review time: the merge only.
    expect(of(75)).toEqual(['merged']);
    expect(of(214)).toEqual(['opened']);
    const steps = replaySteps(marks, now);
    expect(steps.at(-1)).toBe(now);
    expect(new Set(steps).size).toBe(steps.length);
    expect(replaySteps([], now)).toEqual([]);
  });

  it('plays the day, and a key or a click ends it', () => {
    vi.useFakeTimers();
    const setAt = vi.fn();
    setHub({ setAt });
    render(createElement(TimeLine));
    for (const end of [() => fireEvent.keyDown(document.body, { key: 'j' }), () => fireEvent.click(document.body)]) {
      click('Replay today');
      act(() => void vi.advanceTimersByTime(1));
      expect(setAt).toHaveBeenLastCalledWith(replaySteps(marksToday(hub.model, now), now)[0]);
      end();
      expect(setAt).toHaveBeenLastCalledWith(null);
      expect(screen.getByRole('button', { name: 'Replay today' })).toBeTruthy();
    }
    click('Replay today');
    act(() => void vi.advanceTimersByTime(60_000));
    expect(setAt).toHaveBeenLastCalledWith(null);
    expect(screen.getByRole('button', { name: 'Replay today' })).toBeTruthy();
  });

  it('pauses at the moment that is shown, and goes on from there', () => {
    vi.useFakeTimers();
    const steps = replaySteps(marksToday(hub.model, now), now);
    // The stub keeps the same function, as the real hub does.
    const setAt: ReturnType<typeof vi.fn> = vi.fn((at: number | null) => setHub({ at, setAt }));
    setHub({ setAt });
    const { rerender } = render(createElement(TimeLine));
    click('Replay today');
    act(() => void vi.advanceTimersByTime(500));
    click('Pause');
    expect(setAt).toHaveBeenLastCalledWith(steps[1]);
    act(() => void vi.advanceTimersByTime(5000));
    expect(setAt).toHaveBeenLastCalledWith(steps[1]);
    rerender(createElement(TimeLine));
    setAt.mockClear();
    click('Replay today');
    expect(setAt).toHaveBeenLastCalledWith(steps[1]);
  });

  it('goes to a past time by dragging, and says that it is not now', () => {
    const setAt = vi.fn();
    const past = now - 45 * 60_000;
    setHub({ setAt, at: past });
    render(createElement(TimeLine));
    fireEvent.change(screen.getByLabelText('Time of day'), { target: { value: String(past - 60_000) } });
    expect(setAt).toHaveBeenLastCalledWith(past - 60_000);
    fireEvent.change(screen.getByLabelText('Time of day'), { target: { value: String(now) } });
    expect(setAt).toHaveBeenLastCalledWith(null);
    expect(screen.getByText(/not now/)).toBeTruthy();
    click('Back to now');
  });

  it('can be dragged also when the day is less than a minute old', () => {
    const early = Date.parse('2026-10-24T10:00:40Z');
    const pr = { ...hub.model.prs[0]!, times: { opened: '2026-10-24T10:00:10Z', testsGreen: null, reviewed: null, merged: null } };
    const setAt = vi.fn();
    setHub({ setAt, now: early, model: { ...hub.model, prs: [pr] } });
    render(createElement(TimeLine));
    fireEvent.change(screen.getByLabelText('Time of day'), { target: { value: String(early - 20_000) } });
    expect(setAt).toHaveBeenLastCalledWith(early - 20_000);
  });

  it('says so when no pull request has a time from today', () => {
    setHub({ model: { ...hub.model, prs: [] } });
    render(createElement(TimeLine));
    expect(screen.getByText('No pull request has a time from today yet.')).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Replay today' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('search', () => {
  const hits = () => buildHits(hub.model, [note('n1', 'Count the stock')], guideRefs(guideDocs(guide)), [{ label: 'Replay today', icon: 'play', run: () => undefined }]);

  it('finds items, plans, steps, pull requests, notes, guides and commands', () => {
    const find = (q: string) => findHits(hits(), q).map((h) => h.id.split(':')[0]);
    expect(findHits(hits(), 'currency')[0]!.id).toContain('item:question');
    expect(findHits(hits(), '#214')[0]!.id).toBe('pr:pr:acme/shop:214');
    expect(findHits(hits(), 'count stock')[0]!.id).toBe('note:n1');
    expect(find('feature-plan')).toContain('guide');
    expect(find('replay')).toContain('command');
    expect(find(hub.model.plans[0]!.name)).toContain('plan');
    expect(findHits(hits(), '')).toHaveLength(6);
    expect(findHits(hits(), 'a').length).toBeLessThanOrEqual(MAX_HITS);
    expect(findHits(hits(), 'zzzzqqq')).toEqual([]);
  });

  it('closes without an error when scrollIntoView returns a promise, as in a new Chrome', () => {
    Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void;
    try {
      const { unmount } = render(createElement(Search, { onClose: vi.fn(), onTheme: vi.fn() }));
      expect(() => unmount()).not.toThrow();
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it('works with the keyboard', async () => {
    const onClose = vi.fn();
    const onTheme = vi.fn();
    render(createElement(Search, { onClose, onTheme }));
    const field = screen.getByRole('combobox');
    expect(document.activeElement).toBe(field);
    const on = () => within(screen.getByRole('listbox')).getAllByRole('option').findIndex((o) => o.getAttribute('aria-selected') === 'true');
    fireEvent.keyDown(field, { key: 'ArrowDown' });
    expect(on()).toBe(1);
    fireEvent.keyDown(field, { key: 'ArrowUp' });
    fireEvent.keyDown(field, { key: 'ArrowUp' });
    expect(on()).toBeGreaterThan(1);
    fireEvent.change(field, { target: { value: 'light and dark' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(onTheme).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledOnce();
    fireEvent.change(field, { target: { value: 'currency' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(window.location.hash).toContain('#/item/question');
  });
});

describe('learn', () => {
  it('lists the guides made from the guide data', () => {
    const docs = guideDocs(guide);
    expect(docs.map((d) => d.title)).toEqual(['caddis at a glance', 'Commands', 'Agents', 'Skills', 'Hooks', 'Runtimes', 'Wall poster', 'Map']);
    expect(docs.find((d) => d.id === 'wall-poster')!.parts.every((p) => p.entries.length === 0)).toBe(true);
    expect(guideDocs(null)).toEqual([]);
    expect(guideDocs({ error: 'no pool' })).toEqual([]);
  });

  it('shows one guide beside the list, and J opens the next', () => {
    render(createElement(LearnPage));
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('caddis at a glance');
    fireEvent.keyDown(document.body, { key: 'j' });
    expect(window.location.hash).toBe('#/learn/commands');
    cleanup();
    setHub({}, '#/learn/commands');
    render(createElement(LearnPage));
    expect(screen.getAllByText('/caddis:feature-plan').length).toBeGreaterThan(0);
    cleanup();
    setHub({}, '#/learn/map');
    render(createElement(LearnPage));
    expect(screen.getByTestId('guide-map-sheet')).toBeTruthy();
    cleanup();
    setHub({}, '#/learn/wall-poster');
    render(createElement(LearnPage));
    expect(screen.getByTestId('guide-wall-sheet')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Print' })).toBeTruthy();
  });

  it('keeps the list and says so for a guide that is not there', () => {
    setHub({}, '#/learn/no-such-guide');
    const { container } = render(createElement(LearnPage));
    expect(screen.getByText('There is no guide with that name.')).toBeTruthy();
    expect(container.querySelector('.read')!.classList.contains('has')).toBe(false);
  });

  it('says why there is no guide', () => {
    setHub({ state: { guide: null } as unknown as HubState });
    render(createElement(LearnPage));
    expect(screen.getByRole('status').textContent).toContain('No guide yet.');
  });
});
