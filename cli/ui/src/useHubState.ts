import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, getState } from './api';
import type { HubState } from './types';

export const POLL_MS = 10_000;
/**
 * Why a read failed. A 403 is the Host check: each hub start has a new page name, so this tab belongs to an older hub.
 * The tab never reloads by itself: another program can answer at the old name while the hub is stopped.
 */
export const failureOf = (e: unknown): 'unauthorized' | 'restarted' | 'network' =>
  e instanceof ApiError && e.status === 401 ? 'unauthorized' : e instanceof ApiError && e.status === 403 ? 'restarted' : 'network';

export interface HubStateResult {
  state: HubState | null;
  /** 'unauthorized': no tab token or a 401. 'restarted': this tab is from an older hub. 'network': the hub did not answer. */
  error: ReturnType<typeof failureOf> | null;
  loading: boolean;
  refresh: () => void;
}

/** Poll `GET /api/state` every 10 s. Pause while the tab is hidden, but not with `background`, and refresh when it shows again. */
export function useHubState(background = false): HubStateResult {
  const [state, setState] = useState<HubState | null>(null);
  const [error, setError] = useState<HubStateResult['error']>(null);
  const [loading, setLoading] = useState(true);
  const timer = useRef<number | undefined>(undefined);
  const alive = useRef(true);
  const inBackground = useRef(background);
  inBackground.current = background;

  const load = useCallback(async () => {
    try {
      const s = await getState();
      if (!alive.current) return;
      setState(s);
      setError(null);
    } catch (e) {
      if (!alive.current) return;
      setError(failureOf(e));
    } finally {
      if (alive.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    const stop = (): void => window.clearInterval(timer.current);
    const start = (): void => {
      stop();
      timer.current = window.setInterval(() => void load(), POLL_MS);
    };
    const onVis = (): void => {
      if (document.hidden) {
        if (!inBackground.current) stop();
      } else {
        void load();
        start();
      }
    };
    void load();
    if (!document.hidden || inBackground.current) start();
    document.addEventListener('visibilitychange', onVis);
    return () => {
      alive.current = false;
      stop();
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [load]);

  const refresh = useCallback(() => void load(), [load]);
  return { state, error, loading, refresh };
}
