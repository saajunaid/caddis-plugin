import path from 'node:path';
import type { Page } from '@playwright/test';
import { cspViolations, expect, test, type Hub, type State } from './fixtures';

/** The Inbox page with the list from all repos and the PROD button. The hub's action route is a fake: nothing is approved. */
const SHA = 'a1b2c3d4'.repeat(5);
const PROD = {
  id: 'prod:acme/shop:4711', kind: 'prod', repo: 'acme/shop', title: 'feat(basket): save the basket for 30 days (#214)',
  why: 'waits only at approve_prod, newest run on main, earlier jobs green', recommendation: null, answers: ['Approve', 'Not now'],
  url: 'https://github.com/acme/shop/actions/runs/4711', since: '2026-10-24T10:20:00Z', run_id: 4711, head_sha: SHA, uat: 'passed',
};
const QUESTION = {
  ...PROD, id: 'question:acme/tools:q.md:3', kind: 'question', repo: 'acme/tools', title: 'Keep the old report page, or remove it?',
  why: 'parked in .caddis/parking-lot/reports-owner-questions.md item 3', recommendation: 'Remove it', answers: ['Remove it', 'Keep it'], url: null, run_id: null, head_sha: null, uat: null,
};
const ERROR = { source: 'PROD runs', repo: 'acme/docs', message: 'could not check: PROD runs: HTTP 502' };
const RELEASE = {
  run_id: 4711, head_sha: SHA, facts: [`Title: ${PROD.title}`, 'UAT: passed', 'Checks: 7 passed, 1 skipped (ci / deploy_dev)', 'Database change: db/migrations/014_basket_days.sql'],
  commits: ['a1b2c3d4 feat(basket): save the basket for 30 days (#214)', '9f8e7d6c fix(basket): round the total once (#213)'],
};
const fill = (items: object[], errors: object[] = []) => (s: State): void => {
  s.inbox = { items, errors };
};
const allow = (hub: Hub): void =>
  hub.reply((b) => ({ status: 202, body: { schema: 1, request: { id: 'prod-4711', created_at: '', ...(b.action === 'check_prod' ? { release: RELEASE } : {}) } } }));

/** With CADDIS_SHOTS set to a folder, each view is saved there. */
async function shot(page: Page, name: string): Promise<void> {
  const m = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }));
  expect(m.scroll).toBeLessThanOrEqual(m.client);
  if (process.env.CADDIS_SHOTS) await page.screenshot({ path: path.join(process.env.CADDIS_SHOTS, `${name}.png`), animations: 'disabled' });
}

for (const [size, viewport] of [['desktop', { width: 1360, height: 900 }], ['390', { width: 390, height: 844 }]] as const) {
  for (const theme of ['light', 'dark'] as const) {
    test.describe(`${size} ${theme}`, () => {
      test.use({ viewport });
      const tag = `${size}-${theme}`;
      test.beforeEach(async ({ page }) => {
        await page.addInitScript((t) => window.localStorage.setItem('caddis-hub-theme', t), theme);
      });

      test('a PROD release: first in the list, asks twice, then approves', async ({ page, openHub }) => {
        const hub = await openHub('full', fill([QUESTION, PROD]));
        allow(hub);
        const first = page.getByTestId('inbox-item').first();
        await expect(first).toContainText('PROD release');
        await first.click();
        await expect(page.getByTestId('inbox-detail')).toContainText(PROD.title);
        await shot(page, `prod-item-${tag}`);
        await page.getByTestId('prod-approve').click();
        await expect(page.getByTestId('prod-confirm')).toContainText('fix(basket): round the total once');
        await expect(page.getByTestId('prod-confirm')).toContainText('Commits since the last release to PROD');
        await expect(page.getByTestId('prod-confirm')).toContainText('Database change: db/migrations/014_basket_days.sql');
        await expect(page.getByTestId('prod-confirm').getByRole('link')).toHaveAttribute('href', PROD.url);
        await page.getByTestId('prod-yes').scrollIntoViewIfNeeded();
        await shot(page, `prod-confirm-${tag}`);
        expect(hub.posted).toEqual([{ action: 'check_prod', repo: 'acme/shop', run_id: 4711 }]);
        await page.getByTestId('prod-yes').click();
        await expect(page.getByTestId('prod-note')).toContainText('Approved.');
        expect(hub.posted[1]).toEqual({ action: 'approve_prod', repo: 'acme/shop', run_id: 4711, head_sha: SHA });
        expect(await cspViolations(page)).toEqual([]);
        expect(hub.problems.console).toEqual([]);
      });

      test('a refusal says why', async ({ page, openHub }) => {
        const hub = await openHub('full', fill([PROD]));
        hub.reply(() => ({ status: 409, body: { schema: 1, error: 'refused', reason: 'Not approved: run 4712 is newer; main moved to another commit.' } }));
        await page.getByTestId('inbox-item').first().click();
        await page.getByTestId('prod-approve').click();
        await expect(page.getByTestId('prod-note')).toHaveText('Not approved: run 4712 is newer; main moved to another commit.');
        await shot(page, `prod-refusal-${tag}`);
        const restarted = 'Not approved: the hub restarted after this page signed in. Run caddis hub open, then approve in the page it opens.';
        hub.reply(() => ({ status: 409, body: { schema: 1, error: 'refused', reason: restarted } }));
        await page.getByTestId('prod-approve').click();
        await expect(page.getByTestId('prod-note')).toHaveText(restarted);
        await shot(page, `prod-restarted-${tag}`);
      });

      test('a parked question shows its options', async ({ page, openHub }) => {
        await openHub('empty', fill([QUESTION]));
        await page.getByTestId('inbox-item').first().click();
        await expect(page.getByTestId('inbox-detail')).toContainText('Your options: Remove it / Keep it.');
        await shot(page, `question-${tag}`);
      });

      test('an empty inbox, and a source that could not be checked', async ({ page, openHub }) => {
        const hub = await openHub('no-coordinator', (s) => {
          fill([])(s);
          s.sessions = [];
          for (const r of s.repos) Object.assign(r, { relays: null, owner_items: [], github: { ...r.github, prs: [] }, roadmaps: null });
        });
        await expect(page.getByTestId('inbox-empty')).toContainText('Nothing needs you');
        await expect(page.getByText('Nothing needs you.', { exact: true })).toBeVisible();
        await shot(page, `empty-${tag}`);
        hub.update(fill([], [ERROR]));
        await page.clock.fastForward(11_000);
        await expect(page.getByTestId('inbox-unread')).toHaveText('acme/docs could not check: PROD runs: HTTP 502');
        await expect(page.getByTestId('inbox-empty')).not.toContainText('Nothing needs you');
        await expect(page.getByText('Not everything could be checked.', { exact: true })).toBeVisible();
        await shot(page, `not-checked-${tag}`);
      });
    });
  }
}
