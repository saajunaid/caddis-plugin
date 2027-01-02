// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createElement, StrictMode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MAX_PATHS as HUB_MAX_PATHS, type SetupAgent, type SetupTool, type SetupView } from '../../src/hub/setup.js';
import { captureTab, TAB_KEY } from '../../ui/src/api';
import { HubProvider } from '../../ui/src/next/hub';
import { parseRoute } from '../../ui/src/next/route';
import { seedPrefs } from '../../ui/src/next/savedPrefs';
import { MAX_PATHS, resetSetupCsrf } from '../../ui/src/next/setup/api';
import SetupPage from '../../ui/src/next/setup/SetupPage';
import { Shell } from '../../ui/src/next/Shell';
import { sampleState } from './nextSample';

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
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const baseTools = (): SetupTool[] => [
  { id: 'python', found: true, version: '3.13.17' },
  { id: 'git', found: true, version: '2.45.1' },
  { id: 'gh', found: true, version: '2.96.0' },
];

const baseAgents = (): SetupAgent[] => [
  { id: 'claude', name: 'Claude Code', present: true, version: '1.3.292', state: 'current' },
  { id: 'agy', name: 'agy (Antigravity)', present: true, version: null, state: 'missing' },
  { id: 'codex', name: 'Codex', present: false, version: null, state: 'absent' },
  { id: 'copilot', name: 'GitHub Copilot', present: true, version: '1.3.280', state: 'stale' },
];

const makeView = (more: Partial<SetupView> = {}): SetupView => ({
  schema: 1,
  app: true,
  agents: baseAgents(),
  tools: baseTools(),
  repos: [],
  running: null,
  last: null,
  ...more,
});

beforeEach(() => {
  window.localStorage.clear();
  window.localStorage.setItem(TAB_KEY, 'tab-setup');
  current.state = sampleState();
  window.location.hash = '';
  resetSetupCsrf();
});

afterEach(() => {
  delete window.__CADDIS_APP__;
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  window.location.hash = '';
});

describe('MAX_PATHS and route parser', () => {
  it('matches MAX_PATHS of hub/setup.ts', () => {
    expect(MAX_PATHS).toBe(50);
    expect(MAX_PATHS).toBe(HUB_MAX_PATHS);
  });

  it('parses #/setup as the setup page', () => {
    expect(parseRoute('#/setup')).toEqual({ page: 'setup', drawer: null, args: [] });
  });
});

describe('start page rule', () => {
  const prefsBody = (setupDone: boolean) => ({
    schema: 1,
    effects: 'full',
    robot: true,
    board: false,
    theme: 'system',
    notices: true,
    setupDone,
  });

  it.each(['', '#', '#/'])('goes to #/setup in the app when setupDone is false and hash is %j', async (initialHash) => {
    window.__CADDIS_APP__ = true;
    window.location.hash = initialHash;
    const calls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      calls.push(url);
      return jsonReply(200, prefsBody(false));
    }));

    await seedPrefs(500);

    expect(calls).toEqual(['/api/prefs']);
    expect(window.location.hash).toBe('#/setup');
  });

  it('goes to #/setup after captureTab removes #tab=... from the login redirect', async () => {
    window.__CADDIS_APP__ = true;
    window.location.hash = '#tab=fresh-token';
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, prefsBody(false))));

    captureTab();
    await seedPrefs(500);

    expect(window.location.hash).toBe('#/setup');
  });

  it('keeps an existing hash from an alert even when inApp is true and setupDone is false', async () => {
    window.__CADDIS_APP__ = true;
    window.location.hash = '#/item/pr%3Aacme%2Fshop%3A214';
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, prefsBody(false))));

    captureTab();
    await seedPrefs(500);

    expect(window.location.hash).toBe('#/item/pr%3Aacme%2Fshop%3A214');
  });

  it('opens Today when not in the app or when setupDone is true', async () => {
    window.location.hash = '';
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, prefsBody(false))));
    await seedPrefs(500);
    expect(parseRoute(window.location.hash).page).toBe('today');

    window.__CADDIS_APP__ = true;
    window.location.hash = '';
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, prefsBody(true))));
    await seedPrefs(500);
    expect(parseRoute(window.location.hash).page).toBe('today');
  });

  it('opens Today when reading prefs fails or takes too long', async () => {
    window.__CADDIS_APP__ = true;
    window.location.hash = '';
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(500)));
    await seedPrefs(500);
    expect(parseRoute(window.location.hash).page).toBe('today');

    vi.useFakeTimers();
    window.location.hash = '';
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => undefined)));
    const pending = seedPrefs(500);
    await vi.advanceTimersByTimeAsync(500);
    await pending;
    expect(parseRoute(window.location.hash).page).toBe('today');
  });
});

describe('SetupPage: agents, states, versions, sorting and Codex line', () => {
  it('shows all seven states with their exact words, accessible buttons only for missing and stale, versions, and found agents first', async () => {
    const agents: SetupAgent[] = [
      { id: 'claude', name: 'Claude Absent', present: false, version: null, state: 'absent' },
      { id: 'agy', name: 'Claude Code', present: true, version: null, state: 'missing' },
      { id: 'codex', name: 'agy', present: true, version: '1.3.280', state: 'stale' },
      { id: 'copilot', name: 'Copilot Unsup', present: true, version: null, state: 'unsupported' },
      { id: 'claude', name: 'Agent Current', present: true, version: '1.3.292', state: 'current' },
      { id: 'agy', name: 'Agent Ahead', present: true, version: '1.4.0', state: 'ahead' },
      { id: 'copilot', name: 'Agent Unknown', present: false, version: null, state: 'unknown' },
    ];
    // Give unique ids in runtime payload so React keys are distinct while exercising all 7 DriftState values.
    const distinct = agents.map((a, i) => ({ ...a, id: (`agent-${i}` as unknown as SetupAgent['id']) }));
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, makeView({ agents: distinct }))));

    render(createElement(SetupPage));

    await screen.findByText('Found, caddis is not installed');
    expect(screen.getByRole('heading', { level: 1, name: 'Set up caddis' })).toBeTruthy();
    expect(screen.getByText('Three steps. You can come back to this page later.')).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: '1. Coding agents' })).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: '2. Tools' })).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: '3. Project folders' })).toBeTruthy();

    expect(screen.getByText('Ready')).toBeTruthy();
    expect(screen.getByText('Found, caddis is not installed')).toBeTruthy();
    expect(screen.getByText('Found, an update is ready')).toBeTruthy();
    expect(screen.getByText('Ready, newer than this app')).toBeTruthy();
    expect(screen.getByText('Found, caddis cannot set it up yet')).toBeTruthy();
    expect(screen.getByText('Not found')).toBeTruthy();
    expect(screen.getByText('Could not check')).toBeTruthy();

    expect(screen.getByText('caddis 1.3.292')).toBeTruthy();
    expect(screen.getByText('caddis 1.3.280')).toBeTruthy();
    expect(screen.getByText('caddis 1.4.0')).toBeTruthy();

    const installBtn = screen.getByRole('button', { name: 'Install caddis in Claude Code' });
    expect(installBtn.textContent).toBe('Install');
    const updateBtn = screen.getByRole('button', { name: 'Update caddis in agy' });
    expect(updateBtn.textContent).toBe('Update');

    // Only those 2 buttons exist in the Coding agents section.
    const agentSection = screen.getByRole('heading', { level: 2, name: '1. Coding agents' }).closest('section')!;
    expect(within(agentSection).getAllByRole('button')).toHaveLength(2);

    // Found agents (present: true) appear before not-found agents (present: false).
    const names = [...agentSection.querySelectorAll('[data-testid="agent-row"] b')].map((el) => el.textContent);
    expect(names).toEqual([
      'Claude Code',
      'agy',
      'Copilot Unsup',
      'Agent Current',
      'Agent Ahead',
      'Claude Absent',
      'Agent Unknown',
    ]);
  });

  it('shows the Codex /hooks line only when codex is current or ahead', async () => {
    const codexLine = 'Open Codex, type /hooks and trust the caddis hooks one time.';
    for (const [state, shown] of [
      ['current', true],
      ['ahead', true],
      ['missing', false],
      ['stale', false],
      ['absent', false],
      ['unknown', false],
      ['unsupported', false],
    ] as const) {
      vi.stubGlobal(
        'fetch',
        vi.fn(async () =>
          jsonReply(
            200,
            makeView({
              agents: [{ id: 'codex', name: 'Codex', present: state !== 'absent', version: '1.3.292', state }],
            }),
          ),
        ),
      );
      render(createElement(SetupPage));
      await screen.findByText('Codex');
      if (shown) expect(screen.getByText(codexLine), state).toBeTruthy();
      else expect(screen.queryByText(codexLine), state).toBeNull();
      cleanup();
    }
  });
});

describe('SetupPage: install polling, timers, errors and unmount', () => {
  it('starts 2 s reads on 202, disables other actions while keeping Open the hub enabled, stops on running: null, and shows last with role=status', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let view = makeView({
      agents: [
        { id: 'claude', name: 'Claude Code', present: true, version: null, state: 'missing' },
        { id: 'agy', name: 'agy (Antigravity)', present: true, version: '1.3.280', state: 'stale' },
      ],
      tools: [
        { id: 'python', found: false, version: null },
        { id: 'git', found: true, version: '2.45.1' },
        { id: 'gh', found: true, version: '2.96.0' },
      ],
    });
    const calls: { method: string; url: string; body?: unknown }[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ method, url, body });
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
      if (url === '/api/setup/install' && method === 'POST') {
        view = { ...view, running: 'claude', last: null };
        return jsonReply(202, { schema: 1, running: 'claude' });
      }
      if (url === '/api/prefs') return jsonReply(200, { schema: 1 });
      return jsonReply(200, view);
    }));

    render(createElement(SetupPage));
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByRole('button', { name: 'Install caddis in Claude Code' })).toBeTruthy();

    // Idle page makes no extra requests over a long time.
    const beforeIdle = calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(calls).toHaveLength(beforeIdle);

    // Start install.
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Install caddis in Claude Code' }));
    });
    expect(calls.find((c) => c.url === '/api/setup/install')?.body).toEqual({ agent: 'claude' });

    const installingBtn = screen.getByRole('button', { name: 'Installing…' }) as HTMLButtonElement;
    expect(installingBtn.disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Update caddis in agy (Antigravity)' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Add Python' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: /^Add( \d|$)/ })).toBeNull();
    expect((screen.getByRole('button', { name: 'Check again' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Open the hub' }) as HTMLButtonElement).disabled).toBe(false);

    // Poll 1 at 2 s: still running.
    const readsBefore = calls.filter((c) => c.url === '/api/setup').length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(calls.filter((c) => c.url === '/api/setup')).toHaveLength(readsBefore + 1);

    // Poll 2 at 4 s: finishes with ok: true and text in last.
    view = {
      ...view,
      running: null,
      last: { what: 'claude', ok: true, text: 'Restart Claude Code to load the new skills.' },
      agents: [
        { id: 'claude', name: 'Claude Code', present: true, version: '1.3.292', state: 'current' },
        { id: 'agy', name: 'agy (Antigravity)', present: true, version: '1.3.280', state: 'stale' },
      ],
    };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });

    const claudeRow = screen.getByText('Claude Code').closest<HTMLElement>('[data-testid="agent-row"]')!;
    expect(within(claudeRow).getByText('Ready')).toBeTruthy();
    expect(within(claudeRow).getByText('Restart Claude Code to load the new skills.')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toBe('Restart Claude Code to load the new skills.');

    // Other buttons are re-enabled and reads have stopped.
    expect((screen.getByRole('button', { name: 'Update caddis in agy (Antigravity)' }) as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByRole('button', { name: 'Add Python' }) as HTMLButtonElement).disabled).toBe(false);
    expect((screen.getByRole('button', { name: 'Check again' }) as HTMLButtonElement).disabled).toBe(false);

    const readsAfterDone = calls.filter((c) => c.url === '/api/setup').length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(calls.filter((c) => c.url === '/api/setup')).toHaveLength(readsAfterDone);
  });

  it('polls when an install was already running before the page opened, survives a failed read, and stops timers on unmount', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let pollNo = 0;
    let setupReads = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/setup') {
        setupReads += 1;
        if (setupReads === 1) {
          return jsonReply(200, makeView({
            running: 'python',
            tools: [
              { id: 'python', found: false, version: null },
              { id: 'git', found: true, version: '2.45.1' },
              { id: 'gh', found: true, version: '2.96.0' },
            ],
          }));
        }
        pollNo += 1;
        if (pollNo === 1) throw new Error('network down');
        if (pollNo === 2) {
          return jsonReply(200, makeView({
            running: 'python',
            tools: [
              { id: 'python', found: false, version: null },
              { id: 'git', found: true, version: '2.45.1' },
              { id: 'gh', found: true, version: '2.96.0' },
            ],
          }));
        }
        return jsonReply(200, makeView({
          running: null,
          last: { what: 'python', ok: false, text: 'The Python setup ended with code 1603.' },
          tools: [
            { id: 'python', found: false, version: null },
            { id: 'git', found: true, version: '2.45.1' },
            { id: 'gh', found: true, version: '2.96.0' },
          ],
        }));
      }
      return jsonReply(200, {});
    }));

    const { unmount } = render(createElement(SetupPage));
    await act(async () => {
      await Promise.resolve();
    });

    expect((screen.getByRole('button', { name: 'Installing…' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByRole('button', { name: /^Add( \d|$)/ })).toBeNull();
    expect((screen.getByRole('button', { name: 'Check again' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Open the hub' }) as HTMLButtonElement).disabled).toBe(false);

    // First poll fails -> shows retry message and keeps polling.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(screen.getByText('The hub did not answer. Trying again.')).toBeTruthy();

    // Second poll succeeds while still running -> clears retry message.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(screen.queryByText('The hub did not answer. Trying again.')).toBeNull();

    // Third poll finishes with failed Python last -> shows text in Python row with role=status.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    const pythonRow = screen.getByText('Python').closest<HTMLElement>('[data-testid="tool-row"]')!;
    expect(within(pythonRow).getByText('The Python setup ended with code 1603.')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toBe('The Python setup ended with code 1603.');

    unmount();
  });

  it('clears the polling timer on unmount and ignores late responses', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let reads = 0;
    let resolveLate: ((r: Response) => void) | undefined;
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url === '/api/setup') {
        reads += 1;
        if (reads === 1) return Promise.resolve(jsonReply(200, makeView({ running: 'agy' })));
        return new Promise<Response>((r) => {
          resolveLate = r;
        });
      }
      return Promise.resolve(jsonReply(200, {}));
    }));

    const { unmount } = render(createElement(SetupPage));
    await act(async () => {
      await Promise.resolve();
    });
    expect(reads).toBe(1);

    // Trigger one in-flight poll, then unmount before it resolves.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    expect(reads).toBe(2);
    unmount();

    resolveLate?.(jsonReply(200, makeView({ running: 'agy' })));
    await act(async () => {
      await Promise.resolve();
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(reads).toBe(2);
  });
});

describe('SetupPage: 403 sign_in_again, CSRF retry, tools and plain error words', () => {
  it('shows exact sign_in_again text without retrying on 403 sign_in_again, and retries once on 403 bad_csrf', async () => {
    let mode: 'sign_in_again' | 'bad_csrf' = 'sign_in_again';
    let postCount = 0;
    let sessionCount = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/session') {
        sessionCount += 1;
        return jsonReply(200, { schema: 1, csrf_token: `csrf-${sessionCount}`, versions: {} });
      }
      if (url === '/api/setup' && (init?.method ?? 'GET') === 'GET') {
        return jsonReply(200, makeView());
      }
      if (url === '/api/setup/install') {
        postCount += 1;
        if (mode === 'sign_in_again') return jsonReply(403, { schema: 1, error: 'sign_in_again' });
        return postCount === 1
          ? jsonReply(403, { schema: 1, error: 'bad_csrf' })
          : jsonReply(202, { schema: 1, running: 'agy' });
      }
      return jsonReply(200, {});
    }));

    render(createElement(SetupPage));
    const btn = await screen.findByRole('button', { name: 'Install caddis in agy (Antigravity)' });
    fireEvent.click(btn);

    await screen.findByText('Open the hub again to sign in, then try once more.');
    expect(postCount).toBe(1);
    expect(sessionCount).toBe(1);

    // Now test normal 403 bad_csrf -> retries once with fresh CSRF token.
    mode = 'bad_csrf';
    postCount = 0;
    fireEvent.click(screen.getByRole('button', { name: 'Install caddis in agy (Antigravity)' }));
    await screen.findByRole('button', { name: 'Installing…' });
    expect(postCount).toBe(2);
    expect(sessionCount).toBe(2);
  });

  it.each([
    ['nothing_to_do', { agents: baseAgents().map((a) => ({ ...a, state: 'current' as const })) }, 'Nothing needs to be installed for this agent right now.'],
    ['busy', { running: 'copilot' }, 'Another install is running. Wait until it finishes.'],
  ])('reads the state again after the refusal %s', async (error, change, words) => {
    let refused = false;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'c' });
      if (init?.method === 'POST') {
        refused = true;
        return jsonReply(409, { schema: 1, error });
      }
      return jsonReply(200, refused ? makeView(change) : makeView());
    }));
    render(createElement(SetupPage));
    fireEvent.click(await screen.findByRole('button', { name: 'Install caddis in agy (Antigravity)' }));
    expect(await screen.findByText(words)).toBeTruthy();
    if (error === 'busy') expect(await screen.findByRole('button', { name: 'Installing…' })).toBeTruthy();
    else await waitFor(() => expect(screen.queryByRole('button', { name: /^(Install|Update) caddis/ })).toBeNull());
  });

  it('shows external links for missing git and gh, Python note, and plain sentences for every error code', async () => {
    const errorCodes = [
      ['busy', 'Another install is running. Wait until it finishes.'],
      ['nothing_to_do', 'Nothing needs to be installed for this agent right now.'],
      ['already_there', 'Python is already installed on this computer.'],
      ['not_supported', 'The hub can install Python on Windows only.'],
      ['bad_path', 'Enter a full folder path on a local drive, such as C:\\Projects.'],
      ['not_a_folder', 'That path is not a folder on this computer.'],
      ['not_a_project', 'One of those folders is not a git project of yours.'],
      ['bad_request', 'The hub could not use that request.'],
      ['write_failed', 'The hub could not save this change on disk.'],
    ] as const;
    let currentCode: string = 'not_supported';

    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
      if (url === '/api/setup' && (init?.method ?? 'GET') === 'GET') {
        return jsonReply(200, makeView({
          tools: [
            { id: 'python', found: false, version: null },
            { id: 'git', found: false, version: null },
            { id: 'gh', found: false, version: null },
          ],
        }));
      }
      if (url === '/api/setup/python') return jsonReply(409, { schema: 1, error: currentCode });
      return jsonReply(200, {});
    }));

    render(createElement(SetupPage));
    await screen.findByText('The agents need it for the caddis hooks. It comes from python.org, for your user only.');

    const gitLink = screen.getByRole('link', { name: 'Download git' }) as HTMLAnchorElement;
    expect(gitLink.href).toBe('https://git-scm.com/download/win');
    expect(gitLink.target).toBe('_blank');
    expect(gitLink.rel).toBe('noreferrer noopener');

    const ghLink = screen.getByRole('link', { name: 'Download GitHub CLI (gh)' }) as HTMLAnchorElement;
    expect(ghLink.href).toBe('https://cli.github.com/');
    expect(ghLink.target).toBe('_blank');
    expect(ghLink.rel).toBe('noreferrer noopener');

    for (const [code, words] of errorCodes) {
      currentCode = code;
      fireEvent.click(screen.getByRole('button', { name: 'Add Python' }));
      await screen.findByText(words);
      const alert = screen.getByRole('alert');
      await waitFor(() => expect(alert.textContent, code).toBe(words));
    }
  });
});

describe('SetupPage: project folders, parts of 50, Check again, Open the hub, and Shell integration', () => {
  it('scans usual places and typed folder on Enter, handles empty and 200-cap scans, marks already-added folders, and adds in parts of 50', async () => {
    let repos: string[] = [];
    let scanRepos: string[] = [];
    const urls: string[] = [];
    const addedBatches: string[][] = [];

    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      urls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
      if (url.startsWith('/api/setup/scan')) {
        return jsonReply(200, { schema: 1, root: 'C:\\Projects', repos: scanRepos });
      }
      if (url === '/api/setup/repos' && init?.method === 'POST') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>;
        expect(Object.keys(body)).toEqual(['paths']);
        const batch = body.paths as string[];
        addedBatches.push(batch);
        repos = [...new Set([...repos, ...batch])];
        return jsonReply(200, { schema: 1, repos });
      }
      return jsonReply(200, makeView({ repos }));
    }));

    render(createElement(SetupPage));
    await screen.findByText('No project folder yet.');

    const field = screen.getByLabelText('Folder') as HTMLInputElement;
    expect(field.placeholder).toBe('C:\\Projects');
    expect(screen.queryByRole('button', { name: /^Add( \d|$)/ })).toBeNull();

    // Empty field -> usual places, empty result.
    scanRepos = [];
    fireEvent.click(screen.getByRole('button', { name: 'Find projects' }));
    await screen.findByText('No project found in C:\\Projects.', { selector: '.setup-bar p' });
    expect(urls).toContain('GET /api/setup/scan');
    expect(screen.queryByRole('button', { name: /^Add( \d|$)/ })).toBeNull();

    // Typed path + Enter -> encoded root; 1 already added + 2 new.
    repos = ['C:\\Projects\\already'];
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await screen.findByText('C:\\Projects\\already');
    expect(urls).toContain('GET /api/setup?fresh=1');

    scanRepos = ['C:\\Projects\\already', 'C:\\Projects\\one', 'C:\\Projects\\two'];
    fireEvent.change(field, { target: { value: 'C:\\Projects' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    await screen.findByText(/3 projects found in/, { selector: '.setup-bar p' });
    expect(urls).toContain('GET /api/setup/scan?root=C%3A%5CProjects');

    // Already-added folder has "already added" and no checkbox; the other 2 are ticked checkboxes.
    expect(screen.getByText('already added')).toBeTruthy();
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes).toHaveLength(2);
    expect(boxes.every((b) => b.checked)).toBe(true);
    expect((screen.getByRole('button', { name: 'Add 2 projects' }) as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getByText('2 projects are not added yet.')).toBeTruthy();

    // Unticking all disables Add.
    fireEvent.click(boxes[0]!);
    fireEvent.click(boxes[1]!);
    expect((screen.getByRole('button', { name: 'Add' }) as HTMLButtonElement).disabled).toBe(true);

    // Scan returning 200 folders shows the 200 cap notice; 120 new folders send in parts of 50, 50, 20.
    scanRepos = Array.from({ length: 200 }, (_, i) => (i < 80 ? 'C:\\Projects\\already' : `C:\\Projects\\r-${i}`)).map((p, i) =>
      i === 0 ? 'C:\\Projects\\already' : `C:\\Projects\\repo-${i}`,
    );
    // Mark first 80 as already added so 120 are ticked, while total found is 200.
    repos = scanRepos.slice(0, 80);
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    await waitFor(() => expect(screen.getAllByText(/C:\\Projects\\repo-1/).length).toBeGreaterThan(0));
    fireEvent.click(screen.getByRole('button', { name: 'Find projects' }));
    await screen.findByText(/stopped at 200/, { selector: '.setup-bar p' });

    addedBatches.length = 0;
    fireEvent.click(screen.getByRole('button', { name: 'Add 120 projects' }));
    await waitFor(() => expect(addedBatches).toHaveLength(3));
    expect(addedBatches.map((b) => b.length)).toEqual([50, 50, 20]);
    expect(await screen.findByText('120 projects added.', { selector: '.good' })).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('keeps Add off while an install runs', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      jsonReply(200, url.startsWith('/api/setup/scan') ? { schema: 1, root: 'C:\\P', repos: ['C:\\P\\a'] } : makeView({ running: 'claude' }))));
    render(createElement(SetupPage));
    fireEvent.click(await screen.findByRole('button', { name: 'Find projects' }));
    expect(((await screen.findByRole('button', { name: 'Add 1 project' })) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(true);
  });

  it('unticks and ticks all found projects, and has no Add button before a look', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      jsonReply(200, url.startsWith('/api/setup/scan') ? { schema: 1, root: 'C:\\P', repos: ['C:\\P\\a', 'C:\\P\\b', 'C:\\P\\c'] } : makeView({ repos: ['C:\\P\\c'] }))));
    render(createElement(SetupPage));
    fireEvent.click(await screen.findByRole('button', { name: 'Find projects' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Untick all' }));
    expect(screen.getAllByRole('checkbox').map((b) => (b as HTMLInputElement).checked)).toEqual([false, false]);
    expect((screen.getByRole('button', { name: 'Add' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Tick all' }));
    expect(screen.getAllByRole('checkbox').map((b) => (b as HTMLInputElement).checked)).toEqual([true, true]);
    cleanup();
    render(createElement(SetupPage));
    await screen.findByRole('button', { name: 'Find projects' });
    expect(screen.queryByRole('button', { name: /^Add( \d|$)/ })).toBeNull();
  });

  it('says "signed out" also while an install runs, and names the usual places', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false });
    let out = false;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.startsWith('/api/setup/scan')) return jsonReply(200, { schema: 1, root: null, repos: [] });
      return out ? jsonReply(401, { schema: 1, error: 'unauthorized' }) : jsonReply(200, makeView({ running: 'claude' }));
    }));
    render(createElement(SetupPage));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Find projects' })); });
    expect(screen.getByText('No project found in the usual places.', { selector: '.setup-bar p' })).toBeTruthy();
    out = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    expect(screen.getByText('Signed out. Run caddis hub open.')).toBeTruthy();
  });

  it('says it when a later part of 50 fails, and shows what is added already', async () => {
    const all = Array.from({ length: 60 }, (_, i) => `C:\\P\\${i}`);
    let parts = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'c' });
      if (init?.method === 'POST') return ++parts === 1 ? jsonReply(200, { schema: 1, repos: all.slice(0, 50) }) : jsonReply(500, { schema: 1, error: 'write_failed' });
      if (url.startsWith('/api/setup/scan')) return jsonReply(200, { schema: 1, root: 'C:\\P', repos: all });
      return jsonReply(200, makeView({ repos: parts > 0 ? all.slice(0, 50) : [] }));
    }));
    render(createElement(SetupPage));
    fireEvent.click(await screen.findByRole('button', { name: 'Find projects' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Add 60 projects' }));
    await screen.findByText('The hub could not save this change on disk. Some projects are added already.');
    expect(await screen.findByRole('button', { name: 'Add 10 projects' })).toBeTruthy();
  });

  it('"Open the hub" is yellow only when nothing is left to do', async () => {
    const main = async (): Promise<boolean> => (await screen.findByRole('button', { name: 'Open the hub' })).classList.contains('p');
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, makeView())));
    render(createElement(SetupPage));
    await screen.findByText('Claude Code');
    expect(await main()).toBe(false);
    cleanup();
    vi.stubGlobal('fetch', vi.fn(async () => jsonReply(200, makeView({ agents: baseAgents().slice(0, 1) }))));
    render(createElement(SetupPage));
    await screen.findByText('Claude Code');
    expect(await main()).toBe(true);
  });

  it('Open the hub saves setupDone: true and goes to #/today, EffectsMenu links to #/setup, and Shell keys J K 1 2 do not act on #/setup', async () => {
    const prefsPosted: unknown[] = [];
    const actionsPosted: unknown[] = [];
    window.location.hash = '#/today';

    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/session') return jsonReply(200, { schema: 1, csrf_token: 'csrf-1', versions: {} });
      if (url === '/api/hidden' || url === '/api/notes') return jsonReply(200, { schema: 1, notes: [] });
      if (url === '/api/guides') return jsonReply(200, { schema: 1, guides: [] });
      if (url === '/api/prefs' && init?.method === 'POST') {
        prefsPosted.push(JSON.parse(String(init.body)));
        return jsonReply(200, { schema: 1 });
      }
      if (url === '/api/actions') {
        actionsPosted.push(JSON.parse(String(init?.body ?? '{}')));
        return jsonReply(202, { schema: 1, request: { id: '1', created_at: '2026-10-24T10:50:30Z' } });
      }
      if (url.startsWith('/api/setup')) return jsonReply(200, makeView({ running: 'claude' }));
      return jsonReply(200, {});
    }));

    render(
      createElement(
        StrictMode,
        null,
        createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(Shell) }),
      ),
    );

    // Top navigation does NOT list Set up agents.
    const topNav = screen.getAllByRole('navigation', { name: 'Pages' })[0]!;
    expect(within(topNav).queryByText('Set up agents')).toBeNull();

    // Effects, robot and notices menu has Set up agents link to #/setup.
    fireEvent.click(screen.getByRole('button', { name: /Effects:/ }));
    const dialog = screen.getByRole('dialog', { name: 'Effects, robot and notices' });
    const setupLink = within(dialog).getByRole('link', { name: 'Set up agents' }) as HTMLAnchorElement;
    expect(setupLink.getAttribute('href')).toBe('#/setup');
    fireEvent.click(setupLink);
    window.location.hash = '#/setup';
    fireEvent(window, new HashChangeEvent('hashchange'));

    await screen.findByRole('heading', { level: 1, name: 'Set up caddis' });

    // Keys J, K, 1, 2 on #/setup must not trigger Shell item selection or answers.
    for (const key of ['j', 'k', '1', '2']) {
      fireEvent.keyDown(document.body, { key });
    }
    expect(actionsPosted).toEqual([]);
    expect(window.location.hash).toBe('#/setup');

    // Open the hub is enabled even while running: 'claude', saves setupDone: true, and goes to #/today.
    const openBtn = screen.getByRole('button', { name: 'Open the hub' }) as HTMLButtonElement;
    expect(openBtn.disabled).toBe(false);
    fireEvent.click(openBtn);
    expect(window.location.hash).toBe('#/today');
    await waitFor(() => expect(prefsPosted).toContainEqual({ setupDone: true }));
  });
});
