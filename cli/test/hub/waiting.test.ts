import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { startHub, type HubDeps, type RunningHub } from '../../src/commands/hub.js';
import { writeJsonAtomic } from '../../src/hub/config.js';
import * as notesMod from '../../src/hub/notes.js';
import { hiddenDir, createNotes } from '../../src/hub/notes.js';
import { hubDir, logPath, waitingPath } from '../../src/hub/paths.js';
import type { HubState, SourceStatus } from '../../src/hub/state.js';
import { createWaitingFile, sourcesRead, type Reader, type WaitLine } from '../../src/hub/waiting.js';
import { send } from './hubServer.js';

const BUILT_WAITING = fileURLToPath(new URL('../../dist/waiting.js', import.meta.url));
const T0 = Date.parse('2026-10-24T10:50:30.000Z');
const fakeIcacls = async () => ({ ok: true, code: 0, stdout: '', stderr: '' });

const okSource = (): SourceStatus => ({
  ok: true,
  last_ok_at: '2026-10-24T10:50:00.000Z',
  last_error: null,
  stale: false,
});

const unreadSource = (): SourceStatus => ({
  ok: false,
  last_ok_at: null,
  last_error: null,
  stale: true,
});

const failedSource = (err = 'timeout'): SourceStatus => ({
  ok: false,
  last_ok_at: null,
  last_error: err,
  stale: true,
});

function makeState(patch?: (s: HubState) => void): HubState {
  const s: HubState = {
    schema: 1,
    generated_at: '2026-10-24T10:50:30.000Z',
    versions: { hub: '0.0.0-test', pool: null, plugin: null },
    sources: {
      collector: okSource(),
      agents: okSource(),
      github: okSource(),
      coordinator: unreadSource(),
    },
    update_needed: false,
    repos: [],
    sessions: [],
    spend: null,
    guide: null,
    github_rate: {},
    audit: [],
    inbox: { items: [], errors: [] },
  };
  patch?.(s);
  return s;
}

const sampleLine = (id = 'prod:acme/shop:501'): WaitLine => ({
  id,
  kind: 'prod',
  label: 'PROD release',
  title: 'Search filters',
  repo: 'acme/shop',
  href: `#/item/${encodeURIComponent(id)}`,
});

let home: string;
let hubs: RunningHub[];

beforeEach(() => {
  home = mkdtempSync(path.join(tmpdir(), 'caddis-waiting-'));
  hubs = [];
  vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
});

afterEach(async () => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  for (const h of hubs) await h.stop();
  rmSync(home, { recursive: true, force: true });
});

const logLines = (): string[] =>
  existsSync(logPath(home))
    ? readFileSync(logPath(home), 'utf8')
        .split('\n')
        .filter((l) => l.length > 0)
    : [];

describe('waitingPath and sourcesRead', () => {
  it('places waiting.json inside hubDir(home)', () => {
    expect(waitingPath(home)).toBe(path.join(hubDir(home), 'waiting.json'));
  });

  it('is false while collector, agents or github has not completed a read, or inbox says the list is not read yet', () => {
    expect(sourcesRead(makeState())).toBe(true);

    for (const name of ['collector', 'agents', 'github'] as const) {
      expect(
        sourcesRead(
          makeState((s) => {
            s.sources[name] = unreadSource();
          }),
        ),
      ).toBe(false);

      expect(
        sourcesRead(
          makeState((s) => {
            s.sources[name] = failedSource();
          }),
        ),
      ).toBe(true);
    }

    expect(
      sourcesRead(
        makeState((s) => {
          s.inbox = {
            items: [],
            errors: [{ source: 'inbox', repo: null, message: 'could not check: the list is not read yet' }],
          };
        }),
      ),
    ).toBe(false);

    expect(
      sourcesRead(
        makeState((s) => {
          s.inbox = {
            items: [],
            errors: [{ source: 'inbox', repo: null, message: 'the list is not read yet' }],
          };
        }),
      ),
    ).toBe(false);

    expect(
      sourcesRead(
        makeState((s) => {
          s.inbox = {
            items: [],
            errors: [{ source: 'inbox', repo: null, message: 'could not check: python was not found' }],
          };
        }),
      ),
    ).toBe(true);

    expect(
      sourcesRead(
        makeState((s) => {
          delete s.inbox;
        }),
      ),
    ).toBe(true);
  });
});

describe('createWaitingFile', () => {
  it('writes no file while sourcesRead is false, and keeps the file of the last run', async () => {
    let ready = false;
    const w0 = createWaitingFile({
      home,
      getState: () =>
        makeState((s) => {
          if (!ready) s.sources.github = unreadSource();
        }),
      hiddenMarks: async () => new Set(),
      read: () => [sampleLine()],
      now: () => T0,
    });

    await w0.tick();
    expect(existsSync(waitingPath(home))).toBe(false);

    const previous = { schema: 1, written_at: '2026-10-24T09:00:00.000Z', items: [sampleLine('old:item')] };
    writeJsonAtomic(waitingPath(home), previous);
    const before = readFileSync(waitingPath(home), 'utf8');

    await w0.tick();
    expect(readFileSync(waitingPath(home), 'utf8')).toBe(before);

    ready = true;
    await w0.tick();
    expect(JSON.parse(readFileSync(waitingPath(home), 'utf8'))).toEqual({
      schema: 1,
      written_at: '2026-10-24T10:50:30.000Z',
      items: [sampleLine()],
    });
  });

  it('writes only once across two ticks with the same items, and writes again when items change', async () => {
    let clock = T0;
    let current: WaitLine[] = [sampleLine('a')];
    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => new Set(),
      read: () => current,
      now: () => clock,
    });

    await w.tick();
    const firstText = readFileSync(waitingPath(home), 'utf8');
    expect(JSON.parse(firstText)).toEqual({
      schema: 1,
      written_at: new Date(T0).toISOString(),
      items: [sampleLine('a')],
    });

    clock = T0 + 30_000;
    await w.tick();
    expect(readFileSync(waitingPath(home), 'utf8')).toBe(firstText);

    clock = T0 + 60_000;
    current = [sampleLine('a'), sampleLine('b')];
    await w.tick();
    expect(JSON.parse(readFileSync(waitingPath(home), 'utf8'))).toEqual({
      schema: 1,
      written_at: new Date(T0 + 60_000).toISOString(),
      items: [sampleLine('a'), sampleLine('b')],
    });
  });

  it('never rejects when the reader throws, and logs one line across repeated failures', async () => {
    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => new Set(),
      read: () => {
        throw new Error('reader exploded');
      },
      now: () => T0,
    });

    await expect(w.tick()).resolves.toBeUndefined();
    await expect(w.tick()).resolves.toBeUndefined();
    await expect(w.tick()).resolves.toBeUndefined();

    expect(existsSync(waitingPath(home))).toBe(false);
    const lines = logLines();
    expect(lines).toHaveLength(1);
    expect(lines[0]).toContain('reader exploded');
  });

  it('never rejects when the write fails, and logs one line across repeated ticks', async () => {
    // A directory at waiting.json makes atomic rename fail on every tick while keeping hub.log writable.
    mkdirSync(waitingPath(home), { recursive: true });
    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => new Set(),
      read: () => [sampleLine()],
      now: () => T0,
    });

    await expect(w.tick()).resolves.toBeUndefined();
    await expect(w.tick()).resolves.toBeUndefined();
    await expect(w.tick()).resolves.toBeUndefined();

    expect(logLines()).toHaveLength(1);
  });

  it('never runs two ticks at the same time', async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => {
      release = r;
    });
    let active = 0;
    let maxActive = 0;
    let reads = 0;

    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => {
        active += 1;
        maxActive = Math.max(maxActive, active);
        await gate;
        active -= 1;
        return new Set(['m1']);
      },
      read: (_s, marks) => {
        reads += 1;
        return marks.has('m1') ? [sampleLine()] : [];
      },
      now: () => T0,
    });

    const p1 = w.tick();
    const p2 = w.tick();
    await Promise.resolve();
    expect(maxActive).toBe(1);

    release();
    await Promise.all([p1, p2]);
    expect(maxActive).toBe(1);
    expect(reads).toBe(1);
    expect(existsSync(waitingPath(home))).toBe(true);
  });

  it('writes nothing when a tick is still open at stop()', async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => {
      release = r;
    });

    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => {
        await gate;
        return new Set();
      },
      read: () => [sampleLine()],
      now: () => T0,
    });

    const open = w.tick();
    w.stop();
    release();
    await open;

    expect(existsSync(waitingPath(home))).toBe(false);
  });

  it('unref()s its timer and ticks every 30 s until stop()', async () => {
    const spy = vi.spyOn(globalThis, 'setInterval');
    const wReal = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => new Set(),
      read: () => [],
      now: () => T0,
    });
    wReal.start();
    expect(spy).toHaveBeenCalledTimes(1);
    const timer = spy.mock.results[0]!.value as NodeJS.Timeout;
    expect(timer.hasRef()).toBe(false);
    wReal.stop();
    spy.mockRestore();

    vi.useFakeTimers();
    let ticks = 0;
    const w = createWaitingFile({
      home,
      getState: () => makeState(),
      hiddenMarks: async () => new Set(),
      read: () => {
        ticks += 1;
        return [sampleLine(`item-${ticks}`)];
      },
      now: () => T0 + ticks * 30_000,
    });
    w.start();
    w.start();
    expect(ticks).toBe(0);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(ticks).toBe(1);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(ticks).toBe(2);

    w.stop();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(ticks).toBe(2);
  });
});

describe('startHub waiting integration', () => {
  const stateHub = (state: HubState): NonNullable<HubDeps['state']> => ({
    start: () => {},
    stop: () => {},
    refreshAll: async () => {},
    syncNow: async () => {},
    repoPaths: () => [],
    getState: () => state,
  });

  it('keeps serving and logs one line when waiting.js cannot be imported from source', async () => {
    const h = await startHub({
      home,
      port: 0,
      versions: { cli: '0.0.0-test', caddis: '0.0.0-test' },
      runCmd: fakeIcacls,
      state: stateHub(makeState()),
      now: () => T0,
    });
    hubs.push(h);
    expect(h.port).toBeGreaterThan(0);
    expect(existsSync(waitingPath(home))).toBe(false);
    expect(logLines()).toHaveLength(1);
  });

  it('reads hidden marks from the shared hidden notes store at each tick and stops with the hub', async () => {
    const store = createNotes(hiddenDir(home), () => T0);
    await store.create({ text: 'initial-mark' });

    const createNotesSpy = vi.spyOn(notesMod, 'createNotes');
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const seenMarks: string[][] = [];
    const reader: Reader = (_state, marks) => {
      seenMarks.push([...marks].sort());
      return marks.has('hide-me') ? [] : [sampleLine('keep-me')];
    };

    const h = await startHub({
      home,
      port: 0,
      versions: { cli: '0.0.0-test', caddis: '0.0.0-test' },
      runCmd: fakeIcacls,
      state: stateHub(makeState()),
      now: () => T0,
      loadWaiting: async () => ({ createWaitingReader: () => reader }),
    });
    hubs.push(h);

    const hiddenStoreCalls = createNotesSpy.mock.calls.filter(([dir]) => dir === hiddenDir(home));
    expect(hiddenStoreCalls).toHaveLength(1);

    vi.advanceTimersByTime(30_000);
    await vi.waitFor(() => {
      expect(seenMarks).toEqual([['initial-mark']]);
      expect(JSON.parse(readFileSync(waitingPath(home), 'utf8')).items).toEqual([sampleLine('keep-me')]);
    });

    // Add a hidden mark through the server's /api/hidden route on the same running hub.
    const key = readFileSync(path.join(hubDir(home), 'key'), 'utf8').trim();
    const minted = JSON.parse(
      (await send(h.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body,
    ) as { code: string; name: string };
    const host = `${minted.name}.localhost:${h.port}`;
    const login = await send(h.port, 'GET', `/login?code=${minted.code}`, { host });
    const cookie = String(login.headers['set-cookie']).split(';')[0]!;
    const tab = String(login.headers.location).split('#tab=')[1]!;
    const session = JSON.parse(
      (await send(h.port, 'GET', '/api/session', { host, cookie, 'x-caddis-hub-tab': tab })).body,
    ) as { csrf_token: string };
    const created = await send(
      h.port,
      'POST',
      '/api/hidden',
      {
        host,
        cookie,
        'x-caddis-hub-tab': tab,
        'x-csrf-token': session.csrf_token,
        origin: `http://${host}`,
        'content-type': 'application/json',
      },
      JSON.stringify({ text: 'hide-me' }),
    );
    expect(created.status).toBe(201);

    vi.advanceTimersByTime(30_000);
    await vi.waitFor(() => {
      expect(seenMarks).toEqual([['initial-mark'], ['hide-me', 'initial-mark']]);
      expect(JSON.parse(readFileSync(waitingPath(home), 'utf8')).items).toEqual([]);
    });

    await h.stop();
    hubs.length = 0;
    vi.advanceTimersByTime(60_000);
    await new Promise((r) => setTimeout(r, 30));
    expect(seenMarks).toHaveLength(2);
  });
});

describe('dist/waiting.js bundle', () => {
  it.skipIf(!existsSync(BUILT_WAITING))('does not pull in react and runs in Node', async () => {
    const text = readFileSync(BUILT_WAITING, 'utf8');
    expect(text).not.toContain('from"react"');
    expect(text).not.toContain('from "react"');
    expect(text).not.toContain('require("react")');
    expect(text).not.toMatch(/(?:from\s*|require\s*\(\s*)['"]react(?:['"/])/);

    const mod = (await import(pathToFileURL(BUILT_WAITING).href)) as { createWaitingReader: () => Reader };
    const read = mod.createWaitingReader();
    expect(read(makeState(), new Set(), T0)).toEqual([]);
  });
});
