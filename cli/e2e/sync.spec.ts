import { cspViolations, expect, test } from './fixtures';

test('Sync now takes the keyboard, sends both tokens, is busy until the answer and then reads the state', async ({ page, openHub }) => {
  const hub = await openHub('full');
  let release!: () => void;
  hub.onSync(() => new Promise<void>((resolve) => (release = resolve)));
  const button = page.getByTestId('sync-now');
  await button.focus();
  expect(await button.evaluate((el) => getComputedStyle(el).outlineStyle)).not.toBe('none');
  const sync = page.waitForRequest((r) => new URL(r.url()).pathname === '/api/hub/sync' && r.method() === 'POST');
  await page.keyboard.press('Enter');
  const req = await sync;
  expect(req.headers()['x-csrf-token']).toBeTruthy();
  expect(req.headers()['x-caddis-hub-tab']).toBeTruthy();
  await expect(button).toBeDisabled();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button).toContainText('Syncing…');
  await expect.poll(() => hub.syncCount()).toBe(1);
  await button.click({ force: true });
  const stateAfter = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/state');
  release();
  await stateAfter;
  await expect(button).toBeEnabled();
  await expect(button).toContainText('Sync now');
  expect(hub.syncCount()).toBe(1);
  expect(await cspViolations(page)).toEqual([]);
  expect(hub.problems.console).toEqual([]);
});

test('a failed sync shows a notice and keeps the data on screen', async ({ page, openHub }) => {
  const hub = await openHub('full');
  hub.onSync(async () => {
    throw new Error('boom');
  });
  await page.getByTestId('sync-now').click();
  await expect(page.getByTestId('sync-error')).toContainText('Sync failed');
  await expect(page.getByTestId('wait-item').first()).toBeVisible();
  await expect(page.getByTestId('sync-now')).toBeEnabled();
});

for (const width of [360, 834, 1440]) {
  test(`the top line fits at ${width} px, also while it syncs`, async ({ page, openHub }) => {
    await page.setViewportSize({ width, height: 800 });
    const hub = await openHub('full');
    let release!: () => void;
    hub.onSync(() => new Promise<void>((resolve) => (release = resolve)));
    const button = page.getByRole('button', { name: 'Sync now' });
    await button.click();
    await expect(page.getByTestId('sync-now')).toBeDisabled();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    const box = (await page.getByTestId('sync-now').boundingBox())!;
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    // The button is busy before the hub has the request, and `release` is set by the request.
    await expect.poll(() => hub.syncCount()).toBe(1);
    release();
  });
}
