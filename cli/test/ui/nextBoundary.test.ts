// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react';
import { createElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubProvider } from '../../ui/src/next/hub';
import { Shell } from '../../ui/src/next/Shell';
import { sampleState } from './nextSample';

const current = vi.hoisted(() => {
  window.matchMedia = ((query: string) => ({ matches: true, media: query, addEventListener: () => undefined, removeEventListener: () => undefined })) as never;
  window.ResizeObserver = class { observe(): void {} unobserve(): void {} disconnect(): void {} };
  window.scrollTo = () => undefined;
  return { state: null as unknown };
});
vi.mock('../../ui/src/useHubState', () => ({ useHubState: () => ({ state: current.state, error: null, loading: false, refresh: () => undefined }) }));
vi.mock('../../ui/src/next/robot/pet.js', () => ({ PET: { update: vi.fn(), show: vi.fn(), place: vi.fn(), theme: vi.fn(), calm: vi.fn(), happy: vi.fn(), fly: vi.fn(), arm: vi.fn(), disarm: vi.fn() } }));
vi.mock('../../ui/src/next/learn/LearnPage', () => ({
  default: () => {
    throw new Error('a page that breaks');
  },
}));

afterEach(cleanup);

describe('a page that breaks', () => {
  it('keeps the top line and the navigation, says so, and works again at another address', async () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    current.state = sampleState();
    window.location.hash = '#/learn';
    render(createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(Shell) }));
    expect((await screen.findByRole('alert')).textContent).toContain('This page stopped with an error');
    expect(screen.getByRole('button', { name: 'Load again' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open the present hub' }).getAttribute('href')).toBe('/');
    expect(screen.getAllByRole('navigation', { name: 'Pages' }).length).toBeGreaterThan(0);
    await act(async () => {
      window.location.hash = '#/plans';
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    });
    expect(await screen.findByRole('heading', { level: 1, name: /open plan/ })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    quiet.mockRestore();
  });
});

describe('the shell', () => {
  it('goes to the top of the page also on the way back to Today', async () => {
    current.state = sampleState();
    window.location.hash = '#/plans';
    render(createElement(HubProvider, { fallback: () => createElement('p'), children: createElement(Shell) }));
    await screen.findByRole('heading', { level: 1, name: /open plan/ });
    const scrolled = vi.spyOn(window, 'scrollTo');
    await act(async () => {
      window.location.hash = '#/today';
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    });
    expect(scrolled).toHaveBeenCalledWith(0, 0);
    scrolled.mockRestore();
  });
});
