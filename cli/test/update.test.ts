import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { update } from '../src/commands/update.js';
import * as pkg from '../src/util/pkg.js';
import { captureStdout, fakeAdapter } from './helpers.js';

const CLI_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function findOrcaTemplatesDir(): string {
  const candidates = [
    path.join(CLI_ROOT, '..', 'claude-harness', 'orca'),
    path.join(CLI_ROOT, '..', 'bundles', 'antigravity-plugin', 'orca'),
    path.join(CLI_ROOT, 'bundles', 'antigravity-plugin', 'orca'),
  ];
  const found = candidates.find((dir) => existsSync(path.join(dir, 'wave-bots.json')));
  if (!found) throw new Error(`wave-bots.json not found in ${candidates.join(', ')}`);
  return found;
}

const TEMPLATES_DIR = findOrcaTemplatesDir();
const MANIFEST = JSON.parse(readFileSync(path.join(TEMPLATES_DIR, 'wave-bots.json'), 'utf8')) as {
  bots: Array<{ name: string; agent: string }>;
  groups: Array<{ name: string; members: string[] }>;
};

const FAKE_ORCA_PY = `
import json, os, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("9.9.9")
elif args[:2] == ["bot", "list"]:
    if os.environ.get("FAKE_ORCA_DOWN") == "1":
        print("runtime not reachable", file=sys.stderr)
        sys.exit(1)
    bots = json.loads(os.environ["FAKE_ORCA_BOTS"])
    print(json.dumps({"ok": True, "result": {"bots": [{"name": n, "agent": a} for n, a in bots.items()]}}))
elif args[:2] == ["bot", "item"]:
    mode = os.environ.get("FAKE_ORCA_ITEMS_MODE", "")
    bot = args[args.index("--bot") + 1]
    if mode == "fail" or os.environ.get("FAKE_ORCA_DOWN") == "1":
        print("item check error", file=sys.stderr)
        sys.exit(1)
    items = json.loads(os.environ.get("FAKE_ORCA_ITEMS", "{}")).get(bot, 0)
    print(json.dumps({"ok": True, "result": {"botName": bot, "items": [{"number": i, "status": "waiting"} for i in range(items)]}}))
else:
    sys.exit(2)
`;

describe('caddis update — Orca bot sync and wave freeze (Phase 2.3)', { timeout: 30_000 }, () => {
  let suiteDir: string;
  let orcaCmd: string;
  let runIdx = 0;
  let orcaHome: string;
  let backupDir: string;
  let capture: ReturnType<typeof captureStdout>;
  const poolVersion = '1.3.39';

  beforeAll(() => {
    suiteDir = mkdtempSync(path.join(tmpdir(), 'orca-update-suite-'));
    const fakeOrca = path.join(suiteDir, 'fake_orca.py');
    writeFileSync(fakeOrca, FAKE_ORCA_PY, 'utf8');
    const py = process.platform === 'win32' ? 'python' : 'python3';
    orcaCmd = `"${py}" "${fakeOrca}"`;
  });

  afterAll(() => {
    rmSync(suiteDir, { recursive: true, force: true });
  });

  beforeEach(() => {
    runIdx += 1;
    const caseDir = path.join(suiteDir, `case-${runIdx}`);
    orcaHome = path.join(caseDir, 'orca-home');
    backupDir = path.join(caseDir, 'backups');

    const agents: Record<string, string> = {};
    for (const bot of MANIFEST.bots) {
      agents[bot.name] = bot.agent;
      const folder = path.join(orcaHome, 'bots', bot.name);
      mkdirSync(path.join(folder, 'memory'), { recursive: true });
      writeFileSync(path.join(folder, 'SOUL.md'), `# ${bot.name}\n\nstale soul\n`, 'utf8');
      writeFileSync(path.join(folder, 'MEMORY.md'), '# Memory\n\nOne line per fact, newest first.\n', 'utf8');
      writeFileSync(path.join(folder, 'bot.json'), JSON.stringify({ name: bot.name }), 'utf8');
      writeFileSync(path.join(folder, 'AGENTS.md'), `# ${bot.name}\n`, 'utf8');
    }
    for (const group of MANIFEST.groups) {
      mkdirSync(path.join(orcaHome, 'bots', `group-${group.name}`), { recursive: true });
    }

    vi.stubEnv('FAKE_ORCA_BOTS', JSON.stringify(agents));
    vi.stubEnv('FAKE_ORCA_ITEMS', '{}');
    vi.stubEnv('FAKE_ORCA_ITEMS_MODE', '');
    vi.stubEnv('FAKE_ORCA_DOWN', '');
    capture = captureStdout();
  });

  afterEach(() => {
    capture.restore();
    vi.unstubAllEnvs();
  });

  it('runs orca-setup when bot files changed and updates SOUL.md with backup', async () => {
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    const code = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });

    const out = capture.output();
    expect(code).toBe(0);
    expect(claude.drive).toHaveBeenCalledWith('update', { dryRun: false, extras: false });
    const waveSoul = readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8');
    expect(waveSoul).toContain('Orchestrator');
    expect(waveSoul).not.toContain('stale soul');
    expect(readFileSync(path.join(backupDir, 'wave', 'SOUL.md'), 'utf8')).toContain('stale soul');
    expect(out).toContain('Orca bots');
  });

  it('runs orca-setup when bot files changed even if all agents are already current', async () => {
    const spy = vi.spyOn(pkg, 'bundleManifest').mockReturnValue({
      poolVersion,
      bundles: { 'antigravity-plugin': poolVersion },
    });
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: poolVersion },
    });

    const code = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });
    spy.mockRestore();

    expect(code).toBe(0);
    expect(claude.drive).not.toHaveBeenCalled();
    const waveSoul = readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8');
    expect(waveSoul).toContain('Orchestrator');
  });

  it('skips writing bot files on a second run when no bot files changed', async () => {
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    expect(
      await update({
        adapters: [claude],
        dryRun: false,
        yes: true,
        orcaHome,
        orcaCmd,
        orcaBackupDir: backupDir,
        orcaWorktreesRoot: 'W:/wt',
      }),
    ).toBe(0);
    expect(readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8')).toContain('Orchestrator');
    rmSync(backupDir, { recursive: true, force: true });
    capture.restore();
    capture = captureStdout();

    const code2 = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });

    const out2 = capture.output();
    expect(code2).toBe(0);
    expect(existsSync(backupDir)).toBe(false);
    expect(out2).not.toContain('WROTE ');
  });

  it('refuses during a live wave using Phase 0.4 check and changes nothing', async () => {
    vi.stubEnv('FAKE_ORCA_ITEMS', JSON.stringify({ 'wave-opus': 1 }));
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    const code = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });

    const out = capture.output();
    expect(code).toBe(3);
    expect(out).toContain('REFUSED');
    expect(out).toContain('wave-opus');
    expect(claude.drive).not.toHaveBeenCalled();
    expect(readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8')).toContain('stale soul');
  });

  it('fails closed when orca bot item list exits non-zero, and allows --force override', async () => {
    vi.stubEnv('FAKE_ORCA_ITEMS_MODE', 'fail');
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    const refused = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });
    expect(refused).toBe(3);
    expect(capture.output()).toContain('REFUSED');
    expect(claude.drive).not.toHaveBeenCalled();

    capture.restore();
    capture = captureStdout();

    const forced = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      force: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });
    expect(forced).toBe(0);
    expect(claude.drive).toHaveBeenCalled();
    expect(readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8')).toContain('Orchestrator');
  });

  it('--dry-run previews changed bot files and writes nothing', async () => {
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    const code = await update({
      adapters: [claude],
      dryRun: true,
      yes: true,
      orcaHome,
      orcaCmd,
      orcaBackupDir: backupDir,
      orcaWorktreesRoot: 'W:/wt',
    });

    const out = capture.output();
    expect(code).toBe(0);
    expect(out).toContain('WOULD update wave/SOUL.md');
    expect(readFileSync(path.join(orcaHome, 'bots', 'wave', 'SOUL.md'), 'utf8')).toContain('stale soul');
  });

  it('skips Orca cleanly when Orca bot folders do not exist on this machine', async () => {
    const emptyOrcaHome = path.join(suiteDir, 'no-orca');
    const claude = fakeAdapter({
      id: 'claude',
      name: 'Claude Code',
      agentStatus: { installed: true, version: '1.0.0' },
    });

    const code = await update({
      adapters: [claude],
      dryRun: false,
      yes: true,
      orcaHome: emptyOrcaHome,
      orcaCmd,
    });

    expect(code).toBe(0);
    expect(claude.drive).toHaveBeenCalled();
  });
});
