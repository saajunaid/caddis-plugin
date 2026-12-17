/**
 * Orca bot template sync and Phase 0.4 wave-freeze check for `caddis update`.
 *
 * Delegates both template rendering/diffing and the Phase 0.4 live-wave check to
 * `scripts/caddis_orca_setup.py` — never copies the wave-freeze or template rules.
 */
import { existsSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { formatCommand, run } from '../util/exec.js';
import { bundlePath, packageInfo } from '../util/pkg.js';
import { findBin } from '../util/which.js';

export interface OrcaSyncOptions {
  dryRun: boolean;
  force?: boolean;
  orcaHome?: string;
  orcaCmd?: string;
  orcaTemplates?: string;
  orcaBackupDir?: string;
  orcaWorktreesRoot?: string;
}

export interface OrcaChangedProbe {
  status: 'changed';
  count: number;
  wouldLines: string[];
  command: string;
  python: string;
  applyArgs: string[];
}

export type OrcaProbeResult =
  | { status: 'absent' }
  | { status: 'unchanged' }
  | OrcaChangedProbe
  | { status: 'refused'; exitCode: number; message: string }
  | { status: 'failed'; exitCode: number; message: string };

export type OrcaApplyResult =
  | { status: 'applied'; changedCount: number; wroteLines: string[]; command: string }
  | { status: 'refused'; exitCode: number; message: string }
  | { status: 'failed'; exitCode: number; message: string };

/** Locate `caddis_orca_setup.py` in the shipped bundle, mirror staging layout, or source checkout. */
export function findOrcaSetupScript(packageRoot = packageInfo().root): string | null {
  const candidates: string[] = [];
  const bundle = bundlePath('antigravity-plugin', { requireManifest: false });
  if (bundle) candidates.push(path.join(bundle, 'scripts', 'caddis_orca_setup.py'));
  candidates.push(path.join(packageRoot, '..', 'bundles', 'antigravity-plugin', 'scripts', 'caddis_orca_setup.py'));
  candidates.push(path.join(packageRoot, '..', 'scripts', 'caddis_orca_setup.py'));
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return null;
}

function buildOrcaArgs(script: string, orcaHome: string, options: OrcaSyncOptions, dryRun: boolean): string[] {
  const args = [script, '--orca-home', orcaHome];
  if (dryRun) args.push('--dry-run');
  if (options.force) args.push('--force');
  if (options.orcaCmd) args.push('--orca', options.orcaCmd);
  if (options.orcaTemplates) args.push('--templates', options.orcaTemplates);
  if (options.orcaBackupDir) args.push('--backup-dir', options.orcaBackupDir);
  if (options.orcaWorktreesRoot) args.push('--worktrees-root', options.orcaWorktreesRoot);
  return args;
}

function tailLines(text: string, count = 3): string {
  return text.trim().split(/\r?\n/).slice(-count).join('\n');
}

function findPrefixedLine(stdout: string, prefix: string): string | null {
  for (const raw of stdout.split(/\r?\n/)) {
    const trimmed = raw.trim();
    if (trimmed.startsWith(prefix)) return trimmed;
  }
  return null;
}

/**
 * Dry-run `caddis_orca_setup.py` to enforce the Phase 0.4 wave freeze and check whether any
 * bot file in `<orca-home>/bots/` differs from the shipped templates.
 */
export async function probeOrcaSetup(options: OrcaSyncOptions): Promise<OrcaProbeResult> {
  const orcaHome = options.orcaHome ?? ((process.env.CADDIS_ORCA_HOME || '').trim() || path.join(os.homedir(), '.orca'));
  const botsDir = path.join(orcaHome, 'bots');
  if (!existsSync(botsDir)) return { status: 'absent' };

  const explicitOrca = options.orcaCmd ?? ((process.env.ORCA_CLI_COMMAND || '').trim() || undefined);
  const orcaBin = explicitOrca ?? (await findBin('orca'));
  if (!orcaBin) return { status: 'absent' };

  const script = findOrcaSetupScript();
  if (!script) {
    return {
      status: 'failed',
      exitCode: 1,
      message: 'caddis_orca_setup.py is missing from this package — reinstall @caddis/cli',
    };
  }

  const python = (await findBin('python')) ?? (await findBin('python3'));
  if (!python) {
    return {
      status: 'failed',
      exitCode: 1,
      message: 'python not on PATH — cannot check Orca wave freeze or update bot files',
    };
  }

  const dryArgs = buildOrcaArgs(script, orcaHome, options, true);
  const result = await run(python, dryArgs, { timeout: 60_000 });

  if (result.code === 3) {
    if (findPrefixedLine(result.stdout, 'MISSING:')) return { status: 'absent' };
    const refused =
      findPrefixedLine(result.stdout, 'REFUSED:') ??
      tailLines(result.stdout || result.stderr || result.failure || 'REFUSED: Orca setup check exited 3');
    return { status: 'refused', exitCode: 3, message: refused };
  }

  if (!result.ok) {
    return {
      status: 'failed',
      exitCode: result.code ?? 1,
      message: tailLines(result.stderr || result.stdout || result.failure || 'orca-setup check failed'),
    };
  }

  const match = /^RESULT:\s+would change\s+(\d+)/m.exec(result.stdout);
  const count = match?.[1] ? Number(match[1]) : 0;
  if (!count) return { status: 'unchanged' };

  const wouldLines = result.stdout
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.startsWith('WOULD '));
  const applyArgs = buildOrcaArgs(script, orcaHome, options, false);

  return {
    status: 'changed',
    count,
    wouldLines,
    command: formatCommand(python, applyArgs),
    python,
    applyArgs,
  };
}

/** Run `caddis_orca_setup.py` to write changed bot files (also re-checks Phase 0.4 wave freeze). */
export async function applyOrcaSetup(planned: OrcaChangedProbe): Promise<OrcaApplyResult> {
  const result = await run(planned.python, planned.applyArgs, { timeout: 60_000 });

  if (result.code === 3) {
    const refused =
      findPrefixedLine(result.stdout, 'REFUSED:') ??
      tailLines(result.stdout || result.stderr || result.failure || 'REFUSED: Orca setup exited 3');
    return { status: 'refused', exitCode: 3, message: refused };
  }

  if (!result.ok) {
    return {
      status: 'failed',
      exitCode: result.code ?? 1,
      message: tailLines(result.stderr || result.stdout || result.failure || 'orca-setup failed'),
    };
  }

  const match = /^RESULT:\s+changed\s+(\d+)/m.exec(result.stdout);
  const changedCount = match?.[1] ? Number(match[1]) : planned.count;
  const wroteLines = result.stdout
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.startsWith('WROTE '));

  return {
    status: 'applied',
    changedCount,
    wroteLines,
    command: planned.command,
  };
}
