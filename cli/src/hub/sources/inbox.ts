/** The owner inbox: `caddis_inbox.py --json`, one list from all repos. A failed run keeps the last good items and says so. */
import { existsSync } from 'node:fs';
import { spawnBounded } from '../spawn.js';
import { defaultScriptPath, resolvePython } from './collector.js';

/** The script asks GitHub about every repo, so it runs less often than the collector. */
export const INBOX_EVERY_MS = 5 * 60_000;
type Text = string | null;
type FeedKind = 'prod' | 'question' | 'pr' | 'session' | 'gate';
export type FeedItem = { id: string; kind: FeedKind; repo: string; title: string; why: Text; recommendation: Text; answers: string[] } & {
  url: Text;
  since: Text;
  run_id: number | null;
  /** For kind `prod`: the commit, and "passed", "skipped" or "none". */
  head_sha?: Text;
  uat?: Text;
};
export type InboxFeed = { items: FeedItem[]; errors: { source: string; repo: Text; message: string }[] };
/** `refresh` never rejects. It runs the script when the last run is old enough, or at once with `force`. */
export type InboxSource = { refresh(force?: boolean): Promise<void>; get(): InboxFeed };

export function createInboxSource(opts: { python?: string; scriptPath?: string; now?: () => number } = {}): InboxSource {
  const now = opts.now ?? Date.now;
  const failed = (why: string): InboxFeed['errors'] => [{ source: 'inbox', repo: null, message: `could not check: ${why}` }];
  let feed: InboxFeed = { items: [], errors: failed('the list is not read yet') };
  let last = -Infinity;
  let running: Promise<void> | null = null;

  const read = async (): Promise<void> => {
    const script = opts.scriptPath ?? defaultScriptPath('caddis_inbox.py');
    if (!existsSync(script)) throw new Error('caddis_inbox.py is not installed. Run caddis update.');
    const py = opts.python ? { cmd: opts.python, pre: [] } : await resolvePython();
    if (!py) throw new Error('python was not found');
    const r = await spawnBounded(py.cmd, [...py.pre, script, '--json'], { timeoutMs: 180_000 });
    if (!r.ok) throw new Error(r.timedOut ? 'the script took too long' : r.stderr.trim().split('\n').pop() || 'the script failed');
    const { schema, items, errors } = JSON.parse(r.stdout) as InboxFeed & { schema: number };
    if (schema !== 1 || !Array.isArray(items) || !Array.isArray(errors)) throw new Error('the list has another format. Update the hub.');
    feed = { items, errors };
  };
  return {
    get: () => feed,
    async refresh(force = false) {
      if (running) await running; // with `force`, a run that started earlier is not new enough
      if (!force && now() - last < INBOX_EVERY_MS) return;
      if (!running) last = now();
      running ??= read()
        .catch((e: Error) => void (feed = { ...feed, errors: failed(e.message) }))
        .finally(() => (running = null));
      await running;
    },
  };
}
