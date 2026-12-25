import http from 'node:http';
import { startServer as realStart, type HubServer, type ServerOptions } from '../../src/hub/server.js';

export interface Reply {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
}
/** The page name of each hub started here, by port. */
const names = new Map<number, string>();

/** The Host the hub needs for a path: 127.0.0.1 for the CLI routes, the random page name for the rest. */
export const hostOf = (port: number, path = '/'): string =>
  /^\/api\/(health|hub\/(whoami|code|stop))$/.test(path) ? `127.0.0.1:${port}` : `${names.get(port)}.localhost:${port}`;

export function send(port: number, method: string, path: string, headers: Record<string, string> = {}, body?: string): Promise<Reply> {
  return new Promise((resolve, reject) => {
    const r = http.request({ host: '127.0.0.1', port, method, path, headers: { host: hostOf(port, path), ...headers }, agent: false }, (res) => {
      const chunks: Buffer[] = [];
      res.on('data', (c: Buffer) => chunks.push(c));
      res.on('end', () => resolve({ status: res.statusCode ?? 0, headers: res.headers, body: Buffer.concat(chunks).toString('utf8') }));
    });
    r.on('error', reject);
    r.end(body);
  });
}

/** Start the real server and learn its page name the way `caddis hub open` does. */
export async function startServer(opts: ServerOptions): Promise<HubServer> {
  const srv = await realStart(opts);
  const r = await send(srv.port, 'POST', '/api/hub/code', { 'x-caddis-hub-key': opts.key });
  names.set(srv.port, (JSON.parse(r.body) as { name: string }).name);
  return srv;
}
