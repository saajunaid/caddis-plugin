// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { createElement, StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TAB_KEY } from '../../ui/src/api';
import { HubProvider } from '../../ui/src/next/hub';
import { usePrefs } from '../../ui/src/next/prefs';
import { NOTICES_KEY, savePrefs, seedPrefs } from '../../ui/src/next/savedPrefs';
import { Shell } from '../../ui/src/next/Shell';
import { THEME_KEY } from '../../ui/src/shell/theme';
import { sampleState } from './nextSample';

const PREFS_KEY = 'caddis-next-prefs';

const current = vi.hoisted(() => {
  window.matchMedia = ((query: string) => ({
    matches: query.includes('reduce'),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  })) as never;
  window.ResizeObserver = class {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  };
  window.scrollTo = () => undefined;
  return { state: null as unknown };
});

vi.mock('../../ui/src/useHubState', () => ({
  useHubState: () => ({ state: current.state, error: null, loading: false, refresh: () => undefined }),
}));
vi.mock('../../ui/src/next/robot/pet.js', () => ({
  PET: {
    update: vi.fn(),
    show: vi.fn(),
    place: vi.fn(),
    theme: vi.fn(),
    calm: vi.fn(),
    happy: vi.fn(),
    fly: vi.fn(),
    arm: vi.fn(),
    disarm: vi.fn(),
  },
}));

const jsonReply = (status: number, body: unknown = {}): Response =>
  ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }) as unknown as Response;

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem(TAB_KEY, 'tab-test');
  current.state = sampleState();
  window.location.hash = '#/today';
});

afterEach(() => {
  delete window.__CADDIS_APP__;
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('seedPrefs', () => {
  it('writes a 200 answer into caddis-next-prefs and caddis-hub-theme', async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        return jsonReply(200, {
          schema: 1,
          effects: 'calm',
          robot: false,
          board: true,
          theme: 'light',
          notices: false,
          setupDone: true,
        });
      }),
    );

    await seedPrefs(500);

    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe('/api/prefs');
    expect(calls[0]!.init?.headers).toMatchObject({ 'X-Caddis-Hub-Tab': 'tab-test' });
    expect(JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? 'null')).toEqual({
      effects: 'calm',
      robot: false,
      board: true,
    });
    expect(window.localStorage.getItem(THEME_KEY)).toBe('light');
    expect(window.localStorage.getItem(NOTICES_KEY)).toBeNull();
  });

  it('stores notices in the app and not in a browser', async () => {
    let noticesValue: unknown = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        jsonReply(200, {
          schema: 1,
          effects: 'full',
          robot: true,
          board: false,
          theme: 'system',
          notices: noticesValue,
          setupDone: false,
        }),
      ),
    );

    await seedPrefs(500);
    expect(window.localStorage.getItem(NOTICES_KEY)).toBeNull();

    window.__CADDIS_APP__ = true;
    noticesValue = 'no';
    await seedPrefs(500);
    expect(window.localStorage.getItem(NOTICES_KEY)).toBeNull();

    noticesValue = false;
    await seedPrefs(500);
    expect(window.localStorage.getItem(NOTICES_KEY)).toBe('false');
  });

  it('ends after capMs when the answer never comes and leaves storage alone', async () => {
    vi.useFakeTimers();
    const initialPrefs = JSON.stringify({ effects: 'off', robot: false, board: true });
    window.localStorage.setItem(PREFS_KEY, initialPrefs);
    window.localStorage.setItem(THEME_KEY, 'dark');

    let aborted = false;
    let resolveLate: ((r: Response) => void) | undefined;
    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init?: RequestInit) => {
        init?.signal?.addEventListener('abort', () => {
          aborted = true;
        });
        return new Promise<Response>((resolve) => {
          resolveLate = resolve;
        });
      }),
    );

    let finished = false;
    const p = seedPrefs(500).then(() => {
      finished = true;
    });

    await vi.advanceTimersByTimeAsync(499);
    expect(finished).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    await p;
    expect(finished).toBe(true);
    expect(aborted).toBe(true);

    // Even a late response arriving after capMs must not overwrite storage.
    resolveLate?.(
      jsonReply(200, {
        schema: 1,
        effects: 'full',
        robot: true,
        board: false,
        theme: 'light',
        notices: true,
        setupDone: false,
      }),
    );
    await Promise.resolve();

    expect(window.localStorage.getItem(PREFS_KEY)).toBe(initialPrefs);
    expect(window.localStorage.getItem(THEME_KEY)).toBe('dark');
  });

  it.each([401, 404, 500, 204])('ends at once on status %i and leaves storage alone', async (status) => {
    const initialPrefs = JSON.stringify({ effects: 'calm', robot: false, board: false });
    window.localStorage.setItem(PREFS_KEY, initialPrefs);
    window.localStorage.setItem(THEME_KEY, 'light');

    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(status, { error: 'no' })));

    const t0 = performance.now();
    await seedPrefs(5000);
    const elapsed = performance.now() - t0;

    expect(elapsed).toBeLessThan(500);
    expect(window.localStorage.getItem(PREFS_KEY)).toBe(initialPrefs);
    expect(window.localStorage.getItem(THEME_KEY)).toBe('light');
  });

  it('does not call fetch and leaves storage alone when there is no tab token', async () => {
    window.localStorage.removeItem(TAB_KEY);
    window.localStorage.setItem(THEME_KEY, 'dark');
    const spy = vi.fn();
    vi.stubGlobal('fetch', spy);

    await seedPrefs(500);
    savePrefs({ effects: 'calm' });
    await Promise.resolve();

    expect(spy).not.toHaveBeenCalled();
    expect(window.localStorage.getItem(THEME_KEY)).toBe('dark');
  });
});

describe('savePrefs', () => {
  it('sends only the changed keys to POST /api/prefs', async () => {
    const posted: { headers: Record<string, string>; body: unknown }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
        if (url === '/api/prefs') {
          posted.push({
            headers: (init?.headers ?? {}) as Record<string, string>,
            body: JSON.parse(String(init?.body ?? 'null')),
          });
          return jsonReply(200, { schema: 1 });
        }
        return jsonReply(404);
      }),
    );

    savePrefs({ effects: 'calm' });
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]!.headers).toMatchObject({
      'X-Caddis-Hub-Tab': 'tab-test',
      'X-CSRF-Token': 'csrf-1',
      'Content-Type': 'application/json',
    });
    expect(posted[0]!.body).toEqual({ effects: 'calm' });

    savePrefs({ board: true, notices: false });
    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[1]!.body).toEqual({ board: true, notices: false });
  });

  it('refreshes the CSRF token and retries once on 403', async () => {
    let sessions = 0;
    let posts = 0;
    const seenTokens: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/session') {
          return jsonReply(200, { schema: 1, csrf_token: `csrf-fresh-${++sessions}`, versions: {} });
        }
        if (url === '/api/prefs') {
          posts += 1;
          seenTokens.push(String((init?.headers as Record<string, string>)?.['X-CSRF-Token'] ?? ''));
          return posts === 1 ? jsonReply(403, { error: 'bad_csrf' }) : jsonReply(200, { schema: 1 });
        }
        return jsonReply(404);
      }),
    );

    savePrefs({ setupDone: true });
    await waitFor(() => expect(posts).toBe(2));
    expect(seenTokens[1]).toBe('csrf-fresh-1');
  });

  it('keeps rapid changes in order without losing any key, and never throws when saving fails', async () => {
    const posted: unknown[] = [];
    let releaseFirst: (() => void) | undefined;
    let callNo = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
        callNo += 1;
        if (callNo === 1) {
          await new Promise<void>((r) => {
            releaseFirst = r;
          });
        }
        posted.push(JSON.parse(String(init?.body ?? 'null')));
        return jsonReply(200, { schema: 1 });
      }),
    );

    savePrefs({ effects: 'calm' });
    savePrefs({ robot: false });
    savePrefs({ theme: 'light' });

    await waitFor(() => expect(releaseFirst).toBeTypeOf('function'));
    releaseFirst!();

    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[0]).toEqual({ effects: 'calm' });
    expect(posted[1]).toEqual({ robot: false, theme: 'light' });

    // Network errors, 500s and synchronous throws never throw or reject.
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(500)));
    expect(() => savePrefs({ board: true })).not.toThrow();

    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('offline'))));
    expect(() => savePrefs({ effects: 'off' })).not.toThrow();

    vi.stubGlobal('fetch', vi.fn(() => {
      throw new Error('sync boom');
    }));
    expect(() => savePrefs({ robot: true })).not.toThrow();
    await new Promise((r) => setTimeout(r, 10));
  });
});

describe('usePrefs and Shell theme persistence', () => {
  it('calls savePrefs once per change under StrictMode with only the changed key', async () => {
    const posted: unknown[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
        if (url === '/api/prefs') {
          posted.push(JSON.parse(String(init?.body ?? 'null')));
          return jsonReply(200, { schema: 1 });
        }
        return jsonReply(404);
      }),
    );

    const { result } = renderHook(() => usePrefs(), {
      wrapper: ({ children }) => createElement(StrictMode, null, children),
    });

    act(() => {
      result.current[1]({ robot: false });
    });

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted).toEqual([{ robot: false }]);
    expect(JSON.parse(window.localStorage.getItem(PREFS_KEY) ?? 'null')).toEqual({
      effects: 'full',
      robot: false,
      board: false,
    });
  });

  it('saves the theme from both the top bar button and the search dialog, even if a save fails', async () => {
    const posted: unknown[] = [];
    let failPrefs = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
        if (url === '/api/hidden' || url === '/api/notes') return jsonReply(200, { schema: 1, notes: [] });
        if (url === '/api/guides') return jsonReply(200, { schema: 1, guides: [] });
        if (url === '/api/prefs') {
          posted.push(JSON.parse(String(init?.body ?? 'null')));
          if (failPrefs) throw new Error('disk offline');
          return jsonReply(200, { schema: 1 });
        }
        return jsonReply(404);
      }),
    );

    render(
      createElement(
        StrictMode,
        null,
        createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(Shell) }),
      ),
    );

    // 1. Top bar theme button (starts dark -> flips to light)
    fireEvent.click(screen.getByRole('button', { name: 'Change light and dark' }));
    await waitFor(() => expect(posted).toContainEqual({ theme: 'light' }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe('light');

    // 2. Search dialog theme command (flips light -> dark), even when /api/prefs fails
    failPrefs = true;
    fireEvent.click(screen.getByRole('button', { name: 'Search, Control K' }));
    const searchOpt = await screen.findByRole('option', { name: /Change light and dark/ });
    fireEvent.click(searchOpt);

    await waitFor(() => expect(posted).toContainEqual({ theme: 'dark' }));
    expect(window.localStorage.getItem(THEME_KEY)).toBe('dark');
    expect(screen.getByTestId('headline')).toBeTruthy();
  });
});
