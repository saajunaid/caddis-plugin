// @vitest-environment jsdom
// "Notify me": one notice of the browser for what is new, also from a tab in the background.
import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { WaitItem } from '../../ui/src/next/model';
import { useNews, useNotices } from '../../ui/src/next/notices';
import { POLL_MS, useHubState } from '../../ui/src/useHubState';

const api = vi.hoisted(() => ({
  getState: vi.fn(() => Promise.resolve({})),
  postPrefs: vi.fn((_body: unknown) => Promise.resolve()),
}));
vi.mock('../../ui/src/api', async (load) => ({
  ...(await load<typeof import('../../ui/src/api')>()),
  getState: api.getState,
  postPrefs: api.postPrefs,
}));

type Shown = { title: string; body: string; tag: string; requireInteraction: boolean; onclick?: () => void; close: () => void };
let shown: Shown[];
let answer: NotificationPermission;
class FakeNotification {
  static permission: NotificationPermission = 'default';
  static requestPermission = vi.fn((): Promise<NotificationPermission> => Promise.resolve((FakeNotification.permission = answer)));
  close = vi.fn();
  constructor(title: string, options: Omit<Shown, 'title'>) {
    shown.push(Object.assign(this, options, { title }) as unknown as Shown);
  }
}
const item = (id: string, kind = 'pr'): WaitItem => ({ id, kind, label: kind === 'prod' ? 'PROD release' : 'Code to merge', repo: 'acme/shop', title: `Title ${id}` }) as WaitItem;

beforeEach(() => {
  shown = [];
  answer = 'granted';
  FakeNotification.permission = 'default';
  FakeNotification.requestPermission.mockClear();
  api.postPrefs.mockClear();
  window.localStorage.clear();
  window.focus = vi.fn();
  vi.stubGlobal('Notification', FakeNotification);
});
afterEach(() => {
  delete window.__CADDIS_APP__;
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

type Props = { waiting: WaitItem[]; error?: 'restarted' | 'network' | null };
const open = (waiting: WaitItem[]) => renderHook(({ waiting: w, error = null }: Props) => {
  const notices = useNotices();
  useNews(notices.on, w, error);
  return notices;
}, { initialProps: { waiting } as Props });
async function turnOn(waiting: WaitItem[]) {
  const page = open(waiting);
  let said = '';
  await act(async () => { said = await page.result.current.toggle(waiting); });
  return { page, said };
}

describe('Notify me', () => {
  it('is off at first, and then nothing is shown', () => {
    const page = open([]);
    page.rerender({ waiting: [item('a')] });
    expect(page.result.current).toMatchObject({ supported: true, on: false });
    expect(shown).toEqual([]);
  });

  it('shows a first notice as a proof, and nothing for what already waits', async () => {
    const { page, said } = await turnOn([item('a')]);
    expect(page.result.current.on).toBe(true);
    expect(said).toContain('Notices are on');
    expect(shown.map((n) => n.title)).toEqual(['caddis hub']);
  });

  it('tells a new item once; a PROD release stays on the screen; a click opens the item', async () => {
    const { page } = await turnOn([item('a')]);
    page.rerender({ waiting: [item('a'), item('p/1', 'prod')] });
    page.rerender({ waiting: [item('a'), item('p/1', 'prod')] });
    expect(shown).toHaveLength(2);
    expect(shown[1]).toMatchObject({ title: 'PROD release: shop', body: 'Title p/1', tag: 'p/1', requireInteraction: true });
    shown[1]!.onclick!();
    expect(window.location.hash).toBe('#/item/p%2F1');
    expect(shown[1]!.close).toHaveBeenCalled();
  });

  it('gives one notice for many new items, and tells an item again when it comes back', async () => {
    const { page } = await turnOn([]);
    page.rerender({ waiting: ['a', 'b', 'c', 'd', 'e'].map((id) => item(id)) });
    expect(shown[1]).toMatchObject({ title: '5 new things need you', body: 'Title a\nTitle b\nTitle c\nTitle d', requireInteraction: false });
    page.rerender({ waiting: [] });
    page.rerender({ waiting: [item('a')] });
    expect(shown[2]!.body).toBe('Title a');
  });

  it('stays on after a reload, and tells what came in between', async () => {
    const { page } = await turnOn([item('a')]);
    page.unmount();
    const again = open([item('a'), item('b')]);
    expect(again.result.current.on).toBe(true);
    expect(shown.map((n) => n.body).slice(1)).toEqual(['Title b']);
  });

  it('a second tab that has it off does not use up the news', async () => {
    const { page } = await turnOn([]);
    window.localStorage.setItem('caddis-next-notices', 'false');
    open([item('a')]);
    page.rerender({ waiting: [item('a')] });
    expect(shown.map((n) => n.body).slice(1)).toEqual(['Title a']);
  });

  it('says that the hub started again, one time', async () => {
    const { page } = await turnOn([]);
    page.rerender({ waiting: [], error: 'network' });
    page.rerender({ waiting: [], error: 'restarted' });
    page.rerender({ waiting: [], error: 'restarted' });
    expect(shown.map((n) => n.title).slice(1)).toEqual(['The hub started again']);
  });

  it('turns off', async () => {
    const { page } = await turnOn([]);
    await act(async () => { await page.result.current.toggle([]); });
    page.rerender({ waiting: [item('a')] });
    expect(page.result.current.on).toBe(false);
    expect(shown).toHaveLength(1);
  });

  it('says so when the browser does not allow it', async () => {
    answer = 'denied';
    const { page, said } = await turnOn([]);
    expect(said).toContain('does not allow');
    expect(page.result.current.on).toBe(false);
  });

  it('in the app: is on at first, saves notices, never uses Notification, and remembers false', async () => {
    window.__CADDIS_APP__ = true;
    const page = open([item('a')]);
    expect(page.result.current).toMatchObject({ supported: true, on: true });

    page.rerender({ waiting: [item('a'), item('b')] });
    page.rerender({ waiting: [item('a'), item('b')], error: 'restarted' });

    let offSaid = '';
    await act(async () => { offSaid = await page.result.current.toggle([item('a')]); });
    expect(page.result.current.on).toBe(false);
    expect(offSaid).toBe('Notices are off.');

    let onSaid = '';
    await act(async () => { onSaid = await page.result.current.toggle([item('a')]); });
    expect(page.result.current.on).toBe(true);
    expect(onSaid).toBe('Notices are on. Windows shows them, also when this window is closed.');

    expect(api.postPrefs.mock.calls.map((c) => c[0])).toEqual([{ notices: false }, { notices: true }]);
    expect(shown).toEqual([]);
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled();
    expect(window.localStorage.getItem('caddis-next-told')).toBeNull();

    await act(async () => { await page.result.current.toggle([]); });
    page.unmount();
    const again = open([]);
    expect(again.result.current).toMatchObject({ supported: true, on: false });
  });
});

it.each([[false, 1], [true, 3]])('a tab in the background reads the state only with notices on: %s', async (background, reads) => {
  vi.useFakeTimers();
  api.getState.mockClear();
  renderHook(() => useHubState(background));
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  document.dispatchEvent(new Event('visibilitychange'));
  await act(async () => { await vi.advanceTimersByTimeAsync(POLL_MS * 2 + 10); });
  expect(api.getState).toHaveBeenCalledTimes(reads);
  hidden.mockRestore();
});
