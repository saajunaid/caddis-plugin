/** `caddis inbox`: what waits for the owner, in all repos. The list comes from the bundled caddis_inbox.py. */
import path from 'node:path';
import { defaultScriptPath, resolvePython } from '../hub/sources/collector.js';
import { run } from '../util/exec.js';
import { errorLine, line } from '../util/log.js';

export async function inbox(): Promise<number> {
  const python = await resolvePython();
  if (!python) {
    errorLine('python was not found');
    return 1;
  }
  const script = path.join(path.dirname(defaultScriptPath()), 'caddis_inbox.py');
  const result = await run(python.cmd, [...python.pre, script], { timeout: 600_000 });
  if (result.stdout) line(result.stdout);
  if (!result.ok) errorLine(result.stderr || result.failure || 'caddis inbox failed');
  return result.ok ? 0 : 1;
}
