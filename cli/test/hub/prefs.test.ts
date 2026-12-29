import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { hubDir, prefsPath } from '../../src/hub/paths.js';
import { createPrefs, MAX_PREFS_BODY_BYTES, type SavedPrefs } from '../../src/hub/prefs.js';
import { hostOf, send, startServer } from './hubServer.js';

const DEFAULTS: SavedPrefs = {
  schema: 1,
  effects: 'full',
  robot: true,
  board: false,
  theme: 'system',
  notices: true,
  setupDone: false,
};

let home: string;

beforeEach(() => {
  home = mkdtempSync(path.join(os.tmpdir(), 'caddis-prefs-'));
});

afterEach(() => {
  rmSync(home, { recursive: true, force: true });
});

describe('prefsPath and createPrefs', () => {
  it('places prefs.json inside hubDir(home)', () => {
    expect(prefsPath(home)).toBe(path.join(hubDir(home), 'prefs.json'));
  });

  it('gives the defaults when there is no file and writes nothing', () => {
    const store = createPrefs(home);
    expect(store.read()).toEqual(DEFAULTS);
    expect(existsSync(prefsPath(home))).toBe(false);
  });

  it('saves valid changes on disk and preserves unchanged fields', () => {
    const store = createPrefs(home);
    const r = store.change({ effects: 'calm' });
    expect(r.status).toBe(200);
    expect(r.body).toEqual({ ...DEFAULTS, effects: 'calm' });
    expect(createPrefs(home).read().effects).toBe('calm');

    const r2 = createPrefs(home).change({
      robot: false,
      board: true,
      theme: 'dark',
      notices: false,
      setupDone: true,
    });
    expect(r2.status).toBe(200);
    expect(createPrefs(home).read()).toEqual({
      schema: 1,
      effects: 'calm',
      robot: false,
      board: true,
      theme: 'dark',
      notices: false,
      setupDone: true,
    });
  });

  it('refuses invalid values, unknown keys, arrays and null with 400 and writes no file', () => {
    const store = createPrefs(home);
    const badInputs: unknown[] = [
      { effects: 'loud' },
      { theme: 'neon' },
      { robot: 'yes' },
      { board: 1 },
      { notices: null },
      { setupDone: 'true' },
      { other: 1 },
      { schema: 1 },
      JSON.parse('{"__proto__": {"x": 1}}'),
      { constructor: 1 },
      [],
      null,
      'calm',
      42,
    ];
    for (const bad of badInputs) {
      const r = store.change(bad);
      expect(r.status).toBe(400);
    }
    expect(existsSync(prefsPath(home))).toBe(false);
  });

  it('gives the defaults for a corrupt file and repairs it on the next change', () => {
    const store = createPrefs(home);
    store.change({ effects: 'off', robot: false });
    expect(store.read().effects).toBe('off');

    mkdirSync(path.dirname(prefsPath(home)), { recursive: true });
    writeFileSync(prefsPath(home), '{not valid json');
    expect(store.read()).toEqual(DEFAULTS);

    const repaired = store.change({ theme: 'light' });
    expect(repaired.status).toBe(200);
    const expected: SavedPrefs = { ...DEFAULTS, theme: 'light' };
    expect(repaired.body).toEqual(expected);
    expect(JSON.parse(readFileSync(prefsPath(home), 'utf8'))).toEqual(expected);
    expect(createPrefs(home).read()).toEqual(expected);
  });
});

describe('/api/prefs routes', () => {
  let srv: { port: number; close: () => Promise<void> };
  let auth: Record<string, string>;
  let cookie: string;
  let tab: string;
  let csrf: string;
  const key = randomBytes(32).toString('hex');

  beforeEach(async () => {
    srv = await startServer({
      port: 0,
      key,
      getState: () => ({}),
      versions: {},
      prefs: createPrefs(home),
    });
    const minted = JSON.parse(
      (await send(srv.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body,
    ) as { code: string };
    const login = await send(srv.port, 'GET', `/login?code=${minted.code}`);
    cookie = String(login.headers['set-cookie']).split(';')[0]!;
    tab = String(login.headers.location).split('#tab=')[1]!;
    const session = JSON.parse(
      (await send(srv.port, 'GET', '/api/session', { cookie, 'x-caddis-hub-tab': tab })).body,
    ) as { csrf_token: string };
    csrf = session.csrf_token;
    auth = {
      cookie,
      'x-caddis-hub-tab': tab,
      'x-csrf-token': csrf,
      origin: `http://${hostOf(srv.port)}`,
      'content-type': 'application/json',
    };
  });

  afterEach(async () => {
    await srv.close();
  });

  it('enforces tab token, CSRF, content-type and body size, and saves a valid POST', async () => {
    // GET with no tab token is 401
    expect((await send(srv.port, 'GET', '/api/prefs', { cookie })).status).toBe(401);
    expect((await send(srv.port, 'GET', '/api/prefs')).status).toBe(401);

    // GET with tab token returns defaults
    const get0 = await send(srv.port, 'GET', '/api/prefs', { cookie, 'x-caddis-hub-tab': tab });
    expect(get0.status).toBe(200);
    expect(JSON.parse(get0.body)).toEqual(DEFAULTS);

    // POST with no CSRF token is 403
    const noCsrf = await send(
      srv.port,
      'POST',
      '/api/prefs',
      {
        cookie,
        'x-caddis-hub-tab': tab,
        origin: `http://${hostOf(srv.port)}`,
        'content-type': 'application/json',
      },
      JSON.stringify({ effects: 'calm' }),
    );
    expect(noCsrf.status).toBe(403);

    // POST with no tab token is 401
    const noTab = await send(
      srv.port,
      'POST',
      '/api/prefs',
      {
        cookie,
        'x-csrf-token': csrf,
        origin: `http://${hostOf(srv.port)}`,
        'content-type': 'application/json',
      },
      JSON.stringify({ effects: 'calm' }),
    );
    expect(noTab.status).toBe(401);

    // POST with text/plain is 415
    const plain = await send(
      srv.port,
      'POST',
      '/api/prefs',
      { ...auth, 'content-type': 'text/plain' },
      JSON.stringify({ effects: 'calm' }),
    );
    expect(plain.status).toBe(415);

    // POST with invalid JSON is 400
    const badJson = await send(srv.port, 'POST', '/api/prefs', auth, '{bad');
    expect(badJson.status).toBe(400);

    // POST over 2048 bytes is 413
    const huge = await send(srv.port, 'POST', '/api/prefs', auth, 'x'.repeat(MAX_PREFS_BODY_BYTES + 1));
    expect(huge.status).toBe(413);

    // A good POST is 200 and updates the stored prefs
    const ok = await send(
      srv.port,
      'POST',
      '/api/prefs',
      auth,
      JSON.stringify({ effects: 'calm', theme: 'dark', setupDone: true }),
    );
    expect(ok.status).toBe(200);
    const expected: SavedPrefs = { ...DEFAULTS, effects: 'calm', theme: 'dark', setupDone: true };
    expect(JSON.parse(ok.body)).toEqual(expected);

    const get1 = await send(srv.port, 'GET', '/api/prefs', { cookie, 'x-caddis-hub-tab': tab });
    expect(get1.status).toBe(200);
    expect(JSON.parse(get1.body)).toEqual(expected);
  });

  it('answers 404 when ServerOptions.prefs is omitted', async () => {
    const bare = await startServer({ port: 0, key, getState: () => ({}), versions: {} });
    try {
      const minted = JSON.parse(
        (await send(bare.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': key })).body,
      ) as { code: string };
      const login = await send(bare.port, 'GET', `/login?code=${minted.code}`);
      const c = String(login.headers['set-cookie']).split(';')[0]!;
      const t = String(login.headers.location).split('#tab=')[1]!;
      const s = JSON.parse(
        (await send(bare.port, 'GET', '/api/session', { cookie: c, 'x-caddis-hub-tab': t })).body,
      ) as { csrf_token: string };

      expect((await send(bare.port, 'GET', '/api/prefs', { cookie: c, 'x-caddis-hub-tab': t })).status).toBe(404);
      expect(
        (
          await send(
            bare.port,
            'POST',
            '/api/prefs',
            {
              cookie: c,
              'x-caddis-hub-tab': t,
              'x-csrf-token': s.csrf_token,
              origin: `http://${hostOf(bare.port)}`,
              'content-type': 'application/json',
            },
            JSON.stringify({ effects: 'calm' }),
          )
        ).status,
      ).toBe(404);
    } finally {
      await bare.close();
    }
  });
});
