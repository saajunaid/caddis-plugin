---
name: orca-setup
description: Rebuild the wave Orca bots (wave plus the four executors) on this machine from the templates in caddis
---

# /orca-setup — rebuild the wave bots in Orca

Set up the wave bots on a new machine, or bring their files back to the templates in caddis. `wave` is the
orchestrator. Four executor bots do the phases: `wave-opus` (Claude Opus), `wave-sonnet` (Claude Sonnet),
`wave-carbon` (agy Carbon) and `wave-neon` (agy Neon). They are in the Orca group `wave-bots`.

The script `scripts/caddis_orca_setup.py` does the work. This command only runs it and explains what is left.

## Wave freeze

Do not run this command or the script while any wave bot has a live item. Do not edit a SOUL, a MEMORY file or a
global rule in that time either. The script checks `orca bot item list` for every bot in `wave-bots.json` and
exits 3 with no file changed when one has an open item, or when the check fails. Only the owner uses `--force`.

## What the script does and does not do

- It writes each bot's `SOUL.md` and `memory/<topic>.md` from the templates. It backs up the old file first.
- It only adds missing seed lines to `MEMORY.md`. It never removes a line: Orca owns that file.
- It never writes `AGENTS.md`, `CLAUDE.md` or `bot.json`. Orca writes them.
- It cannot create a bot or a group, set a bot's model, effort or permission mode, sign in, or connect GitHub or
  Slack. The Orca CLI has no command for these. The script prints them as manual steps.
- A second run changes nothing. The templates hold no secrets, accounts or machine paths.

## Step 1 — find the script

Resolve the script path:
- Plugin install: `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.252/scripts/caddis_orca_setup.py`
- harness (caddis) checkout: `scripts/caddis_orca_setup.py`

The templates ship beside it: `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.252/orca/` in the plugin, `claude-harness/orca/` in a checkout.

## Step 2 — dry run first

```
python "<resolved-path>" --dry-run $ARGUMENTS
```

Show the output as it is. It lists each file it would create or update, the manual steps, and the checks.
- Exit 3 with `REFUSED`: the wave freeze applies. Show the line and stop. Never add `--force`.
- Exit 3 otherwise: Orca or its bot folders are missing. Tell the user to install Orca, open it once and create one bot.
  Stop.
- Exit 2: a template or an argument is wrong. Show the error. Stop.

## Step 3 — create what is missing in Orca

For each `MANUAL` line, tell the user to do it in the Orca window (Bots, New bot; or the group menu). Use the
agent, model, effort and permission the line names. The script cannot do these steps. Never open the Orca
window yourself.

## Step 4 — write the files

Ask the user once: "Write the bot files now? Old files go to the backup folder." On yes, run:

```
python "<resolved-path>" $ARGUMENTS
```

Pass `--worktrees-root DIR` when this machine keeps worktrees in a fixed folder. Without it the script uses
`CADDIS_WORKTREE_ROOT`, else a generic path. Pass `--backup-dir DIR` to choose the backup folder (default:
`~/.caddis/backups/orca/<UTC time>`).

## Step 5 — check by hand

Read the `CHECK BY HAND` lines to the user. These need the Orca window or a bot's chat:
- the bot's agent, model, effort and permission in its settings;
- GitHub connected for each bot (in that bot's chat: `orca bot connectors --offer github`);
- the members of the group `wave-bots`;
- the sign-ins: Orca, Claude Code and agy.

## Step 6 — verify each bot

Run the `VERIFY` commands the script printed (one `orca orchestration send ... --type question` per bot). Each
bot answers with its role and model. Read the answers with `orca bot chats --bot <name>`. A bot that does not
answer in a few minutes may wait on a permission prompt or a sign-in: tell the user which one.

## Notes

- Change a bot's rules in the templates, in git, then run this command again. An edit made only in
  `~/.orca/bots/<name>/SOUL.md` is lost at the next run (it is in the backup folder).
- The rules shared by every wave bot are in one file, `orca/partials/shared-rules.md`. Executor rules are in
  `orca/partials/executor-rules.md`.
- Executors run tests in a heavy slot (`caddis_heavy_slot.py run --slots 2 -- <command>`), so at most 2 test
  runs go at once on a shared machine.
