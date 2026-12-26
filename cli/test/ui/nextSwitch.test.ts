// @vitest-environment jsdom
// The main page of the hub: old addresses, "Sync now" and the line about an old hub.
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubProvider } from '../../ui/src/next/hub';
import { guideAnchorHref, parseRoute } from '../../ui/src/next/route';
import { Shell } from '../../ui/src/next/Shell';
import { sampleState } from './nextSample';

const current = vi.hoisted(() => {
  window.matchMedia = ((query: string) => ({ matches: true, media: query, addEventListener: () => undefined, removeEventListener: () => undefined })) as never;
  window.ResizeObserver = class { observe(): void {} unobserve(): void {} disconnect(): void {} };
  window.scrollTo = () => undefined;
  return { state: null as unknown, refresh: (() => undefined) as () => void, sync: null as unknown as () => Promise<{ ok: boolean; error?: string }> };
});
vi.mock('../../ui/src/useHubState', () => ({ useHubState: () => ({ state: current.state, error: null, loading: false, refresh: current.refresh }) }));
vi.mock('../../ui/src/next/robot/pet.js', () => ({ PET: { update: vi.fn(), show: vi.fn(), place: vi.fn(), theme: vi.fn(), calm: vi.fn(), happy: vi.fn(), fly: vi.fn(), arm: vi.fn(), disarm: vi.fn() } }));
vi.mock('../../ui/src/api', async (load) => ({ ...(await load<typeof import('../../ui/src/api')>()), postSync: () => current.sync() }));

afterEach(cleanup);
beforeEach(() => {
  current.state = sampleState();
  current.refresh = vi.fn();
  window.location.hash = '#/today';
});

const shell = () => render(createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(Shell) }));

describe('an address of the old hub goes to the nearest page', () => {
  const to = (hash: string): string => {
    const r = parseRoute(hash);
    return [r.drawer ?? r.page, ...r.args].join(' ');
  };
  it.each([
    ['#/inbox', 'today'],
    ['#/inbox/waiting%3Ashop%3A1', 'item waiting:shop:1'],
    ['#/overview', 'today'],
    ['#/activity', 'changes'],
    ['#/benchmarks', 'today'],
    ['#/repo/acme__shop', 'plans'],
    ['#/repo/acme__shop/roadmap', 'plans'],
    ['#/repo/acme__shop/roadmap/launch', 'plans'],
    ['#/repo/acme__shop/sessions', 'today'],
    ['#/guide', 'learn at-a-glance'],
    ['#/guide/details', 'learn commands'],
    ['#/guide/details/g-command-prd', 'learn commands g-command-prd'],
    ['#/guide/details/g-agent-tester', 'learn agents g-agent-tester'],
    ['#/guide/details/g-skillcategory-data', 'learn skills g-skillcategory-data'],
    ['#/guide/details/g-hook-stop', 'learn hooks g-hook-stop-0'],
    ['#/guide/details/guide-runtimes', 'learn runtimes'],
    ['#/guide/details/guide-agents', 'learn agents'],
    ['#/guide/details/other', 'learn commands'],
    ['#/guide/wall', 'learn wall-poster'],
    ['#/guide/map', 'learn map'],
  ])('%s', (old, now) => expect(to(old)).toBe(now));

  it('gives the guide page of an anchor', () => {
    expect(guideAnchorHref('g-skill-sql')).toBe('#/learn/skills/g-skill-sql');
    expect(guideAnchorHref('g-skillCategory-frontend')).toBe('#/learn/skills/g-skillCategory-frontend');
  });
});

describe('Sync now', () => {
  it('asks the hub once, is busy until the answer, then reads the state again', async () => {
    let answer = (_: { ok: boolean }): void => undefined;
    const sync = vi.fn(() => new Promise<{ ok: boolean }>((r) => { answer = r; }));
    current.sync = sync;
    shell();
    const button = screen.getByTestId('sync-now');
    expect(button.textContent).toContain('Sync now');
    fireEvent.click(button);
    fireEvent.click(button);
    expect(sync).toHaveBeenCalledOnce();
    expect(button.getAttribute('aria-busy')).toBe('true');
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(button.textContent).toContain('Syncing…');
    await act(async () => answer({ ok: true }));
    expect(button.getAttribute('aria-busy')).toBe('false');
    expect(current.refresh).toHaveBeenCalled();
    expect(screen.queryByTestId('sync-error')).toBeNull();
  });

  it('says why a sync failed, and keeps the page', async () => {
    current.sync = () => Promise.resolve({ ok: false, error: 'The hub answered 500.' });
    shell();
    fireEvent.click(screen.getByTestId('sync-now'));
    await waitFor(() => expect(screen.getByTestId('sync-error').textContent).toBe('Sync failed: The hub answered 500. Showing the last data.'));
    expect(screen.getByTestId('headline')).toBeTruthy();
  });
});

describe('a hub that is older than its data', () => {
  it.each([['schema', { schema: 99 }], ['update_needed', { update_needed: true }]])('says so with the update command: %s', (_, more) => {
    Object.assign(current.state as object, more);
    shell();
    const line = screen.getByTestId('outdated');
    expect(line.textContent).toContain('This hub is older than its data. Update the hub:');
    expect(line.querySelector('code')!.textContent).toBe('npm i -g @caddis/cli@latest');
  });

  it('says nothing for data that it knows', () => {
    shell();
    expect(screen.queryByTestId('outdated')).toBeNull();
  });
});
