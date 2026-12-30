/**
 * @caddis/cli — the cross-agent front door for the caddis dev harness.
 *
 * Commands lazy-import their implementation so `caddis --help` and a cold
 * `npx` run pay for the parser only.
 */
import { Command, Option } from 'commander';
import { AGENT_IDS, selectAdapters } from './agents/index.js';
import type { AgentAdapter } from './agents/index.js';
import { color, errorLine } from './util/log.js';
import { packageInfo } from './util/pkg.js';

interface GlobalFlags {
  dryRun?: boolean;
  yes?: boolean;
  agent?: string[];
  updateNotifier?: boolean;
}

const pkg = packageInfo();
const program = new Command();

/**
 * The global flags are registered on the root AND on every subcommand.
 * Commander scopes options to the command they are declared on, so declaring
 * them only on the root makes `caddis update --dry-run` — the order everyone
 * actually types — an "unknown option" error. Declaring them in both places
 * and merging accepts either position.
 */
function withGlobalFlags(command: Command): Command {
  return command
    .option('--dry-run', 'show what would run; change nothing')
    .option('-y, --yes', 'assume yes; never prompt (CI)')
    .addOption(new Option('-a, --agent <name...>', `limit to specific agents (${AGENT_IDS.join(', ')})`))
    .option('--no-update-notifier', 'do not check npm for a newer @caddis/cli');
}

/** Subcommand flags win where set; the root supplies the rest. */
function mergeFlags(local: GlobalFlags): Required<Pick<GlobalFlags, 'dryRun' | 'yes'>> & GlobalFlags {
  const root = program.opts<GlobalFlags>();
  return {
    dryRun: local.dryRun === true || root.dryRun === true,
    yes: local.yes === true || root.yes === true,
    agent: local.agent ?? root.agent,
    updateNotifier: local.updateNotifier !== false && root.updateNotifier !== false,
  };
}

withGlobalFlags(program)
  .name('caddis')
  .description(
    'Install, update and diagnose the caddis dev harness across every coding agent you use.\n' +
      "caddis drives each agent's OWN installer — it never replaces them.",
  )
  .version(pkg.version, '-v, --version', 'print the CLI version')
  .showHelpAfterError();

withGlobalFlags(program.command('setup').alias('init'))
  .description('set up this machine: config check, plugin install, sync task, agy rules (safe to run again)')
  .option('--extras', 'also install the optional caddis-extras long-tail skills', false)
  .action(async (options: GlobalFlags & { extras?: boolean }) => {
    const flags = mergeFlags(options);
    const { init } = await import('./commands/init.js');
    finish(
      await init({
        adapters: resolveAdapters(flags),
        dryRun: flags.dryRun,
        yes: flags.yes,
        extras: options.extras === true,
      }),
    );
  });

withGlobalFlags(program.command('keys'))
  .description('set up provider API keys for the model lanes (GLM, DeepSeek)')
  .option('--check', 'validate configured keys and exit non-zero on failure; never prompts', false)
  .action(async (options: GlobalFlags & { check?: boolean }) => {
    const flags = mergeFlags(options);
    const { keys } = await import('./commands/keys.js');
    process.exitCode = await keys({
      check: options.check === true,
      dryRun: flags.dryRun,
      yes: flags.yes,
    });
  });

withGlobalFlags(program.command('update'))
  .description('update every detected agent to the caddis version shipped in this CLI')
  .option('-f, --force', 're-drive agents that already report the shipped version', false)
  .option('--extras', 'also install the optional caddis-extras long-tail skills', false)
  .action(async (options: GlobalFlags & { force?: boolean; extras?: boolean }) => {
    const flags = mergeFlags(options);
    const { update } = await import('./commands/update.js');
    finish(
      await update({
        adapters: resolveAdapters(flags),
        dryRun: flags.dryRun,
        yes: flags.yes,
        force: options.force === true,
        extras: options.extras === true,
      }),
    );
  });

withGlobalFlags(program.command('doctor'))
  .description('full health report: every agent, its caddis version, drift, and the fix')
  .option('--strict', 'exit 1 when anything needs attention (CI)', false)
  .option('--json', 'machine-readable output', false)
  .action(async (options: GlobalFlags & { strict?: boolean; json?: boolean }) => {
    const flags = mergeFlags(options);
    const { doctor } = await import('./commands/doctor.js');
    finish(await doctor({ adapters: resolveAdapters(flags), strict: options.strict, json: options.json }));
  });

withGlobalFlags(program.command('status'))
  .description('compact table: cli version, pool version, per-agent version, drift')
  .option('--json', 'machine-readable output', false)
  .action(async (options: GlobalFlags & { json?: boolean }) => {
    const flags = mergeFlags(options);
    const { status } = await import('./commands/status.js');
    finish(await status({ adapters: resolveAdapters(flags), json: options.json }));
  });

program
  .command('inbox')
  .description('one list of what waits for you, in all repos')
  .action(async () => {
    const { inbox } = await import('./commands/inbox.js');
    finish(await inbox());
  });

const email = program
  .command('email')
  .description('one-time setup and check for the send-email skill (Microsoft Graph or SMTP)');

withGlobalFlags(email.command('setup'))
  .description('guided setup: ask a few questions, write ~/.caddis/email.toml (and email.env), then check it')
  .option('--provider <name>', 'graph (default) or smtp')
  .option('--sender <address>', 'the mailbox mail is sent from')
  .option('--env-file <path>', 'an existing env file that holds the secrets (key names are checked, values never shown)')
  .option('--tenant-id <guid>', 'graph: the Entra tenant ID')
  .option('--client-id <guid>', 'graph: the app (client) ID')
  .option('--smtp-host <host>', 'smtp: the server host')
  .option('--smtp-security <mode>', 'smtp: starttls, ssl or none')
  .option('--smtp-port <port>', 'smtp: the port (default by security)')
  .option('--smtp-username <name>', 'smtp: the login name (empty if no login)')
  .option('-f, --force', 'replace an existing email.toml / email.env without asking', false)
  .option('--no-check', 'do not run the check after writing')
  .addHelpText(
    'after',
    `
The secret is never a flag, so it never lands in shell history. A script sets it in the environment:
  CADDIS_EMAIL_CLIENT_SECRET   graph client secret
  CADDIS_EMAIL_SMTP_PASSWORD   smtp password
or points --env-file at a file that holds it. With --yes nothing is asked: a missing value is an error.`,
  )
  .action(
    async (
      options: GlobalFlags & {
        provider?: string;
        sender?: string;
        envFile?: string;
        tenantId?: string;
        clientId?: string;
        smtpHost?: string;
        smtpSecurity?: string;
        smtpPort?: string;
        smtpUsername?: string;
        force?: boolean;
        check?: boolean;
      },
    ) => {
      const flags = mergeFlags(options);
      const { emailSetup } = await import('./commands/email.js');
      finish(
        await emailSetup({
          provider: options.provider,
          sender: options.sender,
          envFile: options.envFile,
          tenantId: options.tenantId,
          clientId: options.clientId,
          smtpHost: options.smtpHost,
          smtpSecurity: options.smtpSecurity,
          smtpPort: options.smtpPort,
          smtpUsername: options.smtpUsername,
          yes: flags.yes,
          force: options.force === true,
          dryRun: flags.dryRun,
          noCheck: options.check === false,
        }),
      );
    },
  );

email
  .command('check')
  .description('check the email setup: runs the skill script with --check (sends nothing, prints no secret)')
  .action(async () => {
    const { emailCheck } = await import('./commands/email.js');
    finish(await emailCheck());
  });

const hub = program.command('hub').description('the local caddis hub web server (this computer only)');

hub
  .command('start')
  .description('start the hub in the background (hidden)')
  .action(async () => {
    const { hubStart } = await import('./commands/hub.js');
    finish(await hubStart());
  });

hub
  .command('stop')
  .description('stop the running hub')
  .action(async () => {
    const { hubStop } = await import('./commands/hub.js');
    finish(await hubStop());
  });

hub
  .command('status')
  .description('is the hub running: port, pid, versions, uptime (exit 1 when down)')
  .option('--json', 'machine-readable output', false)
  .action(async (options: { json?: boolean }) => {
    const { hubStatus } = await import('./commands/hub.js');
    finish(await hubStatus({ json: options.json === true }));
  });

hub
  .command('open')
  .description('open the hub in your browser with a one-time login code')
  .option('--print', 'only print the login URL; open no browser (the desktop app uses it)', false)
  .action(async (options: { print?: boolean }) => {
    const { hubOpen } = await import('./commands/hub.js');
    finish(await hubOpen(options.print === true ? { opener: async () => true } : {}));
  });

hub
  .command('serve')
  .description('run the hub in the foreground (used by start and the logon task)')
  .action(async () => {
    const { hubServe } = await import('./commands/hub.js');
    finish(await hubServe());
  });

hub
  .command('export')
  .description('build the static roadmap page for GitHub Pages: roadmap data only, privacy scan (exit 3 on a hit)')
  .option('--repo <path>', 'the git checkout with .caddis/roadmaps or .caddis/plans')
  .option('--out <dir>', 'the folder to write (emptied only if empty or made by this command)')
  .option('--github <owner/repo>', 'the public GitHub repo, for the PR links')
  .option('--commit <sha>', 'the commit the page is built from (cut to 7 hex)')
  .option('--label <text>', 'extra text for the banner')
  .option('--check <dir>', 'scan an already built folder and do nothing else')
  .option('--prs <file>', 'open PRs as JSON from gh pr list --json number,headRefName,isDraft,isCrossRepository,updatedAt; shows plan progress from PR branches')
  .action(async (options: { repo?: string; out?: string; github?: string; commit?: string; label?: string; check?: string; prs?: string }) => {
    const { hubExport } = await import('./hub/export/export.js');
    finish(await hubExport(options));
  });

hub
  .command('autostart <action>')
  .description('start the hub at logon: enable, disable or status (per user, opt-in)')
  .action(async (action: string) => {
    const { hubAutostart } = await import('./commands/hub.js');
    finish(await hubAutostart(action));
  });

program.addHelpText(
  'after',
  `
${color.bold('Examples')}
  $ npx @caddis/cli setup           set up this machine (alias: init)
  $ caddis doctor                   what is installed where, and what to do about it
  $ caddis update --dry-run         preview the exact vendor commands
  $ caddis update --agent agy       update just one agent
  $ caddis init --extras            add the optional caddis-extras skill library
  $ caddis doctor --strict          exit non-zero on drift (CI)

${color.bold('Supported agents')}
  claude    Claude Code       via its plugin marketplace
  agy       Antigravity       via the caddis bundle shipped in this package
                              (--extras adds caddis-extras; already-installed
                               extras is kept current automatically)
  codex     Codex             detected only — config merge lands in v0.2
  copilot   GitHub Copilot    detected only — config merge lands in v0.2
`,
);

function resolveAdapters(flags: GlobalFlags): AgentAdapter[] {
  try {
    return selectAdapters(flags.agent);
  } catch (error) {
    errorLine(error instanceof Error ? error.message : String(error));
    process.exit(2);
  }
}

function finish(code: number): void {
  process.exitCode = code;
}

/**
 * Nudge when a newer CLI exists. Fails silently and never blocks: a broken
 * registry lookup must not stop `caddis doctor` from working offline.
 */
async function maybeNotify(enabled: boolean): Promise<void> {
  if (!enabled || process.env.NO_UPDATE_NOTIFIER || process.env.CI) return;
  try {
    const { default: updateNotifier } = await import('update-notifier');
    updateNotifier({
      pkg: { name: pkg.name, version: pkg.version },
      updateCheckInterval: 1000 * 60 * 60 * 24,
    }).notify({ isGlobal: true, defer: true });
  } catch {
    /* never block on the notifier */
  }
}

async function main(): Promise<void> {
  // Bare `caddis` is the discovery path — show status, not a usage error.
  if (process.argv.slice(2).length === 0) {
    const { status } = await import('./commands/status.js');
    finish(await status({ adapters: selectAdapters() }));
    await maybeNotify(true);
    return;
  }

  await program.parseAsync(process.argv);
  await maybeNotify(program.opts<GlobalFlags>().updateNotifier !== false);
}

main().catch((error: unknown) => {
  errorLine(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
