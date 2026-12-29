/**
 * `~/.caddis/hub/waiting.json`: what waits for the owner, written every 30 s so the desktop app
 * can alert even when no hub tab is open.
 */
import { writeJsonAtomic } from './config.js';
import { hubLog } from './hubLog.js';
import { waitingPath } from './paths.js';
import type { HubState } from './state.js';

export const WAITING_EVERY_MS = 30_000;

export interface WaitLine {
  id: string;
  kind: string;
  label: string;
  title: string;
  repo: string;
  href: string;
}

export type Reader = (state: HubState, hiddenMarks: ReadonlySet<string>, now: number) => WaitLine[];

export interface WaitingFileOptions {
  home?: string;
  getState: () => HubState;
  hiddenMarks: () => Promise<ReadonlySet<string>>;
  read: Reader;
  now?: () => number;
}

export interface WaitingFile {
  tick(): Promise<void>;
  start(): void;
  stop(): void;
}

const REQUIRED_SOURCES = ['collector', 'agents', 'github'] as const;
const message = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** False until collector, agents, github and inbox have completed at least one read. */
export function sourcesRead(state: HubState): boolean {
  for (const name of REQUIRED_SOURCES) {
    const s = state.sources?.[name];
    if (!s || (s.last_ok_at === null && s.last_error === null)) return false;
  }
  if (state.inbox?.errors?.some((e) => e.message.includes('the list is not read yet'))) return false;
  return true;
}

export function createWaitingFile(opts: WaitingFileOptions): WaitingFile {
  const now = opts.now ?? Date.now;
  let lastJson: string | null = null;
  let running: Promise<void> | null = null;
  let timer: NodeJS.Timeout | null = null;
  let stopped = false;
  let epoch = 0;
  let logged = false;

  async function runOnce(runEpoch: number): Promise<void> {
    if (stopped || epoch !== runEpoch) return;
    const state = opts.getState();
    if (!sourcesRead(state)) return;
    const marks = await opts.hiddenMarks();
    if (stopped || epoch !== runEpoch) return;
    const at = now();
    const items: WaitLine[] = opts.read(state, marks, at).map((w) => ({
      id: w.id,
      kind: w.kind,
      label: w.label,
      title: w.title,
      repo: w.repo,
      href: w.href,
    }));
    const json = JSON.stringify(items);
    if (stopped || epoch !== runEpoch) return;
    if (json !== lastJson) {
      writeJsonAtomic(waitingPath(opts.home), {
        schema: 1,
        written_at: new Date(at).toISOString(),
        items,
      });
      lastJson = json;
    }
    logged = false;
  }

  function tick(): Promise<void> {
    const runEpoch = epoch;
    running ??= (async () => {
      try {
        await runOnce(runEpoch);
      } catch (e) {
        if (!stopped && epoch === runEpoch && !logged) {
          logged = true;
          hubLog(`caddis hub: waiting.json failed: ${message(e)}`, opts.home, now);
        }
      } finally {
        running = null;
      }
    })();
    return running;
  }

  return {
    tick,
    start(): void {
      if (timer) return;
      stopped = false;
      timer = setInterval(() => void tick(), WAITING_EVERY_MS);
      timer.unref();
    },
    stop(): void {
      stopped = true;
      epoch += 1;
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
    },
  };
}
