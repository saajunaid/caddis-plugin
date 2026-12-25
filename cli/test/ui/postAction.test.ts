// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { captureTab, postAction } from '../../ui/src/api';

afterEach(() => vi.unstubAllGlobals());

it('a lost answer to an approval says to open the run; other actions keep the short text', async () => {
  captureTab({ hash: '#tab=t', pathname: '/', search: '' }, { replaceState: () => undefined });
  const run = { repo: 'acme/shop', run_id: 7 };
  vi.stubGlobal('fetch', async (url: string) => {
    if (url === '/api/session') return new Response(JSON.stringify({ csrf_token: 'c' }));
    throw new TypeError('network');
  });
  expect(await postAction({ ...run, action: 'approve_prod', head_sha: 'a' })).toMatchObject({ ok: false, reason: 'The hub did not answer. Open the run to see its state.' });
  expect(await postAction({ ...run, action: 'check_prod' })).toMatchObject({ reason: 'The hub did not answer.' });
  vi.stubGlobal('fetch', async () => new Response('broken', { status: 500 }));
  expect(await postAction({ ...run, action: 'approve_prod', head_sha: 'a' })).toMatchObject({ reason: 'The hub answered 500. Open the run to see its state.' });
  // The page name of an older hub start: nothing was sent to an action route.
  vi.stubGlobal('fetch', async () => new Response('{"error":"bad_host"}', { status: 403 }));
  expect(await postAction({ ...run, action: 'approve_prod', head_sha: 'a' })).toMatchObject({ reason: 'The hub was restarted. Run caddis hub open.' });
});
