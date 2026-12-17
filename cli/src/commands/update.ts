/**
 * `caddis update` — bring every present, supported agent up to the caddis
 * version shipped in this package, via that agent's own native mechanism.
 */
import type { AgentAdapter } from '../agents/types.js';
import { color, detail, heading, item, line } from '../util/log.js';
import { driveAgents, reportOutcome } from './drive.js';
import { applyOrcaSetup, probeOrcaSetup } from './orca.js';
import { actionable, gather } from './report.js';

export interface UpdateOptions {
  adapters: AgentAdapter[];
  dryRun: boolean;
  yes: boolean;
  /** Drive even agents already reporting the shipped version, and pass --force to orca-setup. */
  force?: boolean;
  /** Add the optional caddis-extras plugin. */
  extras?: boolean;
  /** Orca home directory override (default: CADDIS_ORCA_HOME or ~/.orca). */
  orcaHome?: string;
  /** Explicit Orca CLI command override (default: ORCA_CLI_COMMAND or `orca` on PATH). */
  orcaCmd?: string;
  /** Explicit Orca templates directory override (tests). */
  orcaTemplates?: string;
  /** Explicit Orca backup directory override (tests). */
  orcaBackupDir?: string;
  /** Explicit worktrees root override for Orca templates (tests). */
  orcaWorktreesRoot?: string;
}

export async function update(options: UpdateOptions): Promise<number> {
  const report = await gather(options.adapters);

  heading(`caddis update → pool ${color.bold(report.poolVersion)}`);

  // Check Phase 0.4 wave freeze and whether any Orca bot file changed BEFORE driving agents,
  // reusing scripts/caddis_orca_setup.py so wave-freeze and template rules stay in one place.
  const orcaProbe = await probeOrcaSetup({
    dryRun: options.dryRun,
    force: options.force,
    orcaHome: options.orcaHome,
    orcaCmd: options.orcaCmd,
    orcaTemplates: options.orcaTemplates,
    orcaBackupDir: options.orcaBackupDir,
    orcaWorktreesRoot: options.orcaWorktreesRoot,
  });
  if (orcaProbe.status === 'refused') {
    line('');
    item('fail', `Orca bots — ${orcaProbe.message}`);
    return orcaProbe.exitCode;
  }
  if (orcaProbe.status === 'failed') {
    line('');
    item('fail', 'Orca bots — failed');
    detail(orcaProbe.message);
    return 1;
  }

  // Say what is being skipped and why BEFORE doing anything. A silent skip
  // reads as a bug when the user expected four agents and saw two.
  for (const entry of report.agents) {
    if (!entry.detection.present) {
      item('skip', `${entry.adapter.name} — not installed`);
    } else if (!entry.adapter.supported) {
      item('info', `${entry.adapter.name} — detected, not yet supported (v0.2)`);
    }
  }

  // --force means both: re-drive agents already current, AND accept a downgrade of one that
  // is ahead. Without it, neither.
  const targets = actionable(report, {
    includeCurrent: options.force === true,
    allowDowngrade: options.force === true,
  });
  if (targets.length === 0 && orcaProbe.status !== 'changed') {
    const supportedPresent = report.agents.filter((e) => e.detection.present && e.adapter.supported);
    const ahead = report.agents.filter((e) => e.drift === 'ahead');
    line('');
    if (supportedPresent.length === 0) {
      line(`  ${color.yellow('No supported agent found.')} caddis v0.1 drives Claude Code and agy.`);
    } else if (ahead.length > 0) {
      // "Already current" would be false here and false in the dangerous direction: it hides that
      // this CLI would have installed an OLDER pool. Name the versions and point at the real fix.
      line(
        `  ${color.green('Nothing to do.')} ${ahead.length} agent(s) are NEWER than this package's ` +
          `bundled pool (${report.poolVersion}) — driving them would be a DOWNGRADE, so they were ` +
          `left alone.`,
      );
      line(`  Update the CLI itself (${color.cyan('npm i -g @caddis/cli')}), or ${color.cyan('--force')} to roll back deliberately.`);
    } else {
      line(`  ${color.green('Everything is already current.')} Use --force to re-drive anyway.`);
    }
    return 0;
  }

  line('');
  const outcome =
    targets.length > 0
      ? await driveAgents(targets, {
          action: 'update',
          dryRun: options.dryRun,
          extras: options.extras,
          quiet: options.yes,
        })
      : { failed: 0, changed: 0, skipped: 0 };

  if (orcaProbe.status === 'changed') {
    if (options.dryRun) {
      outcome.skipped += 1;
      item('skip', 'Orca bots — dry run — nothing executed');
      detail(`would run: ${orcaProbe.command}`);
      for (const wouldLine of orcaProbe.wouldLines) detail(wouldLine);
    } else {
      const applied = await applyOrcaSetup(orcaProbe);
      if (applied.status === 'refused') {
        item('fail', `Orca bots — ${applied.message}`);
        return applied.exitCode;
      }
      if (applied.status === 'failed') {
        outcome.failed += 1;
        item('fail', 'Orca bots — failed');
        detail(applied.message);
      } else {
        item('ok', `Orca bots — done (${applied.changedCount} file(s) updated)`);
        detail(applied.command);
        for (const wroteLine of applied.wroteLines) detail(wroteLine);
        if (targets.length === 0) {
          line('');
          line(`  ${color.green('Orca bots updated.')} Run ${color.cyan('caddis status')} to confirm.`);
          return 0;
        }
      }
    }
  }

  return reportOutcome(outcome, options.dryRun);
}
