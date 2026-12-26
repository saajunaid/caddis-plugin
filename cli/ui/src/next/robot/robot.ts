import { useEffect, useRef } from 'react';
import { useHub } from '../hub';
import { go, itemHref, stageHref } from '../route';
import type { PET as Pet } from './pet.js';

let pet: typeof Pet | null = null;
let loading: Promise<typeof Pet | null> | null = null;

/** The robot when it is loaded. A caller must not wait for it. */
export const robot = (): typeof Pet | null => pet;

/** Load the robot after the first paint, when the browser has time. null: it did not load, and the next call tries again. */
function load(): Promise<typeof Pet | null> {
  loading ??= new Promise<void>((done) => {
    const idle = window.requestIdleCallback ?? ((f: () => void) => window.setTimeout(f, 300));
    idle(() => done());
  })
    .then(() => import('./pet.js'))
    .then((m) => (pet = m.PET))
    .catch(() => (loading = null));
  return loading;
}

/** What the robot shows is true: amber when something needs the owner, cyan when work runs, the closed case when nothing does. */
export function useRobot(theme: string): void {
  const { model, prefs, setPrefs, route, offline, selected } = useHub();
  const { waiting, running } = model.counts;
  const shown = prefs.robot;
  /** Where a press on the robot goes. */
  const target = useRef<string | null>(null);
  target.current = model.waiting[0] ? itemHref(model.waiting[0].id) : running > 0 ? stageHref('code') : null;

  useEffect(() => {
    if (!shown) {
      pet?.show(false);
      return;
    }
    let live = true;
    void load().then((p) => {
      if (!live || !p) return;
      p.onpress = () => target.current && go(target.current);
      p.onhide = () => setPrefs({ robot: false });
      p.theme(theme);
      p.calm();
      p.show(true);
    });
    return () => {
      live = false;
    };
  }, [shown, theme, setPrefs, prefs.effects]);

  // A hub that does not answer: the robot does not say that work runs. New data can also change its free place.
  const before = useRef(waiting);
  useEffect(() => {
    if (!shown) {
      // What was answered while it was hidden gives no hop later.
      before.current = waiting;
      return;
    }
    let live = true;
    void load().then((p) => {
      if (!live || !p) return;
      p.update({ waiting, running: offline ? 0 : running });
      if (waiting < before.current) p.happy();
      before.current = waiting;
    });
    return () => {
      live = false;
    };
  }, [shown, model, waiting, running, offline, route.page, selected?.id]);

  // A page that loads late or a line that comes in moves the panel edge.
  useEffect(() => {
    const again = new ResizeObserver(() => pet?.place());
    for (const el of document.querySelectorAll('#main, #top')) again.observe(el);
    return () => {
      again.disconnect();
      pet?.show(false);
    };
  }, []);
}
