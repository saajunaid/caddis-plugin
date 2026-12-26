// @vitest-environment jsdom
import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const pet = vi.hoisted(() => ({ update: vi.fn(), show: vi.fn(), place: vi.fn(), theme: vi.fn(), calm: vi.fn(), happy: vi.fn(), onpress: null, onhide: null }));
const hub = vi.hoisted(() => ({ value: {} as Record<string, unknown> }));
vi.mock('../../ui/src/next/robot/pet.js', () => ({ PET: pet }));
vi.mock('../../ui/src/next/hub', () => ({ useHub: () => hub.value }));

const setPrefs = vi.fn();
const model = (waiting: number) => ({ counts: { waiting, running: 1 }, waiting: waiting > 0 ? [{ id: 'a' }] : [] });
const wait = (ms = 30): Promise<void> => act(() => new Promise<void>((r) => setTimeout(r, ms)));

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => {} }));
  vi.stubGlobal('ResizeObserver', class { observe(): void {} disconnect(): void {} });
  vi.stubGlobal('requestIdleCallback', (f: () => void) => setTimeout(f, 5));
  vi.clearAllMocks();
  hub.value = { model: model(2), prefs: { robot: true, effects: 'full' }, setPrefs, route: { page: 'today' }, offline: false, selected: null };
});
afterEach(cleanup);

async function mount() {
  const { useRobot } = await import('../../ui/src/next/robot/robot');
  return renderHook(() => useRobot('dark'));
}

describe('the robot on the page', () => {
  it('stays away when the owner hides it before it is loaded', async () => {
    const r = await mount();
    hub.value = { ...hub.value, prefs: { robot: false, effects: 'full' } };
    r.rerender();
    await wait();
    expect(pet.update).not.toHaveBeenCalled();
    expect(pet.show).not.toHaveBeenCalledWith(true);
  });

  it('does no work on a render with the same data, and hops when an item is answered', async () => {
    const r = await mount();
    await wait();
    expect([pet.show.mock.calls.length, pet.update.mock.calls.length]).toEqual([1, 1]);
    r.rerender();
    await wait();
    expect([pet.show.mock.calls.length, pet.update.mock.calls.length]).toEqual([1, 1]);
    hub.value = { ...hub.value, model: model(1) };
    r.rerender();
    await wait();
    expect(pet.happy).toHaveBeenCalledTimes(1);
    expect(pet.show).toHaveBeenCalledTimes(1);
  });

  it('goes away with the shell', async () => {
    const r = await mount();
    await wait();
    r.unmount();
    expect(pet.show).toHaveBeenLastCalledWith(false);
  });
});

describe('the effects mode', () => {
  it('ends a running effect only when the mode really changes', async () => {
    const { FX } = await import('../../ui/src/next/fx/fx.js');
    const cancel = vi.fn();
    Element.prototype.animate = (() => ({ cancel })) as unknown as typeof Element.prototype.animate;
    FX.set('full');
    FX.flash(document.body, 'red');
    FX.set('full');
    expect(cancel).not.toHaveBeenCalled();
    FX.set('calm');
    expect(cancel).toHaveBeenCalled();
  });
});
