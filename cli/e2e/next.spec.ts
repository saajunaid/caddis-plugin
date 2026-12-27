import type { Page } from '@playwright/test';
import { SAMPLE_SHA, sampleState } from '../test/ui/nextSample';
import { expect, test, type Hub, type State } from './fixtures';

/** The shell and Today, with the sample day. */
const RELEASE = { run_id: 501, head_sha: SAMPLE_SHA, facts: ['Title: Search filters', 'UAT: passed', 'Database change: db/014_filters.sql'], commits: ['Search filters (#213)'] };

type Open = (name: 'full', tweak?: (s: State) => void) => Promise<Hub>;
async function openDay(page: Page, openHub: Open, change?: (s: State) => void): Promise<Hub> {
  const hub = await openHub('full', (s) => {
    for (const k of Object.keys(s)) delete s[k];
    Object.assign(s, sampleState(change));
  });
  await page.goto(new URL('/', page.url()).href);
  await expect(page.getByTestId('headline')).toBeVisible();
  return hub;
}
/** No CSP report and no error of the page. A request that the test makes fail is no error of the page. */
const errors = (hub: Hub): string[] => hub.problems.console.filter((t) => !t.startsWith('Failed to load resource'));
const wide = (page: Page): Promise<number> => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

for (const [name, theme, width, height] of [['dark', 'dark', 1440, 900], ['light', 'light', 1440, 900], ['phone', 'dark', 390, 844]] as const) {
  test(`Today opens: ${name}`, async ({ page, openHub }) => {
    await page.emulateMedia({ colorScheme: theme });
    await page.setViewportSize({ width, height });
    const hub = await openDay(page, openHub);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    await expect(page.getByTestId('headline')).toHaveText('7 need you now');
    await expect(page.getByTestId('ask')).toContainText('Release “Search filters” to PROD');
    for (const [stage, count] of [['code', '1'], ['tests', '1'], ['review', '10'], ['merge', '3'], ['prod', '1'], ['done', '2']]) {
      await expect(page.getByTestId(`stage-${stage}`).locator('b')).toHaveText(count!);
    }
    // The robot comes after the first paint, and it takes no click from a button.
    await expect(page.locator('#pet canvas')).toBeVisible({ timeout: 20_000 });
    expect(await wide(page)).toBe(0);
    expect(hub.problems.console).toEqual([]);
  });
}

test('the keys choose an item, open it and come back', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  const chosen = page.locator('.it[aria-current=true]');
  await page.keyboard.press('j');
  await expect(chosen).toContainText('demo-session-api');
  await page.keyboard.press('k');
  await expect(chosen).toContainText('Search filters');
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/#\/item\//);
  await expect(page.locator('main.pg-item')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page).toHaveURL(/#\/today$/);
  await expect(page.locator('main.pg-today')).toBeVisible();
  await page.keyboard.press('p');
  await expect(page).toHaveURL(/#\/plans$/);
  expect(errors(hub)).toEqual([]);
});

test('Enter on another item chooses it, and does not open the one that was chosen before', async ({ page, openHub }) => {
  await openDay(page, openHub);
  const second = page.getByTestId('wait-item').nth(1);
  await second.focus();
  await page.keyboard.press('Enter');
  await expect(second).toHaveAttribute('aria-current', 'true');
  await expect(page.locator('main.pg-today')).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/#\/item\/waiting/);
});

test('the first effect plays to its end, and nothing in the effects breaks the CSP', async ({ page, openHub }) => {
  await page.addInitScript(() => {
    const w = window as unknown as { made: number; cut: number };
    [w.made, w.cut] = [0, 0];
    const { animate } = Element.prototype;
    Element.prototype.animate = function (...a) {
      const x = animate.apply(this, a);
      if (this.closest('.floor')) {
        w.made += 1;
        const cancel = x.cancel.bind(x);
        const t0 = Date.now();
        x.cancel = () => { if (Date.now() - t0 < 500) w.cut += 1; cancel(); };
      }
      return x;
    };
  });
  const hub = await openDay(page, openHub);
  await page.waitForTimeout(700);
  expect(await page.evaluate(() => { const w = window as unknown as { made: number; cut: number }; return [w.made > 0, w.cut]; })).toEqual([true, 0]);
  // The page may set style.cssText from a script: the CSP forbids only the attribute in HTML.
  expect(await page.evaluate(() => {
    const e = document.body.appendChild(document.createElement('i'));
    e.style.cssText = 'position:fixed';
    return getComputedStyle(e).position;
  })).toBe('fixed');
  expect(errors(hub)).toEqual([]);
  // The control: the attribute is refused, so this test sees a CSP report when there is one.
  await page.evaluate(() => document.body.setAttribute('style', 'color:red'));
  await expect.poll(() => errors(hub).length).toBe(1);
});

test('the robot stays sharp while it moves on a slow page', async ({ page, openHub }) => {
  await openDay(page, openHub);
  await expect(page.locator('#pet canvas')).toBeVisible({ timeout: 20_000 });
  const least = await page.evaluate(async () => {
    const canvas = document.querySelector<HTMLCanvasElement>('#pet canvas')!;
    let small = 1;
    for (let i = 0; i < 40; i++) {
      const until = performance.now() + 45;
      while (performance.now() < until);
      // The antennae follow the pointer, so each frame has something to draw.
      const box = canvas.getBoundingClientRect();
      dispatchEvent(new PointerEvent('pointermove', { clientX: box.x + (i % 2) * box.width, clientY: box.y }));
      await new Promise(requestAnimationFrame);
      small = Math.min(small, canvas.width / canvas.clientWidth);
    }
    return small;
  });
  expect(least).toBeGreaterThan(0.95);
});

test('the robot engine ends its changes and takes its listeners away', async ({ page, openHub }) => {
  await openDay(page, openHub);
  await expect(page.locator('#pet canvas')).toBeVisible({ timeout: 20_000 });
  const result = await page.evaluate(async () => {
    let open = 0;
    const { addEventListener: add, removeEventListener: remove } = document;
    document.addEventListener = function (this: Document, ...a: Parameters<typeof add>) { if (a[0] === 'visibilitychange') open += 1; add.apply(this, a); } as typeof add;
    document.removeEventListener = function (this: Document, ...a: Parameters<typeof remove>) { if (a[0] === 'visibilitychange') open -= 1; remove.apply(this, a); } as typeof remove;
    const host = document.body.appendChild(document.createElement('div'));
    host.style.cssText = 'position:fixed;left:0;top:0;width:90px;height:80px';
    interface Engine { mode: string; setMode(m: string): Promise<void>; setCalm(on: boolean): void; destroy(): void }
    const engine = (window as unknown as { Caddis: { mount(h: Element, o: object): Engine } }).Caddis.mount(host, { mode: 'case' });
    await new Promise((r) => setTimeout(r, 200));
    const change = engine.setMode('flight').then(() => 'ended');
    engine.setCalm(true);
    const end = await Promise.race([change, new Promise((r) => setTimeout(() => r('never'), 1000))]);
    const { mode } = engine;
    engine.destroy();
    return { end, mode, open };
  });
  expect(result).toEqual({ end: 'ended', mode: 'flight', open: 0 });
});

test('"Back to now" takes a click', async ({ page, openHub }) => {
  await openDay(page, openHub);
  expect(await page.evaluate(() => {
    document.querySelector('.pipe')!.insertAdjacentHTML('beforeend', '<div class="clock"><button class="lk">Back to now</button></div>');
    return getComputedStyle(document.querySelector('.clock button')!).pointerEvents;
  })).toBe('auto');
});

test('a check with no commit never leads to the second question', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  hub.reply(() => ({ status: 202, body: { schema: 1, request: { id: 'r1', created_at: '2026-10-24T10:51:00Z' } } }));
  await page.getByTestId('answer-1').click();
  await expect(page.getByTestId('ask')).toContainText('did not say which commit goes live');
  await expect(page.getByTestId('prod-confirm')).toHaveCount(0);
  await expect(page.getByTestId('answer-1')).toBeEnabled();
  expect(errors(hub)).toEqual([]);
});

test('a stage opens as a list, and the board shows the same cards', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  await page.getByTestId('stage-review').click();
  const drawer = page.getByTestId('drawer');
  await expect(drawer.locator('li')).toHaveCount(10);
  await expect(drawer).toContainText('Red: test-windows');
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await page.getByRole('button', { name: 'Show as board' }).first().click();
  await expect(page.getByTestId('board')).toContainText('Retry flaky upload');
  await expect(page.getByTestId('pipeline')).toHaveCount(0);
  expect(errors(hub)).toEqual([]);
});

test('a release needs two answers, and is done only after the server said so', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  let accept = (): void => {};
  await page.route('**/api/actions', async (route) => {
    if (route.request().postDataJSON().action === 'approve_prod') await new Promise<void>((r) => { accept = r; });
    await route.continue();
  });
  hub.reply((body) => ({ status: 202, body: { schema: 1, request: { id: 'r1', created_at: '2026-10-24T10:51:00Z', ...(body.action === 'check_prod' ? { release: RELEASE } : {}) } } }));
  const release = page.getByTestId('pipeline').locator('[data-card="prod:acme/shop:501"]');

  await page.keyboard.press('1');
  await expect(page.getByTestId('prod-confirm')).toContainText('db/014_filters.sql');
  await expect(page.getByRole('button', { name: 'Go back' })).toBeFocused();
  // The key of the first answer never confirms.
  await page.keyboard.press('1');
  expect(hub.posted.map((b) => b.action)).toEqual(['check_prod']);

  await page.waitForTimeout(450);
  await page.getByTestId('prod-yes').click();
  await expect(page.getByTestId('prod-yes')).toHaveText('Sending to GitHub…');
  await expect(release).toHaveAttribute('aria-label', /Waits for you/);
  await expect(page.getByTestId('stage-done').locator('b')).toHaveText('2');
  accept();
  // The card goes there in plates.
  await expect(page.locator('#fx .fx-plate').first()).toBeAttached();
  await expect(release).toHaveAttribute('aria-label', /Done/);
  await expect(page.locator('#toast')).toContainText('Release approved');
  await expect(page.getByTestId('headline')).toHaveText('6 need you now');
  expect(hub.posted).toEqual([
    { repo: 'acme/shop', run_id: 501, action: 'check_prod' },
    { repo: 'acme/shop', run_id: 501, action: 'approve_prod', head_sha: SAMPLE_SHA },
  ]);
  expect(errors(hub)).toEqual([]);
});

test('a refused release stays where it is and shows the reason', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  hub.reply(() => ({ status: 409, body: { schema: 1, error: 'refused', reason: 'A newer run is on main.' } }));
  await page.getByTestId('answer-1').click();
  await expect(page.getByTestId('ask')).toContainText('A newer run is on main.');
  await expect(page.getByTestId('prod-confirm')).toHaveCount(0);
  await expect(page.getByTestId('stage-prod').locator('b')).toHaveText('1');
  expect(errors(hub)).toEqual([]);
});

test('the page is honest when GitHub or the hub does not answer', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub, (s) => {
    s.sources.github = { ok: false, last_ok_at: '2026-10-24T09:00:00Z', last_error: 'no network', stale: true };
  });
  await expect(page.locator('.gaps')).toContainText('Not everything could be read: GitHub');
  await page.route('**/api/state', (route) => route.abort());
  await page.clock.fastForward(60_000);
  await expect(page.locator('.gaps')).toContainText('The hub does not answer.');
  await expect(page.getByTestId('headline')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'The hub does not answer' })).toBeVisible();
  expect(errors(hub)).toEqual([]);
});

test('the effects menu opens below its button, and the choice stays after a reload', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub);
  const button = page.locator('.fxb');
  await button.click();
  const [a, b] = [(await button.boundingBox())!, (await page.locator('#fxm').boundingBox())!];
  expect(b.y).toBeGreaterThanOrEqual(a.y + a.height - 1);
  expect(b.x + b.width).toBeLessThanOrEqual(1440);
  await page.getByRole('group', { name: 'Effects' }).getByRole('button', { name: 'Off' }).click();
  await page.getByRole('button', { name: 'Hide', exact: true }).click();
  await expect(page.locator('#pet canvas')).toHaveCount(0);
  await page.reload();
  await expect(button).toHaveAttribute('aria-label', /off/);
  await expect(page.locator('#pet canvas')).toHaveCount(0);
  expect(errors(hub)).toEqual([]);
});

test('a note is written and found with Ctrl K, Learn opens, and Replay runs', async ({ page, openHub }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const hub = await openDay(page, openHub);
  const nav = page.getByRole('navigation', { name: 'Pages' }).first();
  await nav.getByRole('link', { name: 'Notes' }).click();
  await page.getByRole('textbox', { name: 'New note' }).fill('Count the stock before the sale');
  await page.getByRole('button', { name: 'Save note' }).click();
  await expect(page.getByTestId('note')).toContainText('Count the stock');
  await nav.getByRole('link', { name: 'Today' }).click();
  await page.keyboard.press('Control+k');
  await page.getByRole('combobox', { name: 'Search' }).fill('stock before');
  await expect(page.getByRole('option').first()).toContainText('Count the stock');
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/#\/notes\//);
  await nav.getByRole('link', { name: 'Learn' }).click();
  await expect(page.locator('main.pg-learn')).toBeVisible();
  await nav.getByRole('link', { name: 'Today' }).click();
  await page.getByRole('button', { name: 'Replay today' }).click();
  await page.getByRole('button', { name: 'Pause' }).click();
  // The past stays. On a wide screen its time stands beside the time line, so it covers no card.
  await expect(page.locator('.time .evt')).toContainText('not now');
  await expect(page.locator('.clock')).toBeHidden();
  await page.getByRole('button', { name: 'Back to now' }).filter({ visible: true }).click();
  await expect(page.locator('.time .evt')).toContainText('now.');
  expect(errors(hub)).toEqual([]);
});

/** The sample day, with a question and a pull request that nobody touched for weeks. */
const withOld = (s: State): void => {
  s.inbox.items[1].since = '2026-09-01T09:00:00Z';
  s.inbox.items[2].title = '#213 docs(plan): search filters';
};

test('an older item is put away in this hub, comes back with Undo, and can be shown again', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub, withOld);
  await expect(page.getByTestId('headline')).toHaveText('5 need you now');
  const older = page.getByTestId('older-item');
  await expect(older).toHaveCount(0);
  await page.getByRole('button', { name: 'Older, maybe finished (2)' }).click();
  await expect(older).toHaveCount(2);
  const put = page.getByRole('button', { name: /^Not needed any more: Which currency/ });
  await put.click();
  await expect(page.locator('#toast')).toContainText('Hidden here only. Nothing is deleted.');
  await expect(older).toHaveCount(1);
  await page.locator('#toast').getByRole('button', { name: 'Undo' }).click();
  await expect(older).toHaveCount(2);
  await put.click();
  // The server keeps it.
  await page.reload();
  await page.getByRole('link', { name: 'Hidden (1)' }).click();
  await expect(page.getByTestId('drawer')).toContainText('Which currency');
  await page.getByRole('button', { name: /^Show again/ }).click();
  await expect(page.getByTestId('drawer').locator('li')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: 'Older, maybe finished (2)' })).toBeVisible();
  await expect(page.getByTestId('headline')).toHaveText('5 need you now');
  expect(errors(hub)).toEqual([]);
});

test('the item page of an older item has the same button, and the question can be copied', async ({ page, openHub, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await openDay(page, openHub, withOld);
  await page.getByRole('button', { name: /^Older/ }).click();
  await page.getByTestId('older-item').first().click();
  await page.keyboard.press('Enter');
  const sheet = page.getByTestId('sheet');
  // The page opens in plates, which are copies.
  await expect(sheet).toHaveCount(1);
  await expect(sheet).toContainText('Older, maybe finished');
  await expect(sheet).toContainText('Answer this in a chat.');
  await page.getByRole('button', { name: /^Copy the question/ }).click();
  await expect(page.locator('#toast')).toContainText('Paste it in a chat');
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain('ask me with the question tool');
  await sheet.getByRole('button', { name: /^Not needed any more/ }).click();
  await expect(sheet).toContainText('Hidden here only');
  await sheet.getByRole('button', { name: /^Show again/ }).click();
  await expect(sheet).toContainText('Older, maybe finished');
});

for (const [name, width, height] of [['phone', 390, 844], ['tablet', 834, 1112]] as const) {
  test(`${name}: what needs you, then who works, then the lanes`, async ({ page, openHub }) => {
    await page.setViewportSize({ width, height });
    await openDay(page, openHub, withOld);
    const working = page.getByTestId('working');
    await expect(working).toContainText('demo-session-web');
    await expect(working).toContainText('2 chats are idle: demo-session-peer, demo-session-new');
    const top = async (l: ReturnType<Page['locator']>): Promise<number> => (await l.boundingBox())!.y;
    const order = [await top(page.getByTestId('ask')), await top(working), await top(page.getByTestId('pipeline'))];
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(await wide(page)).toBe(0);
  });
}

test('nothing waits', async ({ page, openHub }) => {
  const hub = await openDay(page, openHub, (s) => {
    s.inbox.items = [];
    s.sessions = [];
    s.repos = [];
  });
  await expect(page.getByTestId('headline')).toHaveText('Nothing needs you now');
  await expect(page.locator('.allclear')).toContainText('Nothing needs you now.');
  expect(errors(hub)).toEqual([]);
});

test.describe('on a touch screen', () => {
  test.use({ hasTouch: true });
  test('the Undo button of the message is at least 44 px high', async ({ page, openHub }) => {
    await openDay(page, openHub, withOld);
    await page.getByRole('button', { name: /^Older/ }).click();
    await page.getByRole('button', { name: /^Not needed any more: Which currency/ }).click();
    const undo = page.locator('#toast').getByRole('button', { name: 'Undo' });
    expect((await undo.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  });
});

test('Notify me: a release that comes while the tab is in the background gives a notice', async ({ page, openHub }) => {
  await page.addInitScript(() => {
    const shown: string[] = [];
    Object.assign(window, {
      shown,
      Notification: class {
        static permission = 'granted';
        static requestPermission(): Promise<string> { return Promise.resolve('granted'); }
        close(): void {}
        constructor(title: string, o: { body: string }) { shown.push(`${title} | ${o.body}`); }
      },
    });
  });
  const shown = (): Promise<string[]> => page.evaluate(() => (window as unknown as { shown: string[] }).shown);
  let release: unknown;
  const hub = await openDay(page, openHub, (s) => { release = s.inbox.items.shift(); });
  await page.getByTestId('notices').click();
  await expect(page.getByTestId('notices')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#toast')).toContainText('Notices are on');
  expect(await shown()).toHaveLength(1);
  await page.evaluate(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  hub.update((s) => { s.inbox.items.unshift(release); });
  await page.clock.runFor(11_000);
  await expect.poll(async () => (await shown()).at(-1)).toBe('PROD release: shop | Release “Search filters” to PROD');
  expect(errors(hub)).toEqual([]);
});

for (const width of [360, 834, 1024, 1250, 1440]) {
  test(`the top bar with "Notify me" fits: ${width}`, async ({ page, openHub }) => {
    await page.setViewportSize({ width, height: 900 });
    await openDay(page, openHub);
    // On a narrow screen the switch is in the menu.
    await expect(page.getByTestId('notices')).toBeVisible({ visible: width > 1000 });
    await page.locator('.fxb').click();
    await expect(page.getByRole('group', { name: 'Notices' })).toBeVisible();
    expect(await wide(page)).toBe(0);
    const [bar, last] = await page.evaluate(() => [document.querySelector('#top')!.getBoundingClientRect().height, Math.max(...[...document.querySelectorAll('#top .tb')].map((b) => b.getBoundingClientRect().height))]);
    expect(last).toBeLessThanOrEqual(bar!);
    await page.screenshot({ path: `test-results/notify-${width}.png`, clip: { x: 0, y: 0, width, height: 330 } });
  });
}
