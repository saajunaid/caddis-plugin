/**
 * `caddis setup` (alias `init`) — the one command that sets a machine up: config check,
 * plugin install, the local-sync scheduled task and the agy rules. A second run changes nothing.
 *
 * The confirm step is the point. init is the command a stranger runs via
 * `npx @caddis/cli setup` having never seen this tool — it must show exactly
 * which agents it is about to touch and what it will run, before it runs it.
 */
import * as clack from '@clack/prompts';
import { existsSync, linkSync, mkdirSync, readFileSync, statSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { AgentAdapter } from '../agents/types.js';
import { run } from '../util/exec.js';
import { color, detail, heading, item, line, renderBanner } from '../util/log.js';
import { bundlePath, packageInfo } from '../util/pkg.js';
import { findBin } from '../util/which.js';
import { driveAgents, reportOutcome } from './drive.js';
import { actionable, gather } from './report.js';

export interface InitOptions {
  adapters: AgentAdapter[];
  dryRun: boolean;
  yes: boolean;
  /** Add the optional caddis-extras plugin. */
  extras?: boolean;
}

const STEP_TIMEOUT_MS = 60_000;

const userHome = (): string => (process.env.CADDIS_HOME || '').trim() || os.homedir();

/** Step 1: the hooks and scripts need python, and a config file that does not parse breaks them all. */
async function checkConfig(python: string | null): Promise<boolean> {
  if (!python) {
    item('fail', 'config check — python is not on PATH; the hooks and scripts need it');
    return false;
  }
  const file = path.join(userHome(), '.caddis', 'config.toml');
  const code = 'import sys,tomllib,pathlib; p=pathlib.Path(sys.argv[1]); p.is_file() and tomllib.loads(p.read_text(encoding="utf-8-sig"))';
  const result = await run(python, ['-c', code, file], { timeout: STEP_TIMEOUT_MS });
  if (result.ok) {
    item('ok', 'config check — python and ~/.caddis/config.toml');
    return true;
  }
  item('fail', `config check — ${file}`);
  detail((result.stderr || result.failure || `exit ${result.code}`).trim().split(/\r?\n/).at(-1) ?? '');
  return false;
}

/** Step 3: the scheduled task that keeps checkouts and plugins current. Windows Task Scheduler only. */
async function syncTask(python: string, dryRun: boolean): Promise<boolean> {
  const step = 'scheduled task';
  const root = (process.env.CADDIS_PROJECTS_ROOT || '').trim();
  if (process.platform !== 'win32') item('skip', `${step} — Windows only`);
  else if (!root) item('skip', `${step} — set CADDIS_PROJECTS_ROOT to your projects folder, then run again`);
  else {
    const name = 'caddis_local_sync.py';
    // Only full paths inside this package: a bare name would run whatever file the current folder holds.
    const script = [bundlePath('antigravity-plugin'), path.join(packageInfo().root, '..')]
      .flatMap((dir) => (dir ? [path.join(dir, 'scripts', name)] : []))
      .find((file) => existsSync(file));
    if (!script) {
      item('fail', `${step} — ${name} is missing from this package; reinstall @caddis/cli`);
      return false;
    }
    const args = [script, 'install-task', ...(dryRun ? ['--dry-run'] : []), '--root', root];
    const result = await run(python, args, { timeout: STEP_TIMEOUT_MS });
    const said = result.ok ? result.stdout : result.stderr || result.stdout || result.failure || `exit ${result.code}`;
    item(result.ok ? 'ok' : 'fail', `${step} — ${said.trim()}`);
    return result.ok;
  }
  return true;
}

/** Step 4: agy reads the same global rules as the other agents, through a hardlink. Never overwrites a file. */
function agyRules(present: boolean, dryRun: boolean): boolean {
  const step = 'agy rules';
  const source = path.join(userHome(), 'AGENTS.md');
  const target = path.join(userHome(), '.gemini', 'GEMINI.md');
  if (!present) item('skip', `${step} — agy not found`);
  else if (!existsSync(source)) item('skip', `${step} — no ~/AGENTS.md to share`);
  else if (existsSync(target)) {
    try {
      const same = readFileSync(source, 'utf8') === readFileSync(target, 'utf8');
      // An editor that saves by rename breaks the hardlink: the text still matches until the next edit.
      const linked = same && statSync(source, { bigint: true }).ino === statSync(target, { bigint: true }).ino;
      const state = linked ? 'is linked to' : same ? 'is a separate copy of' : 'differs from';
      item(linked ? 'ok' : 'warn', `${step} — ~/.gemini/GEMINI.md ${state} ~/AGENTS.md${linked ? '' : '; left alone'}`);
    } catch (error) {
      item('fail', `${step} — ${error instanceof Error ? error.message : String(error)}`);
      return false;
    }
  } else if (dryRun) item('skip', `${step} — would link ~/.gemini/GEMINI.md to ~/AGENTS.md`);
  else {
    try {
      mkdirSync(path.dirname(target), { recursive: true });
      linkSync(source, target);
      item('ok', `${step} — linked ~/.gemini/GEMINI.md to ~/AGENTS.md`);
    } catch (error) {
      item('fail', `${step} — ${error instanceof Error ? error.message : String(error)}`);
      return false;
    }
  }
  return true;
}

export async function init(options: InitOptions): Promise<number> {
  const report = await gather(options.adapters);
  const interactive = !options.yes && !options.dryRun && process.stdout.isTTY === true;

  renderBanner({ cliVersion: report.cliVersion, poolVersion: report.poolVersion });
  clack.intro(`${color.bold('caddis installer')} ${color.dim(`· pool ${report.poolVersion}`)}`);

  heading('Detected Agents');
  for (const entry of report.agents) {
    if (!entry.detection.present) {
      item('skip', `${entry.adapter.name} — ${color.dim('not found')}`);
      continue;
    }
    if (!entry.adapter.supported) {
      item('info', `${entry.adapter.name} — ${color.dim('detected, not yet supported (v0.2)')}`);
      continue;
    }
    const current = entry.drift === 'current';
    item(
      current ? 'ok' : 'warn',
      `${entry.adapter.name} — ${
        current
          ? `caddis ${entry.status.version} ${color.dim('(current)')}`
          : entry.status.unreadable
            ? color.yellow('could not read the plugin list')
            : entry.status.installed
              ? `caddis ${entry.status.version ?? '?'} → ${color.bold(report.poolVersion)}`
              : color.amber('caddis not installed')
      }`,
    );
  }

  line('');
  heading('Setup Steps');
  const python = (await findBin('python')) ?? (await findBin('python3'));
  if (!(await checkConfig(python)) || !python) {
    clack.outro(color.red('Finished with errors.'));
    return 1;
  }

  // Agents already current are left alone, so a second run changes nothing. --extras re-drives them
  // to add the extras plugin. Never a downgrade (no allowDowngrade).
  const targets = actionable(report, { includeCurrent: options.extras === true });
  const supported = report.agents.some((entry) => entry.detection.present && entry.adapter.supported);
  if (targets.length === 0) {
    item(
      supported ? 'ok' : 'skip',
      `plugin install — ${supported ? 'nothing to install' : 'no supported agent found (install Claude Code or agy, then run again)'}`,
    );
  } else {
    item('info', 'plugin install (brings the hooks)');
    for (const entry of targets) detail(`${entry.adapter.name} → ${entry.adapter.summary}`);
  }

  if (interactive) {
    const confirmed = await clack.confirm({ message: 'Set up caddis on this machine (plugins, local sync task, agy rules)?', initialValue: true });
    if (clack.isCancel(confirmed) || !confirmed) {
      clack.cancel('Cancelled — nothing changed.');
      return 0;
    }
  }

  let code = 0;
  if (targets.length > 0) {
    const outcome = await driveAgents(targets, {
      action: 'install',
      dryRun: options.dryRun,
      extras: options.extras,
      quiet: options.yes,
    });
    code = reportOutcome(outcome, options.dryRun);
  }
  if (!(await syncTask(python, options.dryRun))) code = 1;
  const agyPresent = report.agents.some((entry) => entry.adapter.id === 'agy' && entry.detection.present);
  if (!agyRules(agyPresent, options.dryRun)) code = 1;
  clack.outro(code === 0 ? color.green('Setup complete.') : color.red('Finished with errors.'));
  return code;
}
