#!/usr/bin/env python3
"""caddis_orca_setup.py: rebuild the Orca bots on a machine from the templates in git. Only `core` is deployed:
the wave orchestrator and the four executor bots were retired on 20 Dec 2026 (templates in claude-harness/archive/orca/).

Usage:
    python "<home>/.caddis/bin/caddis_run.py" caddis_orca_setup.py [--dry-run] [--bots core]
        [--orca-home DIR] [--templates DIR] [--worktrees-root DIR] [--backup-dir DIR] [--orca CMD]

What it does, in order:
  1. Finds the Orca CLI (ORCA_CLI_COMMAND, else `orca` on PATH) and prints its version. No CLI: exit 3.
  2. Finds Orca's bot folders (`<orca-home>/bots/<name>`, default `~/.orca`). No folder: exit 3.
  3. Reads the bots Orca knows (`orca bot list --json`) and compares each bot's agent with the manifest.
  4. Picks the worktree root: --worktrees-root, else CADDIS_WORKTREE_ROOT, else caddis_worktree_root.py, else a
     generic path. It prints the root it uses.
  5. For each bot folder that exists, writes the rendered templates: SOUL.md and memory/<topic>.md are replaced
     (the old file is backed up first); MEMORY.md only gets the seed lines it does not have yet (Orca owns that
     file and puts back a line taken out any other way, so this script never removes a line).
  6. Prints the steps the Orca CLI cannot do (create a bot or a group, set a bot's model, effort or permission
     mode, sign in, connect GitHub or Slack) and the commands that check that each bot answers.

Orca writes AGENTS.md, CLAUDE.md and bot.json itself; this script never writes them.
Idempotent: a second run with the same templates writes nothing and backs up nothing.
--dry-run prints what it would write and changes nothing.

Templates: `wave-bots.json` (the bots and groups; the file name is kept from the wave days), `bots/<name>/...` (the files of each bot) and `partials/*.md`
(text shared by several bots, pulled in with {{include:<name>}}). Variables: {{WORKTREES_ROOT}}, {{BOT_NAME}},
{{AGENT}}, {{MODEL}}, {{EFFORT}}. An unknown variable or include stops the run before it writes anything.

Wave freeze: when Orca is installed and any bot in the manifest has an open item (a manifest bot that Orca does not know,
such as a retired wave bot, counts as idle) (`orca bot item list`), or that
check fails, the script exits 3 and changes no file. `--force` (owner only) skips the check.

Exit codes: 0 done (manual steps may remain), 2 bad usage or a broken template, 3 Orca or its bot folders not found,
or the wave freeze applies.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

EXIT_OK, EXIT_USAGE, EXIT_NO_ORCA = 0, 2, 3
HERE = Path(__file__).resolve().parent
MANIFEST = "wave-bots.json"
MEMORY_INDEX = "MEMORY.md"
ORCA_OWNED = frozenset({"AGENTS.md", "CLAUDE.md", "bot.json"})
INCLUDE_RE = re.compile(r"\{\{include:([a-z0-9-]+)\}\}")
VAR_RE = re.compile(r"\{\{([A-Z_]+)\}\}")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
DEFAULT_WORKTREES_ROOT = "<parent folder of the repo's main checkout>/.worktrees"
FROM_SUFFIX_RE = re.compile(r"\s+\u00b7\s+from:.*$")  # Orca appends " · from: <who>" to the memory lines it stores

try:
    import caddis_worktree_root  # the one rule for where worktrees go
except ImportError:  # a layout that does not ship the helper: the generic path stays
    caddis_worktree_root = None


class TemplateError(Exception):
    """A template names a variable or include that does not exist, or the manifest is not valid."""


@dataclass
class Report:
    dry_run: bool
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)

    def say(self, line: str) -> None:
        print(line)

    def need(self, step: str) -> None:
        if step not in self.manual:
            self.manual.append(step)


# ── templates ────────────────────────────────────────────────────────────────


def find_templates(explicit: str | None) -> Path:
    """The folder that holds wave-bots.json: --templates, then the plugin layout, then the source repo layout."""
    candidates = [Path(explicit)] if explicit else [HERE.parent / "orca", HERE.parent / "claude-harness" / "orca"]
    for folder in candidates:
        if (folder / MANIFEST).is_file():
            return folder
    raise TemplateError(f"no {MANIFEST} in: " + ", ".join(str(c) for c in candidates))


def load_manifest(templates: Path) -> dict:
    try:
        data = json.loads((templates / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TemplateError(f"cannot read {MANIFEST}: {exc}") from exc
    bots = data.get("bots")
    if not isinstance(bots, list) or not bots:
        raise TemplateError(f"{MANIFEST}: 'bots' must be a non-empty list")
    seen: set[str] = set()
    for bot in bots:
        name = bot.get("name", "")
        if not NAME_RE.fullmatch(name) or name in seen:
            raise TemplateError(f"{MANIFEST}: bad or repeated bot name {name!r}")
        for key in ("agent", "model", "effort", "permission"):
            if not isinstance(bot.get(key), str) or not bot[key]:
                raise TemplateError(f"{MANIFEST}: bot {name} needs '{key}'")
        if not (templates / "bots" / name).is_dir():
            raise TemplateError(f"no template folder bots/{name}")
        seen.add(name)
    for group in data.get("groups", []):
        if not NAME_RE.fullmatch(group.get("name", "")):
            raise TemplateError(f"{MANIFEST}: bad group name {group.get('name')!r}")
        unknown = [m for m in group.get("members", []) if m not in seen]
        if unknown:
            raise TemplateError(f"{MANIFEST}: group {group['name']} names unknown bots {unknown}")
    return data


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def render(text: str, templates: Path, variables: dict[str, str], depth: int = 0) -> str:
    """Pull in {{include:<name>}} from partials/, then fill {{VARS}}. Anything left over is an error."""
    if depth > 3:
        raise TemplateError("includes nest more than 3 deep")

    def include(match: re.Match) -> str:
        part = templates / "partials" / f"{match.group(1)}.md"
        if not part.is_file():
            raise TemplateError(f"unknown include {match.group(1)!r}")
        return render(_read_text(part), templates, variables, depth + 1).rstrip("\n")

    def variable(match: re.Match) -> str:
        if match.group(1) not in variables:
            raise TemplateError(f"unknown variable {{{{{match.group(1)}}}}}")
        return variables[match.group(1)]

    out = VAR_RE.sub(variable, INCLUDE_RE.sub(include, text))
    if depth == 0 and "{{" in out:
        raise TemplateError("a '{{' is left after rendering: " + out[out.index("{{"):][:40])
    return out


def bot_templates(templates: Path, name: str) -> list[str]:
    """The files of one bot template, as POSIX paths relative to its folder, sorted."""
    root = templates / "bots" / name
    files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    owned = [f for f in files if f in ORCA_OWNED]
    if owned:
        raise TemplateError(f"bots/{name} holds Orca-owned files {owned}: Orca writes them")
    return files


def _memory_key(line: str) -> str:
    """A memory line without Orca's trailing " · from: <who>" and with its white space normalised."""
    return " ".join(FROM_SUFFIX_RE.sub("", line.strip()).split())


def resolve_worktrees_root(explicit: str | None) -> tuple[str, str]:
    """(root, where it came from): --worktrees-root, then CADDIS_WORKTREE_ROOT, then caddis_worktree_root.py
    (for the current folder's repo, else the repo this script is in), then the generic path."""
    if explicit:
        return explicit, "--worktrees-root"
    env = os.environ.get("CADDIS_WORKTREE_ROOT", "").strip()
    if env:
        return env, "CADDIS_WORKTREE_ROOT"
    if caddis_worktree_root is not None:
        for repo in (Path.cwd(), HERE):
            try:
                return caddis_worktree_root.worktree_root(repo).as_posix(), "caddis_worktree_root.py"
            except (caddis_worktree_root.NotARepoError, OSError):
                continue
    return DEFAULT_WORKTREES_ROOT, "generic default (no repo found)"


def merge_memory(existing: str | None, rendered: str) -> str:
    """MEMORY.md: add the template's seed lines that are missing, newest first, after the header. Never remove."""
    if existing is None:
        return rendered
    existing = existing.replace("\r\n", "\n")
    lines = existing.split("\n")
    present = {_memory_key(line) for line in lines}
    missing = [s for s in rendered.split("\n") if s.startswith("- ") and _memory_key(s) not in present]
    if not missing:
        return existing
    first = next((i for i, line in enumerate(lines) if line.startswith("- ")), None)
    if first is None:
        body = existing.rstrip("\n").split("\n") if existing.strip() else []
        return "\n".join(body + missing) + "\n"
    return "\n".join(lines[:first] + missing + lines[first:])


def plan_bot(templates: Path, bot: dict, folder: Path, worktrees_root: str) -> list[tuple[str, str, str | None]]:
    """(relative path, new text, old text or None) for every file of one bot, rendered and merged."""
    variables = {"WORKTREES_ROOT": worktrees_root, "BOT_NAME": bot["name"], "AGENT": bot["agent"],
                 "MODEL": bot["model"], "EFFORT": bot["effort"]}
    out = []
    for rel in bot_templates(templates, bot["name"]):
        text = render(_read_text(templates / "bots" / bot["name"] / rel), templates, variables)
        target = folder / rel
        old = target.read_text(encoding="utf-8") if target.is_file() else None
        new = merge_memory(old, text) if rel == MEMORY_INDEX else text
        out.append((rel, new, old))
    return out


# ── Orca CLI ────────────────────────────────────────────────────────────────


# CREATE_NO_WINDOW: orca.exe is a console program. Started from a windowless parent (pythonw in the
# 15-min sync sweep task), it opens a visible console window on the desktop (owner report, 18 Dec 2026).
_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}


def orca_command(explicit: str | None) -> list[str] | None:
    raw = explicit or os.environ.get("ORCA_CLI_COMMAND", "").strip()
    if raw:
        if Path(raw).is_file():
            return [raw]
        parts = [p.strip('"') for p in shlex.split(raw, posix=os.name != "nt")]
        found = shutil.which(parts[0]) if parts else None
        return [found, *parts[1:]] if found else None
    found = shutil.which("orca")
    return [found] if found else None


def run_orca(cmd: list[str], *args: str, timeout: int = 60) -> tuple[int, str]:
    try:
        done = subprocess.run([*cmd, *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False, **_NO_WINDOW_KW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return done.returncode, done.stdout


def orca_bots(cmd: list[str]) -> dict[str, str] | None:
    """Bot name -> agent, from `orca bot list --json`; None when the Orca runtime does not answer."""
    code, out = run_orca(cmd, "bot", "list", "--json")
    if code != 0:
        return None
    try:
        bots = json.loads(out)["result"]["bots"]
        return {b["name"]: b.get("agent", "") for b in bots}
    except (ValueError, KeyError, TypeError):
        return None


def open_item_bots(cmd: list[str], names: list[str]) -> tuple[list[str], str | None]:
    """(bots with an open item, error). Uses `orca bot item list --bot <name> --json` (open items only).
    The error is "<bot>: <summary>" when a call fails, times out or prints JSON that is not ok (fail closed)."""
    busy = []
    for name in names:
        code, out = run_orca(cmd, "bot", "item", "list", "--bot", name, "--json", timeout=30)
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if code != 0 or not isinstance(data, dict) or data.get("ok") is not True:
            err = data.get("error") if isinstance(data, dict) else None
            detail = err.get("message") if isinstance(err, dict) else (out.strip().splitlines() or [""])[0]
            return busy, f"{name}: exit {code}, {str(detail)[:120] or 'no usable answer'}"
        items = data.get("result", {}).get("items") if isinstance(data.get("result"), dict) else None
        if not isinstance(items, list):
            return busy, f"{name}: no item list in the answer"
        if items:
            busy.append(name)
    return busy, None


def check_wave_freeze(
    cmd: list[str],
    bot_names: list[str],
    *,
    live: dict[str, str] | None = None,
    live_queried: bool = False,
    in_orca_setup: bool = False,
) -> str | None:
    """Phase 0.4 wave freeze: return a refusal/skip reason when any live bot has an open item or Orca cannot confirm idle."""
    if not live_queried:
        live = orca_bots(cmd)
    if live is None:
        return ("the Orca runtime does not answer, so the open items cannot be read. "
                "Start Orca, or use --force (owner only).")
    busy, error = open_item_bots(cmd, [name for name in bot_names if name in live])
    if error:
        return f"cannot read the open items ({error}). Fix Orca, or use --force (owner only)."
    if busy:
        suffix = " No file was changed." if in_orca_setup else ""
        return (f"wave freeze. These bots have an open item: {', '.join(busy)}. "
                f"Wait until they are idle, or use --force (owner only).{suffix}")
    return None


def wave_freeze_status(orca_explicit: str | None = None, templates_explicit: str | None = None) -> str | None:
    """Reusable Phase 0.4 wave-freeze check for callers outside orca-setup (such as caddis_local_sync.py).

    Returns None when Orca is not installed or every manifest bot known to Orca has 0 open items.
    Returns a reason string when Orca is installed and a bot has an open item, Orca does not answer,
    or the manifest/items cannot be read (fail closed).
    """
    cmd = orca_command(orca_explicit)
    if cmd is None:
        return None
    try:
        templates = find_templates(templates_explicit)
        manifest = load_manifest(templates)
    except TemplateError as exc:
        return f"cannot read {MANIFEST}: {exc}"
    return check_wave_freeze(cmd, [b["name"] for b in manifest["bots"]])


# ── steps ────────────────────────────────────────────────────────────────────


def create_step(bot: dict, groups: list[dict]) -> str:
    member_of = [g["name"] for g in groups if bot["name"] in g.get("members", [])]
    where = f", in group {', '.join(member_of)}" if member_of else ""
    return (f"Create bot {bot['name']} in Orca (Bots, New bot): agent {bot['agent']}, model {bot['model']}, "
            f"effort {bot['effort']}, permission {bot['permission']}{where}. Then run this script again.")


def write_files(report: Report, bot: str, folder: Path, plan, backup_dir: Path) -> None:
    for rel, new, old in plan:
        label = f"{bot}/{rel}"
        if old is not None and old.replace("\r\n", "\n") == new:
            report.unchanged.append(label)
            continue
        report.changed.append(label)
        if report.dry_run:
            report.say(f"WOULD {'update' if old is not None else 'create'} {label}")
            continue
        target = folder / rel
        if old is not None:
            backup = backup_dir / bot / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, backup)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(new)
        report.say(f"WROTE {label}" + (f" (backup: {backup_dir / bot / rel})" if old is not None else ""))


def manual_checks(report: Report, manifest: dict, wanted: list[dict]) -> None:
    """What the Orca CLI can neither set nor read. Printed on every run."""
    report.say("")
    report.say("CHECK BY HAND (the Orca CLI cannot set or read these):")
    report.say("- Orca: you are signed in (Settings, Account). The Claude Code CLI and agy are installed and signed in.")
    for bot in wanted:
        report.say(f"- {bot['name']}: Bot settings show agent {bot['agent']}, model {bot['model']}, "
                   f"effort {bot['effort']}, permission {bot['permission']}.")
        if bot.get("github"):
            report.say(f"- {bot['name']}: GitHub is connected. In that bot's chat, run: orca bot connectors --offer github")
    for group in manifest.get("groups", []):
        report.say(f"- Group {group['name']} holds: {', '.join(group.get('members', []))}.")
    report.say("- Slack is optional. In a bot's chat: orca bot connectors --offer slack")
    report.say("")
    report.say("VERIFY (each bot must answer with its role and model):")
    for bot in wanted:
        report.say(f'  orca orchestration send --to bot:{bot["name"]} --type question '
                   f'--subject "hello" --body "Hello. Confirm your role and your model in one line."')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="caddis_orca_setup.py", description="Rebuild the Orca bots (core) from templates.")
    ap.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    ap.add_argument("--bots", default="", help="comma-separated bot names (default: every bot in the manifest)")
    ap.add_argument("--orca-home", default=None, help="Orca's home folder (default: ~/.orca)")
    ap.add_argument("--templates", default=None, help="folder with wave-bots.json (default: found beside this script)")
    ap.add_argument("--worktrees-root", default=None,
                    help="worktree root written into the bot files (default: CADDIS_WORKTREE_ROOT, else the root "
                         "caddis_worktree_root.py finds, else a generic path)")
    ap.add_argument("--backup-dir", default=None, help="where old files go (default: ~/.caddis/backups/orca/<UTC time>)")
    ap.add_argument("--force", action="store_true", help="owner only: skip the freeze check (open bot items)")
    ap.add_argument("--orca", default=None, help="the Orca CLI command (default: ORCA_CLI_COMMAND, else orca)")
    a = ap.parse_args(argv)

    try:
        templates = find_templates(a.templates)
        manifest = load_manifest(templates)
    except TemplateError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE
    bots = manifest["bots"]
    names = [n.strip() for n in a.bots.split(",") if n.strip()]
    unknown = [n for n in names if n not in {b["name"] for b in bots}]
    if unknown:
        print(f"ERROR: unknown bot(s) {unknown}; the manifest has {[b['name'] for b in bots]}", file=sys.stderr)
        return EXIT_USAGE
    wanted = [b for b in bots if not names or b["name"] in names]
    report = Report(dry_run=a.dry_run)

    cmd = orca_command(a.orca)
    if cmd is None:
        print("MISSING: the Orca CLI. Install Orca, open it once, turn on its CLI, then run this again.")
        return EXIT_NO_ORCA
    _, version = run_orca(cmd, "--version")
    report.say(f"Orca CLI: {' '.join(cmd)} ({version.strip() or 'version unknown'})")
    orca_home = Path(a.orca_home).expanduser() if a.orca_home else Path.home() / ".orca"
    bots_dir = orca_home / "bots"
    if not bots_dir.is_dir():
        print(f"MISSING: {bots_dir}. Open Orca and create one bot first, then run this again.")
        return EXIT_NO_ORCA
    worktrees_root, root_source = resolve_worktrees_root(a.worktrees_root)
    report.say(f"Worktree root: {worktrees_root} ({root_source})")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = Path(a.backup_dir) if a.backup_dir else Path.home() / ".caddis" / "backups" / "orca" / stamp

    live = orca_bots(cmd)
    if not a.force:  # freeze: no setup run while a manifest bot has a live item (plan setup-simplification 0.4)
        freeze = check_wave_freeze(cmd, [b["name"] for b in bots], live=live, live_queried=True, in_orca_setup=True)
        if freeze is not None:
            print(f"REFUSED: {freeze}")
            return EXIT_NO_ORCA
    if live is None:
        report.need("Start Orca (open the app or run orca serve), then run this again to check each bot's agent.")
    for group in manifest.get("groups", []):
        if not (bots_dir / f"group-{group['name']}").is_dir():
            report.need(f"Create group {group['name']} in Orca with: {', '.join(group.get('members', []))}.")

    try:
        plans = []
        for bot in wanted:
            folder = bots_dir / bot["name"]
            if not folder.is_dir() or (live is not None and bot["name"] not in live):
                report.need(create_step(bot, manifest.get("groups", [])))
                continue
            if live is not None and live[bot["name"]] != bot["agent"]:
                report.need(f"Set bot {bot['name']} to agent {bot['agent']} in Orca (it runs {live[bot['name']]}).")
            plans.append((bot["name"], folder, plan_bot(templates, bot, folder, worktrees_root)))
    except TemplateError as exc:  # nothing is written before every template renders
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE
    for name, folder, plan in plans:
        write_files(report, name, folder, plan, backup_dir)

    if report.manual:
        report.say("")
        report.say("MANUAL (do these in Orca):")
        for step in report.manual:
            report.say(f"- {step}")
    manual_checks(report, manifest, wanted)
    verb = "would change" if a.dry_run else "changed"
    report.say(f"\nRESULT: {verb} {len(report.changed)}, unchanged {len(report.unchanged)}, manual {len(report.manual)}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
