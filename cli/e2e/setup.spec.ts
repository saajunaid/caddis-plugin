import type { Page } from '@playwright/test';
import type { Setup, SetupView } from '../src/hub/setup';
import { cspViolations, expect, test } from './fixtures';

interface FakeSetup {
  setup: Setup;
  state: SetupView;
  scanMap: Record<string, string[]>;
  finishInstall: (ok?: boolean, text?: string) => void;
}

function makeFakeSetup(overrides: Partial<SetupView> = {}): FakeSetup {
  const state: SetupView = {
    schema: 1,
    app: true,
    agents: [
      { id: 'claude', name: 'Claude Code', present: true, version: null, state: 'missing' },
      { id: 'agy', name: 'agy (Antigravity)', present: true, version: '1.3.285', state: 'stale' },
      { id: 'codex', name: 'Codex', present: true, version: '1.3.292', state: 'current' },
      { id: 'copilot', name: 'GitHub Copilot', present: false, version: null, state: 'absent' },
    ],
    tools: [
      { id: 'python', found: false, version: null },
      { id: 'git', found: false, version: null },
      { id: 'gh', found: false, version: null },
    ],
    repos: ['C:\\Projects\\existing-repo'],
    running: null,
    last: null,
    ...overrides,
  };

  const scanMap: Record<string, string[]> = {
    '': ['C:\\Projects\\existing-repo', 'C:\\Projects\\new-shop'],
    'C:\\Projects': ['C:\\Projects\\existing-repo', 'C:\\Projects\\new-shop'],
  };

  const finishInstall = (ok = true, text = 'Installed in Claude Code.'): void => {
    const what = state.running;
    if (!what) return;
    if (what === 'python') {
      state.tools = state.tools.map((t) => (t.id === 'python' && ok ? { ...t, found: true, version: '3.13.17' } : t));
    } else {
      state.agents = state.agents.map((a) => (a.id === what && ok ? { ...a, version: '1.3.292', state: 'current' } : a));
    }
    state.running = null;
    state.last = { what, ok, text };
  };

  const setup: Setup = {
    async view() {
      return structuredClone(state);
    },
    async scan(root) {
      const key = root ?? '';
      const repos = scanMap[key] ?? [];
      return { status: 200, body: { schema: 1, root: root ?? (repos.length > 0 ? 'C:\\Projects' : null), repos } };
    },
    addRepos(body) {
      const rec = (body && typeof body === 'object' ? body : {}) as { paths?: unknown };
      if (!Array.isArray(rec.paths) || rec.paths.length === 0) return { status: 400, body: { schema: 1, error: 'bad_request' } };
      state.repos = [...new Set([...state.repos, ...(rec.paths as string[])])];
      return { status: 200, body: { schema: 1, repos: state.repos } };
    },
    async install(body) {
      if (state.running) return { status: 409, body: { schema: 1, error: 'busy' } };
      const agent = (body as { agent?: string } | null)?.agent ?? '';
      const found = state.agents.find((a) => a.id === agent);
      if (!found) return { status: 400, body: { schema: 1, error: 'bad_request' } };
      state.running = agent;
      state.last = null;
      return { status: 202, body: { schema: 1, running: agent } };
    },
    async installPython() {
      if (state.running) return { status: 409, body: { schema: 1, error: 'busy' } };
      state.running = 'python';
      state.last = null;
      return { status: 202, body: { schema: 1, running: 'python' } };
    },
  };

  return { setup, state, scanMap, finishInstall };
}

const wide = (page: Page): Promise<number> => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

test('in the app with setupDone: false the start page is #/setup, and Open the hub saves setupDone and goes to #/today', async ({
  page,
  openHub,
}) => {
  await page.addInitScript(() => {
    window.__CADDIS_APP__ = true;
  });
  const fake = makeFakeSetup();
  const hub = await openHub('full', undefined, '', undefined, { setup: fake.setup, waitForSetup: true });

  await expect(page).toHaveURL(/#\/setup$/);
  await expect(page.getByRole('heading', { level: 1, name: 'Set up caddis' })).toBeVisible();

  const saved = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/prefs' && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Open the hub' }).click();
  expect((await saved).status()).toBe(200);
  await expect(page).toHaveURL(/#\/today$/);
  await expect(page.getByTestId('headline')).toBeVisible();

  // Reloading now stays on Today because setupDone is true on the server.
  await page.goto(new URL('/', page.url()).href);
  await expect(page.getByTestId('headline')).toBeVisible();
  expect(await cspViolations(page)).toEqual([]);
  expect(hub.problems.console).toEqual([]);
});

test('without __CADDIS_APP__ (or when setupDone is true) the start page is #/today, and the menu links to #/setup', async ({
  page,
  openHub,
}) => {
  const fake = makeFakeSetup();
  const hub = await openHub('full', undefined, '', undefined, { setup: fake.setup });

  await expect(page.locator('main.pg-today')).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Pages' }).first().getByRole('link', { name: 'Set up agents' })).toHaveCount(0);

  await page.locator('.fxb').click();
  const menu = page.getByRole('dialog', { name: 'Effects, robot and notices' });
  await menu.getByRole('link', { name: 'Set up agents' }).click();
  await expect(page).toHaveURL(/#\/setup$/);
  await expect(page.getByRole('heading', { level: 1, name: 'Set up caddis' })).toBeVisible();
  expect(hub.problems.console).toEqual([]);
});

test('in the app with setupDone: true the start page is #/today', async ({ page, openHub }) => {
  await page.addInitScript(() => {
    window.__CADDIS_APP__ = true;
  });
  const fake = makeFakeSetup();
  const hub = await openHub('full', undefined, '', undefined, {
    setup: fake.setup,
    prefs: { setupDone: true },
  });
  await expect(page.locator('main.pg-today')).toBeVisible();
  expect(hub.problems.console).toEqual([]);
});

test('the whole setup page works with the keyboard, with visible focus rings, and ignores J K 1 2', async ({ page, openHub }) => {
  await page.addInitScript(() => {
    window.__CADDIS_APP__ = true;
  });
  const fake = makeFakeSetup();
  const hub = await openHub('full', undefined, '', undefined, { setup: fake.setup, waitForSetup: true });

  // Shell keys J, K, 1, 2 must not trigger actions or change route on #/setup.
  for (const key of ['j', 'k', '1', '2']) await page.keyboard.press(key);
  expect(hub.posted).toEqual([]);
  await expect(page).toHaveURL(/#\/setup$/);

  // Tab through controls inside main.pg-setup and verify visible focus ring on each.
  const mainControls: string[] = [];
  for (let i = 0; i < 30; i++) {
    await page.keyboard.press('Tab');
    const info = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || !el.closest('main.pg-setup')) return null;
      return {
        tag: el.tagName,
        label: el.getAttribute('aria-label') || el.textContent?.trim() || (el as HTMLInputElement).placeholder || el.tagName,
        ring: getComputedStyle(el).outlineStyle !== 'none',
      };
    });
    if (info) {
      expect(info.ring, `focus ring missing on ${info.label}`).toBe(true);
      mainControls.push(info.label);
    }
  }
  expect(mainControls).toContain('Install caddis in Claude Code');
  expect(mainControls).toContain('Open the hub');

  // Install with keyboard Enter -> polls at 2 s -> shows Ready and polite status.
  await page.getByRole('button', { name: 'Install caddis in Claude Code' }).focus();
  const started = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/setup/install' && r.request().method() === 'POST');
  await page.keyboard.press('Enter');
  await expect(page.getByRole('button', { name: 'Installing…' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Check again' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Open the hub' })).toBeEnabled();

  // The page starts its 2 s timer only after the answer of the hub, so wait for it and move the clock until the read is done.
  expect((await started).status()).toBe(202);
  fake.finishInstall(true, 'Installed in Claude Code.');
  await expect(async () => {
    await page.clock.runFor(2_100);
    await expect(page.locator('.note-line').getByText('Installed in Claude Code.')).toBeVisible({ timeout: 500 });
  }).toPass({ timeout: 7_000 });

  // Folder scan with Enter, checkbox toggle with Space, Add with Enter, Open the hub with Enter.
  const folderInput = page.getByLabel('Folder', { exact: true });
  await folderInput.focus();
  await page.keyboard.type('C:\\Projects');
  await page.keyboard.press('Enter');
  await expect(page.locator('.setup-bar').getByText('2 projects found in')).toBeVisible();
  await expect(page.getByText('already added')).toBeVisible();

  const checkbox = page.getByRole('checkbox');
  await expect(checkbox).toBeChecked();
  await checkbox.focus();
  await page.keyboard.press('Space');
  await expect(checkbox).not.toBeChecked();
  await expect(page.getByRole('button', { name: 'Add', exact: true })).toBeDisabled();
  await page.keyboard.press('Space');
  await expect(checkbox).toBeChecked();

  await page.getByRole('button', { name: 'Add 1 project', exact: true }).focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('.setup-paths')).toContainText('C:\\Projects\\new-shop');

  await page.getByRole('button', { name: 'Open the hub' }).focus();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/#\/today$/);
  expect(await cspViolations(page)).toEqual([]);
  expect(hub.problems.console).toEqual([]);
});

for (const [label, theme, width, height, minBtn] of [
  ['360px dark', 'dark', 360, 740, 44],
  ['360px light', 'light', 360, 740, 44],
  ['desktop dark', 'dark', 1440, 900, 40],
  ['desktop light', 'light', 1440, 900, 40],
] as const) {
  test(`fits with no side scroll, h1 then h2, and button heights >= ${minBtn}px: ${label}`, async ({ page, openHub }) => {
    await page.emulateMedia({ colorScheme: theme });
    await page.setViewportSize({ width, height });
    await page.addInitScript(() => {
      window.__CADDIS_APP__ = true;
    });
    const longPath =
      'C:\\Users\\very-long-account-name\\Documents\\deeply\\nested\\enterprise\\workspace\\project-alpha-service-monorepo';
    const fake = makeFakeSetup({ repos: [longPath] });
    fake.scanMap[''] = [longPath, `${longPath}-second-repository-folder`];
    const hub = await openHub('full', undefined, '', undefined, { setup: fake.setup, waitForSetup: true });

    await page.getByRole('button', { name: 'Find projects' }).click();
    await expect(page.locator('.setup-bar').getByText('2 projects found in')).toBeVisible();

    expect(await wide(page)).toBe(0);

    const headings = await page.evaluate(() =>
      [...document.querySelectorAll('main.pg-setup h1, main.pg-setup h2, main.pg-setup h3, main.pg-setup h4')].map((h) => h.tagName),
    );
    expect(headings).toEqual(['H1', 'H2', 'H2', 'H2']);

    const heights = await page.evaluate(() =>
      [...document.querySelectorAll<HTMLButtonElement>('main.pg-setup button')].map((b) => ({
        text: b.textContent?.trim() ?? '',
        h: b.getBoundingClientRect().height,
      })),
    );
    expect(heights.length).toBeGreaterThanOrEqual(6);
    for (const b of heights) {
      expect(b.h, `button "${b.text}" height at ${label}`).toBeGreaterThanOrEqual(minBtn);
    }

    expect(await cspViolations(page)).toEqual([]);
    expect(hub.problems.console).toEqual([]);
  });
}
