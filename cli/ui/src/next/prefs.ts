import { useCallback, useState } from 'react';
import { browserStore, readJson, writeJson } from '../inbox/store';
import { FX } from './fx/fx.js';
import { savePrefs } from './savedPrefs';

/** Choices of this browser. The theme is not here: the export page uses it too (shell/theme.ts). */
export interface Prefs {
  effects: 'full' | 'calm' | 'off';
  robot: boolean;
  board: boolean;
}
const KEY = 'caddis-next-prefs';
const DEFAULTS: Prefs = { effects: 'full', robot: true, board: false };

export function loadPrefs(raw: unknown): Prefs {
  const p = (raw && typeof raw === 'object' ? raw : {}) as Partial<Prefs>;
  return {
    effects: p.effects === 'calm' || p.effects === 'off' ? p.effects : DEFAULTS.effects,
    robot: p.robot !== false,
    board: p.board === true,
  };
}

const storedPrefs = (): Prefs => loadPrefs(readJson(KEY, browserStore()));
/** Before the first render: the pipeline asks FX for the mode when it gives the cards their place. */
export const startEffects = (): void => FX.set(storedPrefs().effects);

export function usePrefs(): [Prefs, (change: Partial<Prefs>) => void] {
  const [prefs, setPrefs] = useState<Prefs>(storedPrefs);
  const change = useCallback((c: Partial<Prefs>) => {
    if (c.effects) FX.set(c.effects);
    setPrefs((old) => {
      const next = { ...old, ...c };
      writeJson(KEY, next, browserStore());
      return next;
    });
    savePrefs(c);
  }, []);
  return [prefs, change];
}
