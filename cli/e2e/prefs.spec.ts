import { expect, test } from './fixtures';

// A hub start gives the page a new address, so the browser has no choices then. An empty storage is the same case.
test('the theme comes back from the hub when the browser has no choices', async ({ page, openHub }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  const hub = await openHub('full');
  const html = page.locator('html');
  await expect(html).toHaveAttribute('data-theme', 'dark');
  const saved = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/prefs' && r.request().method() === 'POST');
  await page.getByRole('button', { name: 'Change light and dark' }).click();
  expect((await saved).status()).toBe(200);
  await page.evaluate(() => {
    window.localStorage.removeItem('caddis-hub-theme');
    window.localStorage.removeItem('caddis-next-prefs');
  });
  await page.reload();
  await expect(page.getByTestId('headline')).toBeVisible();
  await expect(html).toHaveAttribute('data-theme', 'light');
  expect(hub.problems.console).toEqual([]);
});
