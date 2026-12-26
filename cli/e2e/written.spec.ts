import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { sampleState } from '../test/ui/nextSample';
import { expect, test } from './fixtures';

const { guide } = JSON.parse(readFileSync(new URL('../test/fixtures/hub-state/guide.json', import.meta.url), 'utf8')) as { guide: unknown };

/** The written guides of a repo in Learn of the new hub. All text here is invented. */
let repo: string;
test.beforeAll(() => {
  repo = path.join(mkdtempSync(path.join(tmpdir(), 'caddis-e2e-guides-')), 'shop');
  const folder = path.join(repo, 'docs', 'guide');
  mkdirSync(folder, { recursive: true });
  const long = 'a-very-long-command-name --with-a-long-option --and-one-more-long-option --and-the-last-one';
  writeFileSync(path.join(folder, 'setup.md'), [
    '# Set up the shop', '', 'Read [Sell](sell.md) after this.', '', '## Parts', '', '| Part | Command | What it does | When |', '| --- | --- | --- | --- |',
    `| Till | \`${long}\` | It counts the money of the day | Each evening |`, '', '## Code', '', '```sh', `${long} ${long}`, '```', '',
    ...Array.from({ length: 30 }, (_, i) => `Line ${i + 1} of the text.\n`), '## The end', '', 'Done.',
  ].join('\n'));
  writeFileSync(path.join(folder, 'sell.md'), '# Sell\n\nSell the goods.');
});
test.afterAll(() => rmSync(path.dirname(repo), { recursive: true, force: true }));

for (const [name, theme, width, height] of [['light', 'light', 1440, 900], ['dark', 'dark', 1440, 900], ['phone light', 'light', 390, 844], ['phone dark', 'dark', 390, 844]] as const) {
  test(`a written guide opens and does not scroll the page sideways: ${name}`, async ({ page, openHub }) => {
    await page.emulateMedia({ colorScheme: theme });
    await page.setViewportSize({ width, height });
    const hub = await openHub('full', (s) => {
      for (const k of Object.keys(s)) delete s[k];
      Object.assign(s, sampleState(), { guide });
    }, '', undefined, [repo]);
    await page.goto(new URL('/next#/learn', page.url()).href);
    await page.getByRole('link', { name: 'Set up the shop' }).click();
    const sheet = page.getByTestId('written');
    await expect(sheet.getByRole('table')).toBeVisible();
    await expect(page).toHaveURL(/#\/learn\/doc:shop:setup$/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(0);
    // The wide code block scrolls in its own box.
    expect(await sheet.locator('pre').evaluate((e) => e.scrollWidth > e.clientWidth)).toBe(true);
    if (width > 1000) {
      await page.getByRole('button', { name: 'The end' }).click();
      await expect(sheet.getByRole('heading', { name: 'The end' })).toBeInViewport();
    }
    await sheet.getByRole('link', { name: 'Sell' }).click();
    await expect(sheet).toContainText('Sell the goods.');
    await page.keyboard.press('k');
    await expect(page).toHaveURL(/#\/learn\/map$/);
    await page.keyboard.press('Control+k');
    await page.getByRole('combobox', { name: 'Search' }).fill('set up the shop');
    await expect(page.getByRole('option').first()).toContainText('Set up the shop');
    await page.keyboard.press('Enter');
    await expect(sheet.getByRole('table')).toBeVisible();
    expect(hub.problems.console).toEqual([]);
  });
}
