// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Inbox } from '../../ui/src/inbox/Inbox';
import { useInbox } from '../../ui/src/inbox/useInbox';
import type { HubState } from '../../ui/src/types';
import { ProdApproval } from '../../ui/src/actions/ProdApproval';
import { postAction } from '../../ui/src/api';

vi.mock('../../ui/src/api', () => ({ postAction: vi.fn() }));
const post = vi.mocked(postAction);
const SHA = 'a'.repeat(40);
const release = { run_id: 7, head_sha: SHA, facts: ['feat: x', 'UAT: passed'], commits: ['c1 commit', 'and 2 more'] };
const checked = { ok: true, request: { id: 'prod-7', created_at: '', release } } as never;

beforeEach(() => {
  post.mockReset();
  render(createElement(ProdApproval, { repo: 'acme/shop', runId: 7 }));
});
afterEach(cleanup);

describe('ProdApproval', () => {
  it('asks a second time, and the second click repeats the run id and head SHA', async () => {
    post.mockResolvedValueOnce(checked);
    fireEvent.click(screen.getByTestId('prod-approve'));
    const box = await screen.findByTestId('prod-confirm');
    expect(post.mock.calls).toEqual([[{ action: 'check_prod', repo: 'acme/shop', run_id: 7 }]]);
    expect(box.textContent).toContain('UAT: passed');
    expect(box.textContent).toContain('and 2 more');
    expect(box.querySelector('a')!.getAttribute('href')).toBe('https://github.com/acme/shop/actions/runs/7');
    expect(document.activeElement!.textContent).toBe('Cancel');
    post.mockResolvedValueOnce({ ok: true, request: { id: 'prod-7', created_at: '' } });
    fireEvent.click(screen.getByTestId('prod-yes'));
    expect(post.mock.calls[1]).toEqual([{ action: 'approve_prod', repo: 'acme/shop', run_id: 7, head_sha: SHA }]);
    await waitFor(() => expect(screen.getByTestId('prod-note').textContent).toContain('Approved.'));
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('Cancel sends nothing more', async () => {
    post.mockResolvedValueOnce(checked);
    fireEvent.click(screen.getByTestId('prod-approve'));
    fireEvent.click(await screen.findByText('Cancel'));
    expect(screen.queryByTestId('prod-confirm')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('a refusal shows the reason of the hub', async () => {
    post.mockResolvedValueOnce({ ok: false, status: 409, error: 'refused', reason: 'Not approved: run 8 is newer.' });
    fireEvent.click(screen.getByTestId('prod-approve'));
    await waitFor(() => expect(screen.getByTestId('prod-note').textContent).toBe('Not approved: run 8 is newer.'));
    expect(screen.queryByTestId('prod-confirm')).toBeNull();
  });
});

it('another PROD item starts fresh: no note or facts of the first one', async () => {
  cleanup();
  localStorage.clear();
  const item = (n: number) => ({ id: `prod:acme/shop:${n}`, kind: 'prod', repo: 'acme/shop', title: `release ${n}`, why: null, recommendation: null, answers: [], url: null, since: null, run_id: n });
  const ok = { ok: true, last_ok_at: null, last_error: null, stale: false };
  const state = {
    schema: 1, generated_at: '2026-12-25T10:00:00Z', repos: [], sessions: [], sources: { collector: ok, agents: ok, github: ok, coordinator: ok },
    inbox: { items: [item(7), item(8)], errors: [] },
  } as unknown as HubState;
  const now = Date.parse(state.generated_at);
  const Page = () => createElement(Inbox, { state, nowMs: now, api: useInbox(state, now), act: { local: {}, run: () => undefined } });
  render(createElement(Page));
  post.mockResolvedValueOnce(checked);
  fireEvent.click(screen.getByTestId('prod-approve'));
  await screen.findByTestId('prod-confirm');
  fireEvent.click(screen.getAllByTestId('inbox-item')[1]!);
  expect(screen.queryByTestId('prod-confirm')).toBeNull();
  expect(screen.getByTestId('prod-approve')).toBeTruthy();
});
