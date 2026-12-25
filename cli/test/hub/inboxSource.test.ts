import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { createInboxSource, INBOX_EVERY_MS } from '../../src/hub/sources/inbox.js';

// The contract of `caddis_inbox.py --json` (caddis-autopilot Phase 5), from a node script in place of python.
let dir: string;
let t = 0;
const script = (body: string): string => {
  const f = path.join(dir, 'inbox.cjs');
  writeFileSync(f, body);
  return f;
};
const print = (v: unknown): string => `process.stdout.write(${JSON.stringify(JSON.stringify(v))})`;
const item = () => ({
  id: 'prod:acme/shop:1', kind: 'prod', repo: 'acme/shop', title: 'feat: x', why: 'w', recommendation: null, answers: ['Approve'],
  url: 'https://github.com/acme/shop/actions/runs/1', since: null, run_id: 1, head_sha: 'a', uat: 'passed',
});
const source = (scriptPath: string) => createInboxSource({ python: process.execPath, scriptPath, now: () => t });

beforeEach(() => {
  dir = mkdtempSync(path.join(tmpdir(), 'caddis-inbox-'));
  t = 1_000_000;
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

describe('inbox source', () => {
  it('reads the items and the errors', async () => {
    const errors = [{ source: 'PRs', repo: 'acme/docs', message: 'could not check: PRs: HTTP 502' }];
    const src = source(script(print({ schema: 1, items: [item()], errors })));
    expect(src.get().errors[0]!.message).toBe('could not check: the list is not read yet');
    await src.refresh();
    expect(src.get().items).toEqual([item()]);
    expect(src.get().errors).toEqual(errors);
  });

  it('a missing script, a failing script and bad output say "could not check" and keep the last good items', async () => {
    const file = script(print({ schema: 1, items: [item()], errors: [] }));
    const src = source(file);
    await src.refresh(true);
    for (const [change, text] of [
      [() => writeFileSync(file, 'console.error("Traceback\\nOSError: boom");process.exit(1)'), 'OSError: boom'],
      [() => writeFileSync(file, 'process.stdout.write("no json")'), 'JSON'],
      [() => writeFileSync(file, print({ schema: 2, items: [], errors: [] })), 'Update the hub'],
      [() => rmSync(file), 'caddis_inbox.py is not installed'],
    ] as const) {
      change();
      await src.refresh(true);
      expect(src.get().items).toHaveLength(1);
      expect(src.get().errors).toHaveLength(1);
      expect(src.get().errors[0]!.message).toMatch(/^could not check: /);
      expect(src.get().errors[0]!.message).toContain(text);
    }
  });

  it('runs at most every 5 minutes, and at once when forced', async () => {
    const file = script(print({ schema: 1, items: [], errors: [] }));
    const src = source(file);
    await src.refresh();
    writeFileSync(file, print({ schema: 1, items: [item()], errors: [] }));
    t += INBOX_EVERY_MS - 1;
    await src.refresh();
    expect(src.get().items).toHaveLength(0);
    await src.refresh(true);
    expect(src.get().items).toHaveLength(1);
    // Forced while a run is under way: that run began before the change, so one new run follows for both callers.
    const runs = path.join(dir, 'runs');
    writeFileSync(file, `require('fs').appendFileSync(${JSON.stringify(runs)}, 'x');${print({ schema: 1, items: [], errors: [] })}`);
    await Promise.all([src.refresh(true), src.refresh(true), src.refresh(true), src.refresh()]);
    expect(readFileSync(runs, 'utf8')).toBe('xx');
  });
});
