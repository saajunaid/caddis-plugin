import http from 'node:http';
import { randomBytes } from 'node:crypto';
import net from 'node:net';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { hubProof } from '../../src/hub/auth.js';
import { startServer, type HubServer } from '../../src/hub/server.js';

/**
 * On a shared machine another account can listen on the hub port while the hub is stopped, and keep a script alive on that
 * origin. So the page lives on a random name that is new for each start, and only the key holder can ask for it.
 */
const key = randomBytes(32).toString('hex');
const INSTANCE = 'ab'.repeat(16);
let open: { close: () => unknown }[] = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const s of open) await s.close();
  open = [];
});

const start = async (port = 0): Promise<HubServer> => {
  const srv = await startServer({ port, key, instance: INSTANCE, getState: () => ({ schema: 1 }), versions: {} });
  open.push(srv);
  return srv;
};
interface Res {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
}
const ask = (port: number, method: string, path: string, headers: Record<string, string> = {}, to = '127.0.0.1'): Promise<Res> =>
  new Promise((resolve, reject) => {
    const r = http.request({ host: to, port, method, path, headers: { host: `127.0.0.1:${port}`, ...headers }, agent: false }, (res) => {
      let body = '';
      res.on('data', (c: Buffer) => (body += c.toString()));
      res.on('end', () => resolve({ status: res.statusCode ?? 0, headers: res.headers, body }));
    });
    r.on('error', reject);
    r.end();
  });
const withKey = { 'x-caddis-hub-key': key };
const mint = async (port: number): Promise<{ name: string; code: string }> =>
  JSON.parse((await ask(port, 'POST', '/api/hub/code', withKey)).body) as { name: string; code: string };
const taken = (host: string): Promise<net.Server> =>
  new Promise((resolve, reject) => {
    const s = net.createServer().once('error', reject);
    s.listen(0, host, () => resolve(s));
  });
const portOf = (s: net.Server): number => (s.address() as net.AddressInfo).port;
const free = (s: net.Server): Promise<void> => new Promise((r) => void s.close(() => r()));
const hasIpv6 = await taken('::1').then(async (s) => (await free(s), true), () => false);

describe('the page lives on a random name', () => {
  it('serves the page, the login and the page APIs only there', async () => {
    const { port } = await start();
    const { name, code } = await mint(port);
    expect(name).toMatch(/^[0-9a-f]{32}$/);
    const host = `${name}.localhost:${port}`;
    for (const [method, path] of [['GET', '/'], ['GET', '/assets/x.js'], ['GET', '/login?code=x'], ['GET', '/api/session'], ['GET', '/api/state'], ['POST', '/api/actions'], ['POST', '/api/logout']] as const) {
      for (const other of [`127.0.0.1:${port}`, `localhost:${port}`, `[::1]:${port}`, `${'0'.repeat(32)}.localhost:${port}`, `${name}.localhost:${port + 1}`, `x.${host}`]) {
        expect((await ask(port, method, path, { host: other, origin: `http://${other}` })).status, `${method} ${path} at ${other}`).toBe(403);
      }
    }
    const login = await ask(port, 'GET', `/login?code=${code}`, { host });
    expect(login.status).toBe(303);
    const me = { host, cookie: login.headers['set-cookie']![0]!.split(';')[0]!, 'x-caddis-hub-tab': login.headers.location!.split('=')[1]! };
    const session = await ask(port, 'GET', '/api/session', me);
    expect(session.status).toBe(200);
    const csrf = { ...me, 'x-csrf-token': (JSON.parse(session.body) as { csrf_token: string }).csrf_token };
    expect((await ask(port, 'POST', '/api/logout', { ...csrf, origin: `http://127.0.0.1:${port}` })).status).toBe(403);
    expect((await ask(port, 'POST', '/api/logout', { ...csrf, origin: `http://${host}` })).status).toBe(200);
  });

  it('answers whoami and the key routes only at 127.0.0.1', async () => {
    const { port } = await start();
    const { name } = await mint(port);
    for (const [method, path] of [['GET', '/api/hub/whoami'], ['GET', '/api/health'], ['POST', '/api/hub/code'], ['POST', '/api/hub/stop']] as const) {
      for (const host of [`${name}.localhost:${port}`, `localhost:${port}`]) {
        expect((await ask(port, method, path, { ...withKey, host })).status, `${method} ${path} at ${host}`).toBe(403);
      }
    }
    expect((await ask(port, 'GET', '/api/health', withKey)).status).toBe(200);
  });

  it('a restart makes a new name; the old one gets 403 and says what to do', async () => {
    const first = await start();
    const old = await mint(first.port);
    await first.close();
    const second = await start(first.port);
    expect((await mint(second.port)).name).not.toBe(old.name);
    const host = `${old.name}.localhost:${second.port}`;
    expect((await ask(second.port, 'GET', '/api/state', { host })).status).toBe(403);
    const page = await ask(second.port, 'GET', '/', { host });
    expect(page.status).toBe(403);
    expect(page.headers['content-type']).toContain('text/plain');
    expect(page.body).toContain('Run caddis hub open');
  });

  it('only the code reply holds the name', async () => {
    const { port } = await start();
    const { name } = await mint(port);
    const all = await Promise.all([
      ask(port, 'GET', '/api/hub/whoami'), ask(port, 'GET', '/api/health', withKey), ask(port, 'POST', '/api/hub/code'),
      ask(port, 'GET', '/'), ask(port, 'GET', '/login?code=x'), ask(port, 'GET', '/api/state'),
    ]);
    for (const r of all) expect(JSON.stringify(r)).not.toContain(name);
  });
});

describe('both loopback addresses', () => {
  it.skipIf(!hasIpv6)('listens on ::1 too', async () => {
    const { port } = await start();
    expect((await ask(port, 'GET', '/api/health', withKey, '::1')).status).toBe(200);
  });

  it.skipIf(!hasIpv6)('refuses to start when ::1 is taken, and frees 127.0.0.1 again', async () => {
    const other = await taken('::1');
    open.push(other);
    await expect(start(portOf(other))).rejects.toMatchObject({ code: 'EADDRINUSE', address: '::1' });
    await expect(ask(portOf(other), 'GET', '/api/hub/whoami')).rejects.toMatchObject({ code: 'ECONNREFUSED' });
  });

  it('refuses to start when 127.0.0.1 is taken', async () => {
    const other = await taken('127.0.0.1');
    open.push(other);
    await expect(start(portOf(other))).rejects.toMatchObject({ code: 'EADDRINUSE', address: '127.0.0.1' });
  });

  /** Make the listen on ::1 fail with `code`, as the OS does. */
  const failIpv6 = (code: string): void => {
    const real = http.Server.prototype.listen;
    vi.spyOn(http.Server.prototype, 'listen').mockImplementation(function (this: http.Server, ...args: unknown[]) {
      if (args[1] !== '::1') return (real as (...a: unknown[]) => http.Server).apply(this, args);
      setImmediate(() => this.emit('error', Object.assign(new Error(code), { code })));
      return this;
    } as typeof real);
  };
  it.each(['EADDRNOTAVAIL', 'EAFNOSUPPORT'])('starts on a machine with no IPv6 loopback (%s)', async (code) => {
    failIpv6(code);
    const { port } = await start();
    expect((await ask(port, 'GET', '/api/health', withKey)).status).toBe(200);
  });
  it('refuses to start on any other ::1 error', async () => {
    failIpv6('EACCES');
    await expect(start()).rejects.toMatchObject({ code: 'EACCES' });
  });
});

describe('whoami proves that the hub holds the key', () => {
  it('answers a challenge with an HMAC of it, and nothing for an odd challenge', async () => {
    const { port } = await start();
    const challenge = 'cd'.repeat(16);
    const r = await ask(port, 'GET', `/api/hub/whoami?challenge=${challenge}`);
    expect(JSON.parse(r.body)).toEqual({ instance: INSTANCE, proof: hubProof(key, INSTANCE, challenge) });
    expect(r.body).not.toContain(key);
    for (const odd of ['', 'x', 'CD'.repeat(16), 'cd'.repeat(17)]) {
      expect(JSON.parse((await ask(port, 'GET', `/api/hub/whoami?challenge=${odd}`)).body)).toEqual({ instance: INSTANCE });
    }
  });
});
