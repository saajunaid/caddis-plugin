import type { Page } from '@playwright/test';
import { cspViolations, expect, test } from './fixtures';

/** Sign in, the security headers, the tokens and the old addresses, on the page that `/` serves. */
const wide = (page: Page): Promise<number> => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

test.describe('sign in and render', () => {
  test('the page renders with data, no CSP violation, no console error, and no token in the address', async ({ page, openHub }) => {
    const { problems } = await openHub('full');
    await expect(page.getByTestId('wait-item').first()).toBeVisible();
    await expect(page).toHaveTitle(/^\(\d+\) caddis hub$/);
    expect(page.url()).not.toContain('tab=');
    expect(await cspViolations(page)).toEqual([]);
    expect(problems.console).toEqual([]);
  });

  test('the security headers come with the page, and the fonts load from self', async ({ page, openHub }) => {
    await openHub('full');
    const headers = await page.evaluate(async () => Object.fromEntries((await fetch('/')).headers));
    expect(headers['content-security-policy']).toContain("default-src 'self'");
    expect(headers['x-content-type-options']).toBe('nosniff');
    expect(headers['cache-control']).toBe('no-store');
    const fonts = await page.evaluate(async () => {
      await document.fonts.ready;
      return [...document.fonts].filter((f) => f.status === 'loaded').length;
    });
    expect(fonts).toBeGreaterThan(0);
  });

  test('the state needs the cookie and the token of the tab', async ({ page, openHub }) => {
    await openHub('full');
    expect(await page.evaluate(async () => (await fetch('/api/state')).status)).toBe(401);
    const token = await page.evaluate(() => window.localStorage.getItem('caddis-hub-tab'));
    expect(token).toBeTruthy();
    await page.context().clearCookies();
    expect(await page.evaluate(async (t) => (await fetch('/api/state', { headers: { 'X-Caddis-Hub-Tab': t! } })).status, token)).toBe(401);
  });

  test('without a session the page asks for sign in and shows no data', async ({ page, openHub }) => {
    await openHub('full');
    await page.context().clearCookies();
    await page.reload();
    await expect(page.getByRole('heading', { name: 'You are signed out' })).toBeVisible();
    await expect(page.locator('main')).toContainText('caddis hub open');
    await expect(page.getByTestId('wait-item')).toHaveCount(0);
  });

  test('a tab from before a hub restart says so, shows no data and does not reload', async ({ page, openHub }) => {
    const hub = await openHub('full');
    let loads = 0;
    page.on('framenavigated', () => (loads += 1));
    await hub.restart();
    await page.clock.fastForward(11_000);
    await expect(page.locator('main')).toContainText('The hub was restarted, so this address is old. Run caddis hub open to sign in.');
    await expect(page.getByTestId('wait-item')).toHaveCount(0);
    for (let i = 0; i < 5; i++) await page.clock.fastForward(11_000);
    expect(loads).toBe(0);
    // A manual reload gets the hub's own text, not the page.
    expect((await page.reload())?.status()).toBe(403);
    await expect(page.locator('body')).toContainText('Run caddis hub open');
  });
});

test.describe('old addresses', () => {
  test('/next goes to / and keeps the hash and the sign-in', async ({ page, openHub }) => {
    await openHub('full');
    await page.goto(new URL('/next#/plans', page.url()).href);
    await expect(page.locator('main.pg-plans')).toBeVisible();
    expect(new URL(page.url()).pathname).toBe('/');
    expect(new URL(page.url()).hash).toBe('#/plans');
  });

  for (const [old, main] of [['#/inbox', 'today'], ['#/overview', 'today'], ['#/repo/acme__shop/roadmap/launch', 'plans'], ['#/guide', 'learn'], ['#/benchmarks', 'today']] as const) {
    test(`${old} opens a page with content`, async ({ page, openHub }) => {
      const { problems } = await openHub('full', undefined, old);
      await expect(page.locator(`main.pg-${main}`)).toBeVisible();
      await expect(page.locator('main h1, main h2').first()).toBeVisible();
      expect(problems.console).toEqual([]);
    });
  }
});

test.describe('keyboard and width', () => {
  test('Tab reaches every page entry of the top line with a visible focus ring', async ({ page, openHub }) => {
    await openHub('full');
    const links = page.locator('#top nav a');
    const want = await links.count();
    expect(want).toBe(4);
    const seen = new Set<string>();
    for (let i = 0; i < 20 && seen.size < want; i++) {
      await page.keyboard.press('Tab');
      const info = await page.evaluate(() => {
        const el = document.activeElement as HTMLElement | null;
        if (!el?.matches('#top nav a')) return null;
        return { href: el.getAttribute('href')!, ring: getComputedStyle(el).outlineStyle !== 'none' };
      });
      if (!info) continue;
      expect(info.ring, `no focus ring on ${info.href}`).toBe(true);
      seen.add(info.href);
    }
    expect(seen.size).toBe(want);
  });

  for (const [name, fixture] of [['full', 'full'], ['empty', 'empty'], ['degraded', 'degraded']] as const) {
    test(`360 px, ${name}: every page fits`, async ({ page, openHub }) => {
      await page.setViewportSize({ width: 360, height: 740 });
      await openHub(fixture);
      for (const to of ['today', 'plans', 'notes', 'learn']) {
        await page.evaluate((h) => { window.location.hash = h; }, `#/${to}`);
        await expect(page.locator(`main.pg-${to}`)).toBeVisible();
        expect(await wide(page), to).toBeLessThanOrEqual(0);
      }
    });
  }
});
