"""Runner: start one fresh headless session per phase, until a stop. Plan mode runs an approved plan; roadmap mode runs
the next batches of a roadmap. `roadmap-run.ps1` is a thin shim over this file.

Every phase (plan caddis-autopilot, Phase 4): the runner reads the plan from origin/<default>, so an owner edit that
merged during a run counts from the next phase on. It makes a branch in its own worktree and starts ONE session there
through the governor (Claude or agy), with the resume prompt and `CADDIS_HEADLESS=1`. The session commits, sets its
Tracker row done and writes the relay; it never pushes. The relay's status line decides: CONTINUE goes on, any other
line stops. A relay the session did not change is `FAILED no relay written`. Then the runner itself runs the tests
(`[lanes] gate_cmds`, else pytest on the test files the branch changed; CI runs the full suite) and one review by
another vendor (`oss_review.py --author <engine>`; none for a tier 0 diff). Red tests or a blocking finding start a
fix session. A session that changed the plan's goal, risk, database, PROD or cost lines stops the phase: the owner
decides. Else the runner pushes the branch, opens the PR, turns auto-merge on for exactly the reviewed head
(`gh pr merge --auto --match-head-commit`: the GitHub merge queue merges it, only in a repo that has one) and posts
the review record. It never merges by itself, never approves PROD and never raises a cap.

Brakes. `<runner folder>/brakes.json` counts over every run of the same plan or roadmap: 3 tries (sessions) per phase,
hours, and money: Claude USD, the EUR of the agy usage counter, and the reviews, added as one number. A session's
whole budget is counted before it starts, so a killed runner never counts too little; a killed agy session is read
from agy's own conversation database. The owner gives a new budget: a higher cap, or that file deleted. Also: a STOP
file, a session cap per run, the usage limit of the engine (a recorded stop; a person starts again), and the night
(22:00-07:00 local time): no session starts then without `--night-ok <date>`. An agy session gets 60 minutes; longer
only with `--session-timeout-min` from the owner.

Plan mode (`--plan <slug>`): the first Tracker row of `.caddis/plans/<slug>.md` on origin that is not done. The phase's
`**Model:**` line names engine and model when no flag does. The runner waits for each merge, then goes on. A PR that is
still open at the wait limit stops `BLOCKED waiting for merge`; the next start resumes from `waiting.json`. A phase that
a live session holds (contract C3, `.caddis/session-state/*.live.json`), that another runner holds, or that is for the
owner or the cloud is not run. Local files: `.caddis/plans/.local/<slug>/` (log, STOP, review reports).

Roadmap mode (`--roadmap <slug>`) runs `.caddis/roadmaps/<slug>/roadmap.md` as it is on origin; the log and STOP file are
in `.caddis/roadmaps/<slug>/.local/`. It refuses to start (exit 3, before the lock) on a host that is not the roadmap's
`Runner host`. Each iteration: `caddis_roadmap.next_batch`; none is `BLOCKED nothing ready` (exit 1). `next` and the
batch claim in the lock happen under one repo-level claim lock, so two runners never choose the same batch. A phase
whose `**Lane:**` line is not this engine, or that has none, gets an `owner-gate` blocker and is skipped. A `todo`
milestone is set `in-progress`. After publishing, the runner writes a persistent claim for the phase and stops `BLOCKED
waiting for merge <plan>#<phase> <url>`; the recheck task restarts it once the PR merged. The restart checks the merged
roadmap against the text taken at publish time, rolls the milestone up, removes the claim and the branch, and goes on.
A relay `STATUS: OWNER-GATE <r>` becomes an `owner-gate` blocker, `STATUS: BLOCKED <r>` an `external` one, and the loop
goes on; three phases in a row with no newly closed row is `BLOCKED stuck`.

Roadmap docs PRs: every roadmap write (`set`, `block`, `rollup`) runs `caddis_roadmap.py` without `--merge` and opens one
docs PR. The runner records the wait (`roadmap-waiting.json`, and the origin text before the write in
`roadmap-waiting.md`), turns auto-merge on, and reads the PR state (`gh api`, never CI) every 60 s for up to 45 min.
Merged: the edit is expected and the run goes on. Else it stops: `BLOCKED waiting for roadmap merge` and `BLOCKED
auto-merge not on` (both restartable once merged), or `BLOCKED roadmap PR closed without a merge` (the owner decides).
A start with a recorded wait reads that PR first; `--accept-roadmap` is the owner's way out of a refused one.

Snapshot guard: one baseline across the whole run. The Milestones and Blockers tables, the `Runner host` line and the
`**Exit setup:**` line are frozen. Every origin read is compared with the previous one: allowed are the exact edits the
runner made and recorded for that read, plus merged status-PR changes by someone else that pass R3 points 3-5 and do
not touch a milestone the runner works on or depends on (`foreign_change_refusals`). Anything else stops the run
`FAILED roadmap changed`. The runner never passes `--by-owner`.

A headless session at the context stop line ends `STATUS: BLOCKED context <n>`: the runner starts a fresh session for
the same phase, on the same branch in the same worktree (one more try).

Runner state: `<git common dir>/caddis-runner/<roadmap|plan>-<slug>/` (lock, last stop, options, brakes, branches,
worktree, waits); shared at the top level: `claims/` and `claim.lock`. The worktree is `<worktree root>/<repo>/
caddis-<roadmap|plan>-<slug>-<repo tag>` (`caddis_worktree_root.py`); it goes when the work is finished and it is clean.
Around every session the runner hashes its own folder and its own claims; a change there is `FAILED runner state
changed`. Sessions are cooperative: this catches mistakes, it is not a security boundary.

Lock: `runner.lock` holds `{"host", "pid", "started_utc", "batch", "max_hours"}`. On this host a lock is stale when its
pid is not running or was reused; another host's when it is older than its own `max_hours` plus 1 h. A stale lock is
removed with a toast; a live lock is exit 3. The holder records `running` as its last stop at once, with its launch
options, and its real last stop at the end; an unexpected exception records `FAILED crash: <type>` and re-raises.
`roadmap-recheck.ps1` restarts the runner only when `--last-stop` says so, with the recorded options clamped to the
built-in caps (`--restart-args`).

On every stop: one Windows toast, and the push-notification fallback when the last session did not report `PUSH-SENT`.
One JSON line per session, test run, review and stop goes to `<local>/runner.jsonl`. Every output passes through
`caddis_redact` first.

Exit codes: 0 the plan is finished, stopped at a status the session wrote (plan mode: OWNER-GATE, BLOCKED), or at a
STOP file after a session; 1 any FAILED or BLOCKED stop or cap; 3 never started (lock, STOP file, no governor, night,
no merge queue, another host, a plan that is held or not approved); 4 bad input.

Engines: `claude` is built and live-tested. `agy` and `codex` are command-line adapters with unit tests only.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

_HERE = Path(__file__).resolve().parent
try:
    import caddis_exit
except ModuleNotFoundError as exc:
    if exc.name != "caddis_exit":
        raise
    sys.path.insert(0, str(_HERE))
    sys.path.insert(0, str(_HERE.parent / "claude-harness" / "scripts"))
    import caddis_exit

import caddis_created  # noqa: E402
import caddis_gate  # noqa: E402
import caddis_lanes  # noqa: E402
import caddis_notify  # noqa: E402
import caddis_redact  # noqa: E402
import caddis_run  # noqa: E402
import caddis_roadmap  # noqa: E402
import caddis_spend  # noqa: E402
import caddis_status  # noqa: E402
import caddis_worktree_root  # noqa: E402
import caddis_worktree_safety  # noqa: E402
import caddis_workstreams  # noqa: E402

# timeout_min: the time limit of one session when the owner sets none (longer: --session-timeout-min).
ENGINES: dict[str, dict] = {
    "claude": {"live_tested": True, "default_model": "opus", "limit_key": "claude", "timeout_min": 120.0},
    "agy": {"live_tested": False, "default_model": "gemini-4-carbon-high", "limit_key": "agy", "timeout_min": 60.0},
    "codex": {"live_tested": False, "default_model": "gpt-5", "limit_key": "codex-sol", "timeout_min": 120.0},
}
PROMPT_ON_STDIN = {"claude"}
STUCK_SESSIONS = 3
TRIES = 3  # sessions per phase, over every run (brakes.json); the owner decides after that
NIGHT_START_H, NIGHT_END_H = 22, 7  # local time: no session starts in between without the owner's --night-ok <date>
GIT_TIMEOUT_S = 10 * 60  # a local git command (a new worktree of a large repo is the slowest)
TESTS_TIMEOUT_S = 30 * 60
REVIEW_TIMEOUT_S = 60 * 60
REVIEW_USD = 5.0  # counted for a review whose cost cannot be read (Claude, DeepSeek, GLM); agy reviews are in the log
_CONTEXT_RE = re.compile(r"context\b")
PLAN_PROMPT_NAME = "plan-resume-prompt.md"
# CLAUDE_CODE_FORK_SUBAGENT=0: since 2.1.302 fork subagents are on by default in `claude -p`. A fork can run in the
# background, and a print-mode session can end before it finishes, so its work is lost; the session prompt already
# asks for foreground work only. Normal subagents stay available.
HEADLESS_ENV = {"CADDIS_HEADLESS": "1", "CLAUDE_CODE_FORK_SUBAGENT": "0"}
# Robustness #4: what a session never gets. The publish tokens (the same list as caddis_lanes.LANE_SECRET_VARS), the
# runner publish step's marker, and the guard kill switch (the guard denies push, merge and publish headless).
SESSION_SECRET_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN",
                       "CADDIS_ALLOW_PUBLISH", "CADDIS_GUARD_DISABLED")
SESSION_NO_PROMPT_ENV = {"GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0"}
# Layer 3 for claude sessions. Not a boundary: Claude Code matches a rule against the raw command string, so
# `git "push"` or `bash -c "git push"` passes it (#65, 18 Oct). The boundary is layer 1 (session_env: no token) and
# layer 2 (the guard denies push, merge and publish when CADDIS_HEADLESS=1). With those, bypassPermissions is
# acceptable for implementers: they need a shell and the write tools, and on native Windows there is no sandbox.
SESSION_DENY_RULES = ("Bash(git push:*)", "Bash(gh pr merge:*)", "Bash(gh pr create:*)", "Bash(gh release:*)",
                      "Bash(gh api:*)", "Bash(npm publish:*)")
ROADMAP_WRITE_TIMEOUT_S = (caddis_roadmap.MERGE_CHAIN_TIMEOUT + caddis_roadmap.EXIT_SETUP_TIMEOUT
                           + caddis_roadmap.EXIT_CHECK_TIMEOUT + 600)  # a backstop: every call inside is bounded
RUNNING = "running"  # the last-stop record while a runner holds the lock; a killed run leaves it (needs the owner)
GH_STOP_PREFIX = "BLOCKED gh cannot see"  # a gh error at a restart: waiting.json stays, a later tick may resume
RESTARTABLE_STOP = "BLOCKED nothing ready"  # restartable once a blocker cleared
WAITING_PREFIX = "BLOCKED waiting for merge"  # restartable once its PR merged
ROADMAP_WAIT_PREFIX = "BLOCKED waiting for roadmap merge"  # the docs PR is still open; restartable once merged
AUTO_FAILED_PREFIX = "BLOCKED auto-merge not on"  # gh refused it; restartable once the PR merged
NIGHT_PREFIX = "BLOCKED night"  # restartable by day
USAGE_STOP = "BLOCKED usage limit"  # the engine's own limit (session, week); a person starts again
# The blocker rollup writes: its stable prefix, then (since caddis-robustness Phase 7) `: ` and the output tail. The
# lookahead caps the WHOLE reason at caddis_roadmap.REASON_CELL_CHARS, the same cap blocker_reason applies, so the
# tail may hold REASON_CELL_CHARS - len(prefix) - len(": ") characters at most.
ROLLUP_BLOCK_RE = (rf"(?=[ -~]{{1,{caddis_roadmap.REASON_CELL_CHARS}}}\Z)" + caddis_roadmap.ROLLUP_PREFIX_RE.pattern
                   + r"(: [ -~]+)?")
ROLLUP_NOT_RUN = "BLOCKED rollup not run"  # rollup exit 3 (exit check, Exit setup, git or lock); the owner decides
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
_PHASE_HEAD_RE = re.compile(r"^ {0,3}#{2,4}\s+Phase\s+(\d+)\b", re.IGNORECASE)
_HEAD_RE = re.compile(r"^ {0,3}#{1,6}\s")
_LANE_TOOL_RE = re.compile(r"^\W*([A-Za-z][A-Za-z0-9_-]*)")
_NOT_RUNNER_LANE_RE = re.compile(r"cloud|owner", re.IGNORECASE)
_ENGINE_RE = re.compile(r"\b(?:(agy|gemini)|claude|opus|sonnet|haiku|fable)\b")
_MODEL_RES = {"agy": re.compile(r"\bgemini-[\w.\[\]-]+"),
              "claude": re.compile(r"\bclaude-[\w.\[\]-]+|\b(?:opus|sonnet|haiku|fable)\b")}
_OWNER_HEAD_RE = re.compile(r"\b(?:goal|decisions?|budget)\b", re.IGNORECASE)
_OWNER_LINE_RE = re.compile(r"^\W*(?i:goal|risk|type|db|budget|executor|model|lane)\b[^:]*:|\bPROD\b|\b(?:EUR|USD)\b|[€$]\s?\d")


@dataclass
class Caps:
    max_hours: float = 10.0
    max_sessions: int = 12
    session_timeout_min: float | None = None  # None: ENGINES[engine]["timeout_min"]
    max_usd_per_session: float = 25.0
    max_usd_total: float = 150.0


def night_of(moment: datetime) -> str | None:
    """The night that holds `moment` (local time), named by the date of its evening; None by day."""
    local = moment.astimezone()
    if NIGHT_END_H <= local.hour < NIGHT_START_H:
        return None
    return (local - timedelta(days=1 if local.hour < NIGHT_END_H else 0)).date().isoformat()


def _usd(value: float) -> str:
    return f"{round(value, 2):g}"


def headless_env(base: dict | None = None) -> dict:
    """A copy of the environment with CADDIS_HEADLESS=1: headless detection cannot see a process started in a fresh
    console, so every session and every caddis_roadmap.py call the runner starts carries the marker."""
    env = dict(os.environ if base is None else base)
    env.update(HEADLESS_ENV)
    # One level deeper for every session it starts. main() refuses to start past the limit (robustness #19).
    env[caddis_spend.HEADLESS_DEPTH_VAR] = str(caddis_spend.headless_depth(env) + 1)
    return env


def session_env(base: dict | None = None) -> dict:
    """The environment of a session (and of the review child, whose reviewer sessions inherit it): headless_env with
    no publish credential (SESSION_SECRET_VARS) and no credential prompt. A session can be prompt-injected through a
    plan or a diff; the runner pushes, opens the PR and merges by itself, with its own login (runner_env)."""
    env = headless_env(base)
    for name in SESSION_SECRET_VARS:
        env.pop(name, None)
    env.update(SESSION_NO_PROMPT_ENV)
    return env


def runner_env() -> dict:
    """The environment of the runner's own caddis_roadmap.py children (writes, merge chain): headless_env
    plus the runner's gh login. Never given to a session."""
    env = headless_env()
    env.update(caddis_roadmap.AUTH_ENV)
    return env


def build_command(engine: str, model: str, prompt: str, *, usd: float, timeout_min: float,
                  governor: Sequence[str], engine_cmd: Sequence[str] | None = None,
                  worktree: Path | str | None = None) -> list[str]:
    """The full command line for one session: the governor prefix, then the engine's print-mode call.

    `claude` gets its prompt on stdin, not as an argument (PROMPT_ON_STDIN): on Windows `claude` is an npm `.cmd`
    shim, and cmd.exe cuts a multi-line argument at its first newline, which drops the rest of the prompt and every
    argument after it.

    Every engine gets its permission mode on the command line (robustness #19), none is left to a settings file or
    a default that a new version may change: `claude` bypassPermissions (with the deny rules), `agy` accept-edits
    plus --dangerously-skip-permissions (as the lanes do; a print session cannot answer a prompt), `codex` the
    workspace-write sandbox confined to `worktree` with `-C` (as the lanes do; the session's own folder, default
    the current one). The boundary is the same for all three: no publish token (session_env) and the guard."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine {engine!r}; known: {', '.join(ENGINES)}")
    exe = list(engine_cmd) if engine_cmd else [engine]
    if engine == "claude":
        # The mode is explicit: since Claude Code 2.1.302 a headless run with no mode starts in `default` (third-party
        # providers) and no longer in auto mode, so a machine without `defaultMode` in its settings would stop at
        # every permission prompt. The session runs in its own worktree under the governor, and the guard still runs.
        # The deny rules are an extra only (SESSION_DENY_RULES); the token-free env and the guard are the boundary.
        tail = [*exe, "-p", "--disallowedTools", *SESSION_DENY_RULES, "--permission-mode", "bypassPermissions",
                "--model", model, "--output-format", "json", "--max-budget-usd", _usd(usd)]
    elif engine == "agy":  # probe 5: --model must come before --print
        tail = [*exe, "--model", model, "--mode", "accept-edits", "--dangerously-skip-permissions",
                "--print", prompt, "--output-format", "json", "--print-timeout", f"{max(1, int(timeout_min))}m"]
    else:
        tail = [*exe, "exec", "--model", model, "-s", "workspace-write", "-C", str(worktree or "."), "--json", prompt]
    return [*governor, *tail]


def default_governor() -> list[str] | None:
    """`caddis_governor.py exec --scope session --`, preferring the admin-installed copy (as caddis-run.ps1 does)."""
    installed = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "caddis" / "caddis_governor.py"
    for gov in (installed, _HERE / "caddis_governor.py",
                _HERE.parent / "claude-harness" / "scripts" / "caddis_governor.py"):
        if gov.is_file():
            return [sys.executable, str(gov), "exec", "--scope", "session", "--"]
    return None


def default_roadmap_cmd() -> list[str]:
    return [sys.executable, str(_HERE / "caddis_roadmap.py")]


def default_review_cmd() -> list[str]:
    """`oss_review.py`: beside this file in the installed plugin, in `.github/tools/` in the source repo."""
    beside = _HERE / "oss_review.py"
    return [sys.executable, str(beside if beside.is_file() else _HERE.parent / ".github" / "tools" / "oss_review.py")]


def find_prompt_template(name: str = PLAN_PROMPT_NAME) -> Path | None:
    for assets in (_HERE.parent / ".github" / "skills" / "workflow" / "roadmap" / "assets",
                   _HERE.parent / "skills" / "roadmap" / "assets"):
        if (assets / name).is_file():
            return assets / name
    return None


def _local_dir(repo: Path, kind: str, slug: str) -> Path:
    """The runner's local folder: plan `.caddis/plans/.local/<slug>`, roadmap `.caddis/roadmaps/<slug>/.local`."""
    if kind == "plan":
        return Path(repo) / ".caddis" / "plans" / ".local" / slug
    if kind == "roadmap":
        return Path(repo) / ".caddis" / "roadmaps" / slug / ".local"
    raise ValueError(f"unknown target kind {kind!r}")


def _ensure_local(path: Path) -> Path:
    """Create the local folder. A plan's `.caddis/plans/.local/` and a roadmap's `.local/` get a `.gitignore` of `*`
    when they have none (the repo's own `.gitignore` may not cover them)."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if path.parent.name == ".local" and path.parent.parent.name == "plans":
        gitignore = path.parent / ".gitignore"
    elif path.name == ".local" and path.parent.parent.name == "roadmaps":
        gitignore = path / ".gitignore"
    else:
        return path
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    return path


@dataclass
class Target:
    """What the runner runs: a plain plan (plan mode) or a roadmap (roadmap mode)."""
    kind: str  # "plan" | "roadmap"
    slug: str
    local: Path  # runner.jsonl, STOP, the review reports


def render_prompt(template: Path, slug: str, phase: int | None = None) -> str:
    """The template body with `{{slug}}`, `{{phase}}` (empty when None) and `{{run}}` (`python "<home>/.caddis/bin/
    caddis_run.py"`, the stable launcher: an app repo has no caddis `scripts/`, and a versioned plugin path is gone
    after the next update, while a runner session can outlive it) filled in."""
    text = template.read_text(encoding="utf-8")
    _meta, body = caddis_workstreams.split_document(text)
    for key, value in (("{{slug}}", slug), ("{{phase}}", "" if phase is None else str(phase)),
                       ("{{run}}", caddis_run.stable_prefix())):
        body = body.replace(key, value)
    return body.strip() + "\n"


# -- session output ---------------------------------------------------------------------------------------------------


def parse_result(stdout: str) -> dict | None:
    text = (stdout or "").strip()
    candidates = [text] + [line for line in reversed(text.splitlines()) if line.lstrip().startswith("{")]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _agy_engine_model(repo: Path) -> str:
    """`<agy model>-high`: the `[lanes.models] agy` pin in `<repo>/.caddis/config.toml` when set, else the default
    agy model as `agy models` offers it here (see caddis_lanes.resolve_models)."""
    try:
        return caddis_lanes.resolve_models(caddis_lanes.load_lanes_config(repo))["agy"] + "-high"
    except Exception:  # the config is bad: the display default
        return ENGINES["agy"]["default_model"]


def usage_limited(engine: str, text: str) -> bool:
    patterns = caddis_lanes.BUDGET_PATTERNS.get(ENGINES[engine]["limit_key"], ())
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def _read_relay(repo: Path, slug: str) -> tuple[str, str | None]:
    """The plan's relay text and hash; an unsafe relay path (a symlink, an escape) counts as no relay, never a crash."""
    try:
        return caddis_workstreams.read_relay(repo, slug)
    except (ValueError, OSError) as exc:  # OSError: the relay path is a folder or locked - still no crash
        print(f"caddis_roadmap_run: relay not read: {exc}", file=sys.stderr)
        return "", None


def _cost(result: dict | None) -> float | None:
    """The session's `total_cost_usd`; None when it cannot be read (the runner then counts the whole budget)."""
    value = (result or {}).get("total_cost_usd")
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < float("inf")
    return float(value) if ok else None


# -- plan text --------------------------------------------------------------------------------------------------------


def phase_line(plan_text: str, phase: int, name: str) -> str | None:
    """The text of the `**<name>:**` line (Lane, Executor, Model) in the section of the `Phase <n>` heading (until the
    next heading of the same or a higher level), or None when the phase has no such line. Fenced code is skipped."""
    wanted = re.compile(rf"^\s*\*\*{name}:\*\*\s*(.*?)\s*$")
    level = 0  # the open phase heading's level; 0 = not inside the phase
    for line in caddis_roadmap._mask_fences(plan_text.splitlines()):
        head = _HEAD_RE.match(line)
        if head:
            this_level = _head_level(line)
            phase_head = _PHASE_HEAD_RE.match(line)
            if phase_head:
                level = this_level if int(phase_head.group(1)) == phase else 0
            elif level and this_level <= level:
                level = 0
            continue
        match = wanted.match(line) if level else None
        if match:
            return match.group(1)
    return None


def _head_level(line: str) -> int:
    return len(line.lstrip(" ")) - len(line.lstrip(" ").lstrip("#"))


def phase_engine(repo: Path, plan_text: str, phase: int, engine: str | None = None,
                 model: str | None = None) -> tuple[str, str]:
    """(engine, model) for a plan-mode phase: the flags first, then the phase's Model line, then its Lane line."""
    line = (phase_line(plan_text, phase, "Model") or "").lower()
    first = _ENGINE_RE.search(line)  # the first one named; a fallback may follow it
    named = None if first is None else "agy" if first.group(1) else "claude"
    exact = _MODEL_RES[named].search(line) if named else None
    if named is None:
        lane = _LANE_TOOL_RE.match(phase_line(plan_text, phase, "Lane") or "")
        named = lane.group(1).lower() if lane and lane.group(1).lower() in ENGINES else None
    engine = engine or named or "claude"
    if model is None and engine == named and exact:
        model = exact.group(0)
    return engine, model or default_model(repo, engine)


def default_model(repo: Path, engine: str) -> str:
    return _agy_engine_model(repo) if engine == "agy" else ENGINES[engine]["default_model"]


def _tracker_done(plan_text: str, phase: int) -> bool:
    return caddis_roadmap._is_done_status(caddis_roadmap.parse_tracker(plan_text).get(phase, ""))


def next_plan_phase(plan_text: str, slug: str) -> int | None:
    """The first Tracker row that is not done; None when every row is. _Stop for a row the runner cannot run."""
    rows = {pid: row for pid, row in caddis_gate._tracker_rows(plan_text).items() if pid.strip("-: ")}
    if not rows:
        raise _Stop(f"BLOCKED plan {slug} has no Tracker table the runner can read", caddis_exit.BLOCKED)
    for pid, (cell, _line) in rows.items():
        state = caddis_status.status_state(cell)
        if state in ("done", "moved") or cell.strip().lower().startswith(("not-needed", "not needed")):
            continue
        if not pid.isdigit():
            raise _Stop(f"BLOCKED Tracker row {pid} of {slug}: the runner takes only whole phase numbers",
                        caddis_exit.BLOCKED)
        if state == "blocked":
            raise _Stop(f"BLOCKED {slug}#{pid} in the Tracker: {' '.join(cell.split())[:100]}", caddis_exit.BLOCKED)
        return int(pid)
    return None


def plan_owner_lines(plan_text: str) -> Counter:
    """The plan lines only the owner may change: the sections Goal, Decisions and Budget, the lines Risk, Type, DB,
    Budget, Executor, Model and Lane, and every line that names PROD or money. The Tracker is the session's own."""
    out: Counter = Counter()
    owner = tracker = 0  # the level of the open owner section, of the open Tracker section; 0 = none
    lines = plan_text.splitlines()
    for line, unfenced in zip(lines, caddis_roadmap._mask_fences(lines)):  # a `#` comment in code is no heading
        if _HEAD_RE.match(unfenced):
            level = _head_level(line)
            owner = 0 if owner and level <= owner else owner
            tracker = 0 if tracker and level <= tracker else tracker
            named = _OWNER_HEAD_RE.search(line) and not _PHASE_HEAD_RE.match(line)
            owner = owner or (level if named else 0)
            tracker = tracker or (level if "tracker" in line.lower() else 0)
        if line.strip() and not tracker and (owner or _OWNER_LINE_RE.search(line)):
            out[" ".join(line.split())] += 1
    return out


def lane_runs_here(lane: str, engine: str) -> bool:
    """True when the runner may run a phase with this Lane: its first word names this engine, and it names neither
    a cloud session nor the owner. Anything else (another tool, no tool named) is not the runner's (fail closed)."""
    if _NOT_RUNNER_LANE_RE.search(lane):
        return False
    match = _LANE_TOOL_RE.match(lane)
    return bool(match) and match.group(1).lower() == engine


# -- roadmap mode helpers ---------------------------------------------------------------------------------------------


def _milestone_cells(ms: "caddis_roadmap.Milestone") -> list:
    return [ms.id, ms.name, list(ms.phases), list(ms.depends), ms.exit_check, ms.status, ms.owner, ms.target]


def _guard_items(before: "caddis_roadmap.Roadmap", after: "caddis_roadmap.Roadmap",
                 edits: Sequence[tuple] = ()) -> list[tuple[str | None, str]]:
    """`(milestone_id_or_None, change_text)` for every difference between two origin reads that `edits` do not explain."""
    cols = caddis_roadmap.MILESTONE_COLS
    rows = {ms.id: _milestone_cells(ms) for ms in before.milestones}
    blockers = Counter(b.key for b in before.blockers)
    patterns: list[tuple[str, str, str]] = []
    for edit in edits:
        if edit[0] == "status" and edit[1] in rows:
            rows[edit[1]][cols.index("Status")] = edit[2]
        elif edit[0] == "blocker":
            _kind, mid, btype, reason = edit
            if not any(k[0] == mid and k[1] == btype and k[2] == reason for k in blockers):
                blockers[(mid, btype, reason, "")] += 1
        elif edit[0] == "blocker-like":
            patterns.append(tuple(edit[1:]))
    items: list[tuple[str | None, str]] = []
    if after.runner_host != before.runner_host:
        items.append((None, "Runner host changed"))
    if after.exit_setup != before.exit_setup:  # a command rollup runs unattended, like an Exit check
        items.append((None, "Exit setup changed"))
    if after.check_shell != before.check_shell:  # how rollup runs those commands
        items.append((None, "Check shell changed"))
    now = {ms.id: _milestone_cells(ms) for ms in after.milestones}
    items += [(mid, f"{mid} milestone removed") for mid in rows if mid not in now]
    items += [(mid, f"{mid} milestone added") for mid in now if mid not in rows]
    for mid in (m for m in rows if m in now):
        changed = [col for col, old, new in zip(cols, rows[mid], now[mid]) if old != new]
        if changed:
            items.append((mid, f"{mid} {', '.join(changed)} changed"))
    kept_before = [ms.id for ms in before.milestones if ms.id in now]
    kept_after = [ms.id for ms in after.milestones if ms.id in rows]
    if kept_before != kept_after:
        items.append((None, "milestone rows reordered"))
    found = Counter(b.key for b in after.blockers)
    for key, n in sorted((blockers - found).items()):
        items.append((key[0], f"{key[0]} {key[1]} blocker removed ({key[2]})" + (f" x{n}" if n > 1 else "")))
    for key, n in sorted((found - blockers).items()):
        for _ in range(n):
            match = next((p for p in patterns if p[0] == key[0] and p[1] == key[1] and not key[3]
                          and re.fullmatch(p[2], key[2])), None)
            if match is not None:
                patterns.remove(match)
            else:
                items.append((key[0], f"{key[0]} {key[1]} blocker added ({key[2]})"))
    return items


def roadmap_guard(before: "caddis_roadmap.Roadmap", after: "caddis_roadmap.Roadmap",
                  edits: Sequence[tuple] = ()) -> list[str]:
    """Every difference between two origin reads that the runner's own recorded `edits` do not explain.

    The Milestones and Blockers tables, the `Runner host` line and the `**Exit setup:**` line are frozen: every cell
    of every milestone row, the row order, and the multiset of blocker rows. `edits` are what the runner itself wrote since `before`:
    `("status", mid, value)`, `("blocker", mid, type, reason)` (a row with no Check; nothing when the same
    milestone, type and reason exist, as `caddis_roadmap.add_blocker` does), and `("blocker-like", mid, type,
    regex)` (one added row whose reason matches, for the blocker a rollup writes)."""
    return [text for _, text in _guard_items(before, after, edits)]


def foreign_change_refusals(before_text: str, after_text: str, before: "caddis_roadmap.Roadmap",
                            after: "caddis_roadmap.Roadmap", edits: Sequence[tuple] = (),
                            guarded: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Refusals (`[]` = accept) for unexplained differences between two origin reads (`_guard_items` non-empty).

    D7 (item 3): accept only when (a) no line outside the Milestones and Blockers rows changed, (b) R3 points 4 and 5
    pass on the before/after roadmaps (and no runner-added owner-gate row was removed), and (c) no unexplained change
    touches a guarded milestone (`guarded`) or has no milestone id (`None`)."""
    items = _guard_items(before, after, edits)
    if not items:
        return []
    if before.errors or after.errors:
        return [f"roadmap parse error: {(before.errors or after.errors)[0]}"]
    refusals: list[str] = []
    if caddis_roadmap._non_row_lines(before_text, before) != caddis_roadmap._non_row_lines(after_text, after):
        refusals.append("a line outside the tables changed")
    bad4, bad5, _done = caddis_roadmap._points_4_and_5(before, after)
    refusals.extend(bad4)
    refusals.extend(bad5)
    for mid, text in items:
        if mid is None:
            refusals.append(text)
        elif mid in guarded:
            refusals.append(f"{text} (the runner works on {mid})")
        elif " owner-gate blocker removed (" in text:
            refusals.append(text)
    return refusals


def _done_phases(snap: "caddis_roadmap.Snapshot", plan: str) -> int:
    rows = snap.phases.tracker(plan) or {}
    return sum(1 for cell in rows.values() if caddis_roadmap._is_done_status(cell))


def _origin_plan(repo: Path, branch: str, plan: str) -> str | None:
    """The plan on `origin/<branch>` as last fetched, from its path or done/; None when it is in neither."""
    for path in _plan_files(plan):
        text = caddis_roadmap.show(repo, branch, path)
        if text is not None:
            return text
    return None


def _plan_files(plan: str) -> tuple[str, str]:
    """Where a plan lives in the repo: `.caddis/plans/<plan>.md`, or `done/<plan>.md` there after tidy moved it."""
    return f".caddis/plans/{plan}.md", f".caddis/plans/done/{plan}.md"


def _working_plan(cwd: Path, plan: str) -> tuple[Path | None, str]:
    """The plan in a checkout: its path and text; (None, "") when neither path is readable."""
    for path in (Path(cwd) / name for name in _plan_files(plan)):
        with contextlib.suppress(OSError):
            return path, path.read_text(encoding="utf-8")
    return None, ""


def _status_line(repo: Path, slug: str) -> str:
    try:
        return caddis_roadmap.status(repo, slug)["line"]
    except Exception as exc:  # the stop must still notify
        return f"status not read: {type(exc).__name__}"


# -- the lock ---------------------------------------------------------------------------------------------------------


def _tmp_beside(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{uuid.uuid4().hex}.tmp")
    tmp.write_bytes(text.encode("utf-8"))  # bytes: a saved roadmap keeps its line endings, and its hash
    return tmp


def _create_with(path: Path, text: str) -> None:
    """Create `path` holding `text` in one step (a reader never sees it empty); FileExistsError when it exists.
    A temp file in the same folder is hard-linked to the name (the link fails when the name exists)."""
    tmp = _tmp_beside(path, text)
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise
    except PermissionError as exc:
        if not caddis_roadmap._WINDOWS:
            raise
        # Windows refuses while the old lock's delete is still pending: the name is taken, for now.
        raise FileExistsError(str(path)) from exc
    except OSError:  # no hard links on this file system: O_EXCL, then the text
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    finally:
        tmp.unlink(missing_ok=True)


def _replace_with(path: Path, text: str) -> None:
    """Rewrite `path` with a temp file in the same folder and os.replace (a reader sees the old or the new text)."""
    tmp = _tmp_beside(path, text)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class _RunnerLock:
    """The runner lock: JSON `{"host", "pid", "started_utc", "batch", "max_hours"}`, created with O_EXCL, in
    `<git common dir>/caddis-runner/<kind>-<slug>/` (every worktree sees it; outside a git repo, the local folder).

    A stale lock (caddis_roadmap.runner_lock_stale: judged with the `max_hours` the lock itself records) is removed
    under the repo-level claim lock, then the create is tried again."""

    def __init__(self, path: Path, max_hours: float, batch: str = "", claim_path: Path | None = None):
        self.path, self.max_hours = Path(path), max_hours
        self.claim_path = claim_path  # takeovers of a stale lock happen under this repo-level lock
        self.text: str | None = None
        self.holder = {"host": socket.gethostname(), "pid": os.getpid(),
                       "started_utc": _iso(datetime.now(timezone.utc)), "batch": batch, "max_hours": max_hours}

    def acquire(self, on_stale: Callable[[str], None], claim_held: bool = False) -> None:
        """`claim_held`: the caller already holds claim.lock (plan mode): the stale takeover must not take it again."""
        for attempt in range(3):
            text = json.dumps(self.holder)
            try:
                _create_with(self.path, text)
            except FileExistsError:
                if attempt < 2 and self._take_stale(on_stale, claim_held):
                    continue
                raise _Stop(f"BLOCKED another runner holds {self.path} (live; delete it only when no runner runs)",
                            caddis_exit.NOT_RUN, push=False) from None
            self.text = text
            return
        raise _Stop(f"BLOCKED another runner holds {self.path}", caddis_exit.NOT_RUN, push=False)

    def _take_stale(self, on_stale: Callable[[str], None], claim_held: bool = False) -> bool:
        """Serialised under the claim lock: of several contenders on one stale lock, one takes it over."""
        try:
            with (contextlib.nullcontext() if claim_held or self.claim_path is None
                  else caddis_roadmap._Lock(self.claim_path, timeout=caddis_roadmap.CLAIM_TIMEOUT)):
                try:
                    judged = self.path.read_bytes()
                except FileNotFoundError:
                    return True
                stale = caddis_roadmap.runner_lock_stale(self.path)
                if stale is None:
                    return True  # gone between the read and the judgement: free, try the create again
                if not stale:
                    return False  # live: a contender before us won
                self.path.unlink(missing_ok=True)
        except caddis_roadmap.RoadmapError:
            return False
        on_stale(f"removed a stale runner lock {self.path}: {judged.decode('utf-8', 'replace')[:200]}")
        return True

    def set_batch(self, batch: str) -> None:
        self.holder["batch"] = batch
        text = json.dumps(self.holder)
        try:
            _replace_with(self.path, text)
            self.text = text
        except OSError as exc:  # other runners could not see the batch: never run it unclaimed
            raise _Stop(f"BLOCKED claim not written: {batch} ({type(exc).__name__})", caddis_exit.BLOCKED) from None

    def release(self) -> None:
        try:
            if self.text is not None and self.path.read_text(encoding="utf-8") == self.text:
                self.path.unlink()
        except OSError:
            pass


def runner_lock_file(repo: Path, kind: str, slug: str) -> Path:
    """The runner lock path: in the git common dir, or the local folder outside a git repo."""
    return caddis_roadmap.runner_lock_path(repo, kind, slug) or _local_dir(repo, kind, slug) / "runner.lock"


def last_stop_file(repo: Path, kind: str, slug: str) -> Path:
    return caddis_roadmap.last_stop_path(repo, kind, slug) or _local_dir(repo, kind, slug) / "last-stop.json"


@contextlib.contextmanager
def _claim(repo: Path):
    """One repo-level lock around `next` plus the batch claim (and plan mode's holder check plus its lock), so two
    runners cannot choose the same batch. Outside a git repo there is nothing to share it with."""
    path = caddis_roadmap.claim_lock_path(repo)
    if path is None:
        yield
        return
    try:
        lock = caddis_roadmap._Lock(path, timeout=caddis_roadmap.CLAIM_TIMEOUT)
        lock.__enter__()
    except caddis_roadmap.RoadmapError as exc:
        raise _Stop(f"BLOCKED claim lock busy: {exc}", caddis_exit.BLOCKED) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _holder_of(repo: Path, slug: str, own_lock: Path) -> str | None:
    """Who else holds a phase of this plan: another live runner lock, or the claim of a phase whose PR waits for a
    merge. This plan runner's own claims do not count."""
    for batch, holder in caddis_roadmap.live_runner_holders(repo, exclude=own_lock).items():
        claim = holder.get("kind") == "claim"
        if caddis_roadmap.match_ref(batch) != slug or claim and _read_record(claim_file(repo, batch)).get("plan") == slug:
            continue
        what = "its claim: its PR waits for a merge" if claim else "its runner lock"
        return f"BLOCKED {holder.get('holder')} holds {batch} ({what})"
    return None


def _session_holder(repo: Path, ref: str) -> str | None:
    """The live file of a session that holds phase `ref` (plan caddis-autopilot, contracts C2 and C3): its process
    runs and started at `pid_started`. A missing or damaged file holds nothing."""
    base = caddis_roadmap.runner_state_dir(repo)
    notes = [] if base is None else sorted((base.parent.parent / ".caddis" / "session-state").glob("*.live.json"))
    for path in notes:
        note = _read_record(path)
        pid = note.get("pid")
        if note.get("holds") != ref or type(pid) is not int or not caddis_roadmap._pid_alive(pid):
            continue
        born, started = caddis_roadmap.process_start_time(pid), caddis_roadmap._parse_utc(note.get("pid_started"))
        if (born is None or started is None
                or abs((born - started).total_seconds()) <= caddis_roadmap.PID_START_TOLERANCE_S):
            return path.name
    return None


def _read_record(path: Path) -> dict:
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


class GhError(caddis_roadmap.RoadmapError):
    """gh could not answer (not installed, no login, 401/404, bad output): an error, never "not merged"."""


GH_ACCOUNT = {"name": None}  # the account the runner's gh calls use (GH_TOKEN set from it), None: the active one


def use_gh_account(account: str | None) -> str | None:
    """Make every gh call of this process (through caddis_roadmap._quiet_env) and of its caddis_roadmap.py children
    (runner_env) use `account`: GH_TOKEN from `gh auth token -u <account>`, held in caddis_roadmap.AUTH_ENV, never in
    os.environ, so no session inherits it. None keeps the environment / active account. Returns the value set, so
    it can be masked; GhError when gh cannot give it."""
    GH_ACCOUNT["name"] = account or None
    if not account:
        caddis_roadmap.AUTH_ENV.pop("GH_TOKEN", None)
        return None
    try:
        proc = subprocess.run(["gh", "auth", "token", "-u", account], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                              timeout=caddis_roadmap.GH_TIMEOUT, **_NO_WINDOW_KW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhError(f"gh cannot give a login for account {account}: {type(exc).__name__}",
                      caddis_exit.BLOCKED) from None
    gh_auth = (proc.stdout or "").strip()
    if proc.returncode != 0 or not gh_auth:
        raise GhError(f"gh has no login for account {account}", caddis_exit.BLOCKED)
    caddis_roadmap.AUTH_ENV["GH_TOKEN"] = gh_auth
    return gh_auth


def _gh_who() -> str:
    return GH_ACCOUNT["name"] or "(the active gh account)"


def _gh(gh_repo: str, *args: str) -> str:
    """stdout of `gh <args>` (about `gh_repo`). GhError when gh is missing, has no login, times out or refuses."""
    try:
        proc = caddis_roadmap.run_bounded(["gh", *args], caddis_roadmap.GH_TIMEOUT, f"gh {args[0]}")
    except (OSError, caddis_roadmap.RoadmapError) as exc:
        raise GhError(f"gh cannot see {gh_repo} with account {_gh_who()}: {type(exc).__name__}",
                      caddis_exit.BLOCKED) from None
    if proc.returncode != 0:
        tail = " ".join((proc.stderr or proc.stdout or "").split())[:160]
        raise GhError(f"gh cannot see {gh_repo} with account {_gh_who()}: {tail}", caddis_exit.BLOCKED)
    return proc.stdout


def _gh_repo_or_error(repo: Path) -> str:
    gh_repo = caddis_roadmap.gh_repo_of(repo)
    if gh_repo is None:
        raise GhError("origin is not a GitHub remote", caddis_exit.NOT_RUN)
    return gh_repo


def _pr_ref(url: str) -> tuple[str, int]:
    match = re.search(r"github\.com/([^/]+/[^/]+)/pull/(\d+)$", url or "")
    if not match:
        raise GhError(f"not a GitHub PR url: {url}", caddis_exit.BLOCKED)
    return match.group(1), int(match.group(2))


def default_pr_state(repo: Path, url: str) -> str:
    """`"merged"`, `"closed"` (without a merge) or `"open"`, as GitHub says. GhError when it cannot answer: an error is
    never "not merged"."""
    gh_repo, number = _pr_ref(url)
    try:
        doc = json.loads(_gh(gh_repo, "api", f"repos/{gh_repo}/pulls/{number}"))
        return "merged" if doc.get("merged") is True else "closed" if doc.get("state") == "closed" else "open"
    except (ValueError, AttributeError):
        raise GhError(f"gh gave no PR document for {url}", caddis_exit.BLOCKED) from None


def default_merge_queue(repo: Path) -> bool:
    """True when the default branch has a merge queue. Without one `gh pr merge --auto` can merge a PR at once."""
    gh_repo = _gh_repo_or_error(repo)
    try:
        rules = json.loads(_gh(gh_repo, "api", f"repos/{gh_repo}/rules/branches/{caddis_roadmap.default_branch(repo)}"))
        return any(rule.get("type") == "merge_queue" for rule in rules)
    except (ValueError, AttributeError, TypeError):
        raise GhError(f"gh gave no branch rules for {gh_repo}", caddis_exit.BLOCKED) from None


def default_automerge(repo: Path, url: str, head: str, reviewer: str | None = None) -> None:
    """The record of the review the runner ran (`caddis_gate.py review-record`, which also re-runs review-check), then
    auto-merge on, for exactly `head`: the merge queue merges the PR when its required checks pass. GhError when gh
    refuses auto-merge; a record that is not posted is printed, and the PR then waits for one."""
    gh_repo, number = _pr_ref(url)
    if not re.fullmatch(r"[0-9a-f]{40,64}", head or ""):
        raise GhError(f"no head SHA for {url}", caddis_exit.BLOCKED)
    if not default_merge_queue(repo):
        raise GhError(f"{gh_repo} has no merge queue: auto-merge could merge at once", caddis_exit.BLOCKED)
    if reviewer:
        def bounded(argv: list[str]) -> tuple[int, str, str]:  # with the runner's own gh login
            try:
                proc = caddis_roadmap.run_bounded(argv, caddis_roadmap.GH_TIMEOUT, argv[0])
            except (OSError, caddis_roadmap.RoadmapError) as exc:
                return 1, "", str(exc)
            return proc.returncode, proc.stdout, proc.stderr
        caddis_gate.review_record(gh_repo, number, reviewer, "CLEAN", head=head, repo_root=repo, run=bounded,
                                  summary="Run by caddis_roadmap_run.py before the PR.")
    _gh(gh_repo, "pr", "merge", str(number), "--repo", gh_repo, "--auto", "--squash", "--match-head-commit", head)


# CREATE_NO_WINDOW: started from a windowless parent (a scheduled task), a console program opens a visible window.
_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}
ROADMAP_MERGE_WAIT_S = 45 * 60  # a roadmap docs PR; a phase PR (its CI is longer) gets PHASE_WAIT_FACTOR times that
PHASE_WAIT_FACTOR = 4
ROADMAP_MERGE_POLL_S = 60


def await_merge(url: str, *, state: Callable[[str], str], deadline_s: float, clock: Callable[[], float],
                sleep: Callable[[float], None], stop_file: Callable[[], bool],
                poll_s: float = ROADMAP_MERGE_POLL_S) -> str:
    """Poll `state(url)` until `"merged"`, `"closed"`, `stop_file()`, or `deadline_s` (`"open"`). A `GhError` passes."""
    while True:
        if stop_file():
            return "stop-file"
        s = state(url)
        if s in ("merged", "closed"):
            return s
        now = clock()
        if now >= deadline_s:
            return "open"
        sleep(min(poll_s, max(0.0, deadline_s - now)))


def last_stop_restartable(repo: Path, roadmap: str, pr_state: Callable[[Path, str], str] | None = None,
                          now: datetime | None = None) -> tuple[bool, str]:
    """(may the recheck task restart the runner, why). Yes after no recorded stop or `BLOCKED nothing ready` (then
    only when recheck cleared a blocker), by day after a `BLOCKED night` stop, and after a stop that waits for a PR
    (`BLOCKED waiting for merge`, `BLOCKED waiting for roadmap merge`, `BLOCKED auto-merge not on`, a gh error) once
    GitHub says that PR merged. The why then starts with `day:` or `merged:` (no cleared blocker is needed). Read only:
    no fetch, no ref or file changes. Everything else, `running` and every brake included, needs the owner."""
    repo = Path(repo)
    path = last_stop_file(repo, "roadmap", roadmap)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True, "no recorded stop"
    except (OSError, ValueError) as exc:
        return False, f"last stop not readable ({type(exc).__name__}); the owner decides"
    if not isinstance(record, dict):
        return False, "last stop not readable (not an object); the owner decides"
    reason = str(record.get("reason"))
    if reason == RESTARTABLE_STOP:
        held = [h for h in record.get("held") or [] if isinstance(h, dict) and h.get("ref")]
        if held:  # skipped only because another runner held them: free now?
            live = caddis_roadmap.live_runner_batches(repo, exclude=runner_lock_file(repo, "roadmap", roadmap))
            held_plans = {caddis_roadmap.match_ref(b) for b in live}
            if not any(caddis_roadmap.match_ref(h["ref"]) in held_plans for h in held):
                return True, "freed: " + ", ".join(h["ref"] for h in held)
        ready = _rollup_ready_without_fetch(repo, roadmap)
        if ready:  # a milestone waits only for its rollup (its blocker went): restart, no cleared blocker needed
            return True, "rollup-ready: " + ", ".join(ready)
        return True, f"last stop: {reason}"
    if reason.startswith(NIGHT_PREFIX):
        night = night_of(now or datetime.now(timezone.utc))
        return (False, f"night {night}: no session starts") if night else (True, f"day: last stop: {reason}")
    docs, phase = _read_record(roadmap_wait_files(repo, roadmap)[0]), _read_record(_state_file(repo, roadmap, "waiting"))
    waits = ((docs, "url", "roadmap PR", (ROADMAP_WAIT_PREFIX, AUTO_FAILED_PREFIX, GH_STOP_PREFIX)),
             (phase, "pr", str(phase.get("ref", "")), (WAITING_PREFIX, AUTO_FAILED_PREFIX, GH_STOP_PREFIX)))
    for waiting, key, what, prefixes in waits:
        if not waiting or not reason.startswith(prefixes):
            continue
        url = str(waiting.get(key, ""))
        try:
            state = (pr_state or default_pr_state)(repo, url)  # gh only
        except Exception as exc:  # gh missing, 401, 404: an error, never "not merged"
            return False, f"gh error: {str(exc).splitlines()[0] if str(exc) else type(exc).__name__}"
        if state == "merged":
            return True, f"merged: {what} {url}"
        if state == "closed":  # the runner's start cleans it up
            return False, f"last stop needs the owner: the PR closed without a merge: {what} {url}"
        return False, f"waiting for merge: {what} {url}"
    if reason == RUNNING:
        return False, ("last stop needs the owner: running (a runner is running, or it was killed without a stop: "
                       "a crash, a reboot)")
    return False, f"last stop needs the owner: {reason} (exit {record.get('exit')})"


# -- the runner -------------------------------------------------------------------------------------------------------


class _Stop(Exception):
    def __init__(self, reason: str, code: int, *, push: bool = True, from_relay: bool = False,
                 status: tuple[str, str] | None = None, detail: str | None = None, record: dict | None = None):
        super().__init__(reason)
        self.reason, self.code, self.push, self.from_relay = reason, code, push, from_relay
        self.status, self.detail, self.record = status, detail, record or {}


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class _Ctx:
    """One run: its options, its seams (tests pass fakes) and its brakes."""
    repo: Path
    target: Target
    caps: Caps
    engine: str  # plan mode: set again for each phase (phase_engine)
    model: str
    governor: Sequence[str]
    home: Path
    now: Callable[[], datetime]
    clock: Callable[[], float]
    toast: Callable[[str, str], int]
    push: Callable[[str], int]
    masks: list[str]
    engine_cmd: Sequence[str] | None = None
    review_cmd: Sequence[str] = field(default_factory=default_review_cmd)
    publish: Callable[..., str] | None = None
    pr_state: Callable[[Path, str], str] = default_pr_state
    automerge: Callable[..., None] = default_automerge
    merge_queue: Callable[[Path], bool] = default_merge_queue
    delete_remote_branch: Callable[[Path, str], None] | None = None
    sleep: Callable[[float], None] = time.sleep
    merge_wait_s: float = ROADMAP_MERGE_WAIT_S
    worktree_root: Path | None = None
    after_session: Callable[[int], None] | None = None
    night_ok: str | None = None  # the night (night_of) the owner said yes to
    gh_account: str | None = None  # recorded in the launch options; recheck restarts with it
    last_stop: Path | None = None  # set once this run holds the lock: only the holder records its last stop
    written_claims: list = field(default_factory=list)  # claims this run wrote (removed again if it crashes)
    relay_slug: str | None = None  # the plan whose relay a stop quotes, and the worktree that holds it
    wt: Path | None = None
    pushed: bool = False  # the last session said PUSH-SENT
    sessions: int = 0  # of this run; the brakes below count over every run (brakes.json)
    start: float = 0.0
    used_s: float = 0.0  # hours of earlier runs
    spent: float = 0.0
    tries: dict[str, int] = field(default_factory=dict)

    @property
    def log_path(self) -> Path:
        return self.target.local / "runner.jsonl"

    def state_file(self, name: str) -> Path:
        return _state_file(self.repo, self.target.slug, name, self.target.kind)

    def log(self, record: dict) -> None:
        _ensure_local(self.target.local)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(caddis_redact.redact_obj(record, self.masks), ensure_ascii=False) + "\n")

    def stop_file(self) -> bool:
        return (self.home / ".caddis" / "STOP").exists() or (self.target.local / "STOP").exists()

    def elapsed(self) -> float:
        return self.used_s + self.clock() - self.start

    def load_brakes(self) -> None:
        """What earlier runs used. A file that cannot be read stops: it must never read as "nothing used"."""
        path = self.state_file("brakes")
        if not path.exists():
            return
        try:
            record = _read_record(path)
            self.spent, self.used_s = float(record["money"]), float(record["seconds"])
            self.tries = {str(ref): int(n) for ref, n in record["tries"].items()}
            if not (self.spent >= 0 and self.used_s >= 0):
                raise ValueError("a negative or bad number")
        except (KeyError, TypeError, ValueError, AttributeError):
            self.spent = self.used_s = 0.0
            raise _Stop(f"FAILED {path} is not readable: the owner decides (delete it for a new budget)",
                        caddis_exit.BLOCKED) from None

    def save_brakes(self, money: float = 0.0, seconds: float = 0.0) -> None:
        """`money` and `seconds`: the whole budget of a session that starts now, so a killed runner counts enough."""
        try:
            _replace_with(self.state_file("brakes"), json.dumps(
                {"money": round(self.spent + money, 4), "seconds": round(self.elapsed() + seconds),
                 "tries": self.tries}))
        except OSError as exc:
            raise _Stop(f"BLOCKED brakes not written ({type(exc).__name__})", caddis_exit.BLOCKED) from None

    def checks(self, session: bool = False, caps: bool = True) -> None:
        """Raise _Stop for the first reason not to go on; `session`: not to start another session. `caps=False`: only
        a STOP file, so that merged work is tidied up and a finished target is seen after the caps are used."""
        budget = f"; the owner gives a higher cap, or deletes {self.state_file('brakes')} for a new budget"
        if self.stop_file():
            raise _Stop("STOP file", caddis_exit.CLEAN if self.sessions else caddis_exit.NOT_RUN, push=False)
        if not caps:
            return
        if session:
            night = night_of(self.now())
            if night and night != self.night_ok:
                raise _Stop(f"{NIGHT_PREFIX}: no session starts 22:00-07:00 without --night-ok {night}",
                            caddis_exit.BLOCKED)
            if self.sessions >= self.caps.max_sessions:
                raise _Stop(f"cap: sessions {self.caps.max_sessions}", caddis_exit.BLOCKED)
        if self.elapsed() >= self.caps.max_hours * 3600:
            raise _Stop(f"cap: hours {self.elapsed() / 3600:.2f} of {self.caps.max_hours:g}{budget}", caddis_exit.BLOCKED)
        if self.spent >= self.caps.max_usd_total:
            raise _Stop(f"cap: usd {self.spent:.2f} of {self.caps.max_usd_total:g}{budget}", caddis_exit.BLOCKED)


def _child(ctx: _Ctx, cmd: list[str], cwd: Path, timeout_s: float, stdin: str | None = None,
           ) -> tuple["_Outcome", _Stop | None]:
    """One child (a session, a test run, a review) inside the hours cap, its output redacted. The runner writes none of
    its own state while a child runs, so a change there is the child's mistake: the _Stop to raise once the cost is
    counted (not restartable). Children are cooperative; this catches accidents, it is not a security boundary."""
    kind, slug = ctx.target.kind, ctx.target.slug
    before = state_snapshot(ctx.repo, kind, slug)
    out = _launch(cmd, cwd, max(1.0, min(timeout_s, ctx.caps.max_hours * 3600 - ctx.elapsed())), stdin)
    out = _Outcome(out.code, caddis_redact.redact(out.stdout, ctx.masks), caddis_redact.redact(out.stderr, ctx.masks),
                   out.timed_out, out.started)
    changes = _state_changes(before, state_snapshot(ctx.repo, kind, slug))
    return out, _Stop("FAILED runner state changed: " + "; ".join(changes[:5]), caddis_exit.BLOCKED) if changes else None


def _session(ctx: _Ctx, prompt: str, plan: str, ref: str, cwd: Path, *, fix: bool = False) -> _Stop | None:
    """One session (one try) for phase `ref` in `cwd`. None: go on; else why it stopped. A `fix` session need not write
    a relay. A session that ended at a usage limit, an owner gate or a block gives its try back."""
    ctx.checks(session=True)
    caps, agy, tried = ctx.caps, ctx.engine == "agy", ctx.tries.get(ref, 0)
    if tried >= TRIES:
        raise _Stop(f"BLOCKED tries: {tried} sessions for {ref}; the owner decides (delete "
                    f"{ctx.state_file('brakes')} for a new budget)", caddis_exit.BLOCKED)
    if agy and caddis_spend.load_prices(ctx.home, ctx.model) is None:
        raise _Stop(f"BLOCKED no price for {ctx.model}: the money cap could not count an agy session",
                    caddis_exit.BLOCKED)
    limit_s = max(1.0, min((caps.session_timeout_min or ENGINES[ctx.engine]["timeout_min"]) * 60,
                           caps.max_hours * 3600 - ctx.elapsed()))
    usd = min(caps.max_usd_per_session, caps.max_usd_total - ctx.spent)
    cmd = build_command(ctx.engine, ctx.model, prompt, usd=usd, timeout_min=limit_s / 60, governor=ctx.governor,
                        engine_cmd=ctx.engine_cmd, worktree=cwd)
    if agy:  # agy's tool consoles open on a hidden desktop, not on the owner's screen
        g = len(ctx.governor)
        cmd = [*cmd[:g], *caddis_spend.hidden_argv(cmd[g:], session_env())]
    began, launched = ctx.now(), ctx.clock()
    rid = _spend_reserve(ctx.home, ctx.target.slug, began, ctx.model) if agy else None  # a refusal costs no try
    ctx.tries[ref] = tried + 1
    ctx.save_brakes(usd, limit_s)
    ctx.sessions += 1
    _, hash_before = _read_relay(cwd, plan)
    record = {"kind": "session", "n": ctx.sessions, "batch": ref, "engine": ctx.engine, "model": ctx.model,
              "try": tried + 1, "fix": fix, "start": _iso(began), "relay_hash_before": hash_before}
    outcome = cost = None
    try:
        outcome, broken = _child(ctx, cmd, cwd, limit_s, prompt if ctx.engine in PROMPT_ON_STDIN else None)
    finally:  # any exception, KeyboardInterrupt too, still settles the reservation
        if rid is not None:
            cost = _spend_settle(ctx, rid, cwd, outcome, began, ctx.clock() - launched)
    result = parse_result(outcome.stdout)
    cost = (cost if agy else _cost(result)) if outcome.started else 0.0
    ctx.spent += usd if cost is None else cost
    text = result.get("result") if isinstance(result, dict) else ""
    ctx.pushed = caddis_notify.PUSH_MARKER in (text if isinstance(text, str) else "") or \
        caddis_notify.PUSH_MARKER in outcome.stdout
    relay_text, hash_after = _read_relay(cwd, plan)
    stop = (_session_failed(ctx.engine, outcome, result) if fix else
            _decide(ctx.engine, outcome, result, relay_text, hash_before, hash_after))
    if stop is not None and (stop.reason == USAGE_STOP or stop.status is not None
                             and stop.status[0] in ("OWNER-GATE", "BLOCKED") and not _context_block(stop)):
        ctx.tries[ref] = tried
    ctx.save_brakes()
    record.update({"end": _iso(ctx.now()), "exit": outcome.code, "cost_usd": cost, "relay_hash_after": hash_after,
                   "push_sent": ctx.pushed, "status": (broken or stop).reason if broken or stop else "CONTINUE"})
    ctx.log(record)
    if broken is not None:
        raise broken
    if ctx.after_session is not None:
        ctx.after_session(ctx.sessions)
    return stop


# -- one phase: sessions, tests, review, publish (plan caddis-autopilot, Phase 4) ---------------------------------------


@dataclass
class _Ready:
    """A phase that may be published: the head the checks ran on, who reviewed it (None: a tier 0 diff needs nobody),
    and the area or DB reviewers whose own record the PR still needs."""
    head: str
    reviewer: str | None
    needs: list[str]


def _phase_work(ctx: _Ctx, wt: Path, plan: str, phase: int, branch: str, base: str, prompt: str,
                merged_already: Callable[[], bool]) -> _Ready | None:
    """Sessions until the phase on `branch` in `wt` is ready for its PR; every other end raises _Stop. A branch that
    already holds the finished phase (an earlier run stopped at the review, a cap or the night) goes straight to the
    checks. Red tests, a blocking finding or uncommitted files start a fix session: one more try of the phase.
    `merged_already` runs after every session; True (somebody merged the phase meanwhile) returns None."""
    ref = f"{plan}#{phase}"
    holder = _session_holder(ctx.repo, ref)
    if holder is not None:
        raise _Stop(f"BLOCKED a live session holds {ref} ({holder})", caddis_exit.BLOCKED)
    report = (ctx.target.local / "reviews" / f"{plan}-{phase}.md").resolve()
    ahead = _git_out(wt, "rev-list", "--count", f"origin/{base}..HEAD") or "0"
    ready, fix = ahead != "0" and _tracker_done(_working_plan(wt, plan)[1], phase), None
    while True:
        if not ready:
            stop = _session(ctx, fix or prompt, plan, ref, wt, fix=fix is not None)
            if merged_already():
                return None
            if _context_block(stop) and _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD") == branch:
                continue  # a fresh session for the same phase, on the same branch
            if stop is not None:
                raise stop
        ready = False
        _verify_branch(wt, ref, branch, base)
        asked = _owner_changes(wt, plan, base)
        if asked:
            raise _Stop(f"BLOCKED {ref} changes the plan's goal, risk, database, PROD or cost; the owner decides: "
                        + "; ".join(asked)[:300], caddis_exit.BLOCKED)
        if not _tracker_done(_working_plan(wt, plan)[1], phase):  # CONTINUE, but the phase is not finished
            fix = None
            continue
        done = _Ready(_git_out(wt, "rev-parse", "HEAD") or "", None, [])
        problem = _uncommitted(wt, ref) or _run_tests(ctx, wt, ref, base) or _run_review(ctx, wt, plan, phase, base, done)
        if problem is None:
            if ctx.stop_file():  # placed while the tests or the review ran
                ctx.checks()
            return done
        _ensure_local(ctx.target.local)
        _replace_with(report, problem)
        fix = (f"The runner checked Phase {phase} of .caddis/plans/{plan}.md on this branch and it is not ready. Read "
               f"{report.as_posix()} and fix every blocking finding, red test or uncommitted file in it. Commit on the "
               "branch that is checked out; do not push.\n")


def _verify_branch(wt: Path, ref: str, branch: str, base: str) -> None:
    """Refuse (FAILED, not restartable) when the session left the runner's branch, made no commit, or touched a
    roadmap."""
    current = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD")
    if current != branch:
        raise _Stop(f"FAILED {ref}: the session left the runner's branch {branch} (now on {current})",
                    caddis_exit.BLOCKED)
    if (_git_out(wt, "rev-list", "--count", f"origin/{base}..{branch}") or "0") == "0":
        raise _Stop(f"FAILED {ref}: CONTINUE with no new commits on {branch} and not merged", caddis_exit.BLOCKED)
    listing = _git_out(wt, "diff", "--name-only", f"origin/{base}...{branch}")
    if listing is None:  # fail closed: without the list of changed files, never publish
        raise _Stop(f"FAILED {ref}: cannot list the session's changes (git diff --name-only failed); not published",
                    caddis_exit.BLOCKED)
    touched = [p for p in listing.splitlines() if p.startswith(".caddis/roadmaps/")]
    if touched:
        raise _Stop(f"FAILED session changed the roadmap ({', '.join(touched[:3])}); not published", caddis_exit.BLOCKED)


def _owner_changes(wt: Path, plan: str, base: str) -> list[str]:
    """The owner's plan lines (plan_owner_lines) that this branch added or removed. What the owner merged meanwhile is
    not the session's change."""
    fork, new = _git_out(wt, "merge-base", f"origin/{base}", "HEAD"), _origin_plan(wt, base, plan)
    old = next((t for t in (_git_out(wt, "show", f"{fork}:{path}") for path in _plan_files(plan)) if t), None)
    if not (fork and old and new):  # fail closed: an edit that cannot be checked is not published
        raise _Stop(f"FAILED {plan}: cannot compare the plan with origin/{base}; not published", caddis_exit.BLOCKED)
    before, now, mine = (plan_owner_lines(text) for text in (old, new, _working_plan(wt, plan)[1]))
    added, removed = (mine - before) - (now - before), (before - mine) & now
    return [f"added: {line}" for line in added] + [f"removed: {line}" for line in removed]


def _uncommitted(wt: Path, ref: str) -> str | None:
    left = _worktree_work(wt)
    if left is None:
        raise _Stop(f"FAILED {ref}: cannot read the worktree's status {wt}", caddis_exit.BLOCKED)
    return ("# Uncommitted files\n\nCommit what belongs to the phase, delete the rest:\n\n" + "\n".join(left) + "\n"
            if left else None)


def _run_tests(ctx: _Ctx, wt: Path, ref: str, base: str) -> str | None:
    """None when green, else the report for the fix session. The repo's `[lanes] gate_cmds` (from the main checkout, not
    from the branch), else pytest on the test files the branch changed. CI runs the full suite."""
    try:
        config = caddis_lanes.load_lanes_config(ctx.repo)
        cmds = caddis_lanes.gate_commands(ctx.repo, wt, config) if config.get("gate_cmds") else []
    except Exception as exc:
        raise _Stop(f"BLOCKED tests not run: {exc}", caddis_exit.BLOCKED) from None
    if not cmds:
        changed = _git_out(wt, "diff", "--name-only", "--diff-filter=d", f"origin/{base}...HEAD")
        if changed is None:
            raise _Stop(f"BLOCKED tests not run: {ref}: git diff failed", caddis_exit.BLOCKED)
        files = [p for p in changed.splitlines() if re.fullmatch(r"test_.*\.py|.*_test\.py", p.rsplit("/", 1)[-1])]
        cmds = [[caddis_lanes.repo_python(ctx.repo), "-m", "pytest", "-q", *files]] if files else []
    for cmd in cmds:
        ctx.checks()
        out, broken = _child(ctx, [*ctx.governor, *cmd], wt, TESTS_TIMEOUT_S)
        ctx.log({"kind": "tests", "batch": ref, "cmd": cmd, "exit": out.code, "time": _iso(ctx.now())})
        if broken or not out.started:
            raise broken or _Stop(f"BLOCKED tests not run: {out.stderr[:160]}", caddis_exit.BLOCKED)
        if out.code != 0:
            what = "timed out" if out.timed_out else f"exit {out.code}"
            return f"# Red tests: {what}\n\n    {' '.join(cmd)}\n\n~~~\n{(out.stdout + out.stderr)[-8000:]}\n~~~\n"
    return None


def _run_review(ctx: _Ctx, wt: Path, plan: str, phase: int, base: str, done: _Ready) -> str | None:
    """One review of the branch by another vendor than the author's (oss_review.py picks it). None when it is CLEAN
    (`done` then names the reviewer) or the diff is tier 0; the findings when it blocks. No verdict on the whole diff
    raises `BLOCKED review not run`: an owner restart goes straight to the review."""
    ref, rng = f"{plan}#{phase}", f"origin/{base}...HEAD"
    try:
        risk, ptype = caddis_gate.plan_risk_type(_working_plan(wt, plan)[0], phase)
        facts = caddis_gate.tier_facts(wt, rng, risk, ptype, config_root=ctx.repo)
    except Exception as exc:
        raise _Stop("BLOCKED review not run", caddis_exit.BLOCKED, detail=f"{ref}: no review tier: {exc}") from None
    done.needs = list(dict.fromkeys([*facts.area, *facts.db_names]))  # the area reviewers, the DB reviewers
    if facts.tier == "0":
        return None
    ctx.checks()
    began = ctx.now()
    ctx.save_brakes(REVIEW_USD, REVIEW_TIMEOUT_S)  # a runner killed during the review counts it too
    out, broken = _child(ctx, [*ctx.governor, *ctx.review_cmd, "--range", rng, "--cwd", str(wt), "--author",
                               ctx.engine, "--tier", facts.tier], wt, REVIEW_TIMEOUT_S)
    cost = _agy_review_eur(ctx.home, began) or REVIEW_USD
    ctx.spent += cost
    ctx.save_brakes()
    text = out.stdout + out.stderr
    names = re.findall(r"reviewed by ([a-z0-9][a-z0-9:._-]*) \(", text)
    ctx.log({"kind": "review", "batch": ref, "tier": facts.tier, "exit": out.code, "reviewer": names[-1:],
             "cost_usd": cost, "time": _iso(ctx.now())})
    if broken is not None:
        raise broken
    if out.code not in (caddis_exit.CLEAN, caddis_exit.BLOCKED) or not names or re.search(r"(?m)^REVIEW-SCOPE: PARTIAL", text):
        raise _Stop("BLOCKED review not run", caddis_exit.BLOCKED,
                    detail=f"{ref}: exit {out.code}: {' '.join(text.split())[-200:]}")
    if out.code == caddis_exit.BLOCKED:
        return f"# Review of {ref} by {names[-1]}: BLOCKING\n\n{text}\n"
    done.reviewer = names[-1]
    return None


def _agy_review_eur(home: Path, since: datetime) -> float:
    """EUR of the agy reviews (`oss_review.py`) that started since `since`, from the usage log. Another review on this
    machine in that time counts too: the cap then stops sooner, never later."""
    records = caddis_spend._read(home)
    ids = {r.get("id") for r in records if r.get("kind") == "pending" and r.get("caller") == "oss-review"
           and (at := caddis_spend._when(r)) and at >= since.replace(microsecond=0)}
    return sum(caddis_spend._amount(r.get("eur")) or 0.0 for r in records
               if r.get("kind") == "settled" and r.get("id") in ids)


def _publish(ctx: _Ctx, wt: Path, plan: str, phase: int, branch: str, base: str, plan_text: str, done: _Ready,
             milestone: str | None = None, roadmap_text: str | None = None) -> None:
    """Push the branch, open the PR, record the wait (`waiting.json`) and turn auto-merge on for the checked head."""
    repo, kind, slug, ref = ctx.repo, ctx.target.kind, ctx.target.slug, f"{plan}#{phase}"
    claim, utc = claim_file(repo, ref), _iso(datetime.now(timezone.utc))
    held = {"batch": ref, kind: slug, "pr": None, "utc": utc}
    try:  # the phase stays held while its PR waits (written before the push)
        _replace_with(claim, json.dumps(held))
    except OSError as exc:
        raise _Stop(f"BLOCKED claim not written: {ref} ({type(exc).__name__})", caddis_exit.BLOCKED) from None
    ctx.written_claims.append(claim)
    try:  # ANY failure here removes the claim and stops FAILED (not restartable); the next start finds the open PR
        title = _phase_title(plan_text, phase)
        title = caddis_roadmap._one_line(f"{plan} phase {phase}" + (f": {title}" if title else ""))
        # review-check reads the `Plan:` line; app-ci check-release-note refuses a body with no `Release note:` line.
        body = (f"Plan: {plan} phase {phase}\nRelease note: none\n\nOpened by caddis_roadmap_run.py for {kind} {slug}"
                + (f", milestone {milestone}" if milestone else "") + f", {ref}. Tests ran at {done.head}; review: "
                f"{done.reviewer or 'none (tier 0)'}.\n")
        _note_branch(ctx, branch)  # BEFORE the push: a push that lands and a PR that fails do not lock it out
        url = ctx.publish(wt, branch, base, title, body)
        _note_branch(ctx, branch, url)
        _write_record(claim, {**held, "pr": url})
        if roadmap_text is not None:
            _replace_with(ctx.state_file("published-roadmap").with_suffix(".md"), roadmap_text)
        claim_sha = _sha_file(claim)
    except Exception as exc:
        claim.unlink(missing_ok=True)
        ctx.written_claims.remove(claim)
        detail = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise _Stop(f"FAILED {ref}: could not push or open the PR: {detail}", caddis_exit.BLOCKED) from None
    ctx.written_claims.remove(claim)  # the PR is open: the claim stays
    _keep_record(ctx.state_file("waiting"), {
        "ref": ref, "pr": url, "head": done.head, "milestone": milestone, "branch": branch, "needs": done.needs,
        "claim": str(claim), "claim_sha": claim_sha, "utc": utc,
        "roadmap_sha": None if roadmap_text is None else _roadmap_sha(roadmap_text)})
    ctx.log({"kind": "publish", "batch": ref, "pr": url, "head": done.head, "reviewer": done.reviewer, "time": utc})
    _auto_merge(ctx, ctx.repo, url, done.head, done.reviewer)


def _auto_merge(ctx: _Ctx, cwd: Path, url: str, head: str, reviewer: str | None = None) -> None:
    try:
        ctx.automerge(cwd, url, head, reviewer)
    except caddis_roadmap.RoadmapError as exc:
        raise _Stop(f"{AUTO_FAILED_PREFIX} {url}: {exc}", caddis_exit.BLOCKED,
                    detail=f"Check it, then: gh pr merge {url} --auto --squash --match-head-commit {head}") from None


def _pr_state(ctx: _Ctx, url: str) -> str:
    try:
        return ctx.pr_state(ctx.repo, url)
    except Exception as exc:  # gh missing, 401, 404: the wait record stays, a later start resumes
        raise _Stop(f"{GH_STOP_PREFIX} {url} with account {_gh_who()}: {type(exc).__name__}",
                    caddis_exit.BLOCKED) from None


def _wait_merge(ctx: _Ctx, url: str, wait_s: float, still_open: str) -> bool:
    """Wait for GitHub to say merged (True) or closed without a merge (False). Else _Stop: the wait limit
    (`still_open`), the hours cap, a STOP file, a gh error."""
    capped = ctx.clock() + ctx.caps.max_hours * 3600 - ctx.elapsed()
    limit = ctx.clock() + wait_s
    result = await_merge(url, state=lambda u: _pr_state(ctx, u), deadline_s=min(limit, capped), clock=ctx.clock,
                         sleep=ctx.sleep, stop_file=ctx.stop_file)
    if result == "open":
        if capped < limit:
            ctx.checks()
        raise _Stop(still_open, caddis_exit.BLOCKED)
    if result == "stop-file":
        raise _Stop("STOP file", caddis_exit.CLEAN, push=False)
    print(caddis_redact.redact(f"PR {url} {result}", ctx.masks))
    return result == "merged"


def _waiting(ctx: _Ctx) -> dict:
    """`waiting.json`, the phase PR this runner waits for; {} when none. A damaged one never reads as "none"."""
    path = ctx.state_file("waiting")
    waiting = _read_record(path)
    ref, own = str(waiting.get("ref")), f"{ctx.target.slug}#" if ctx.target.kind == "plan" else ""
    if path.exists() and not (waiting.get("pr") and caddis_roadmap.REF_RE.match(ref) and ref.startswith(own)):
        raise _Stop(f"FAILED {path} is not readable; the owner decides", caddis_exit.BLOCKED)
    return waiting


def _wait_text(waiting: dict) -> str:
    needs = waiting.get("needs") or []
    return (f"{WAITING_PREFIX} {waiting.get('ref')} {waiting.get('pr')}"
            + (f" (it needs the review record of {', '.join(needs)})" if needs else ""))


def _run_script(cmd: Sequence[str], args: list[str], slug: str, repo: Path) -> tuple[int | None, str]:
    """One `caddis_roadmap.py` call as a headless child: its exit code (None: it did not run) and its output."""
    try:
        proc = subprocess.run([*cmd, *args, "--roadmap", slug, "--root", str(repo)], cwd=repo, env=runner_env(),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=ROADMAP_WRITE_TIMEOUT_S, **_NO_WINDOW_KW)
    except subprocess.TimeoutExpired:
        return None, f"{args[0]} timed out"
    except OSError as exc:
        return None, f"{args[0]} not started: {exc}"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _roadmap_write(ctx: _Ctx, roadmap_cmd: Sequence[str], args: list[str]) -> int:
    """One roadmap write. It never passes `--merge`: a write that changes the roadmap stops at "PR open", and its audit
    entry (`merge_exit` "open") names the docs PR."""
    if "--by-owner" in args or any(a == "--owner-approved-in-chat" or a.startswith("--owner-approved-in-chat=")
                                   for a in args):
        raise ValueError("the runner never makes an owner-only roadmap change")
    code, output = _run_script(roadmap_cmd, args, ctx.target.slug, ctx.repo)
    for line in output.splitlines():
        if line.strip():
            print(caddis_redact.redact(f"roadmap {args[0]}: {line}", ctx.masks))
    code = caddis_exit.NOT_RUN if code is None else code
    ctx.log({"kind": "roadmap", "args": args, "exit": code, "time": _iso(datetime.now(timezone.utc))})
    return code


def _stale_notice(ctx: _Ctx, message: str) -> None:
    message = caddis_redact.redact(message, ctx.masks)
    print(f"caddis_roadmap_run: {message}", file=sys.stderr)
    ctx.log({"kind": "stale-lock", "message": message, "time": _iso(datetime.now(timezone.utc))})
    ctx.toast(f"caddis {ctx.target.kind} {ctx.target.slug}", message)


class _Baseline:
    """The snapshot guard's baseline, kept across iterations. Every origin read is compared with the previous read
    first: the Milestones and Blockers tables, the Runner host line and the Exit setup line are frozen, except for
    the exact edits the runner itself made and recorded (`expect`) since that read, and merged status-PR changes on
    milestones outside `guarded` (D7). Then the new read becomes the baseline."""

    def __init__(self, roadmap: "caddis_roadmap.Roadmap", text: str):
        self.roadmap = roadmap
        self.text = text  # the origin text of the last read: what a docs PR wait saves as its baseline
        self.edits: list[tuple] = []
        self.guarded: set[str] = set()
        self.accepted: list[str] = []

    def expect(self, *edit) -> None:
        self.edits.append(edit)

    def guard(self, snap: "caddis_roadmap.Snapshot | caddis_roadmap.Roadmap", *mids: str) -> None:
        rm = snap.roadmap if hasattr(snap, "roadmap") else snap
        for mid in mids:
            if not mid:
                continue
            self.guarded.add(mid)
            ms = rm.get(mid)
            if ms is not None:
                self.guarded.update(ms.depends)

    def observe(self, snap: "caddis_roadmap.Snapshot") -> "caddis_roadmap.Snapshot":
        changes = roadmap_guard(self.roadmap, snap.roadmap, self.edits)
        edits = self.edits
        self.edits = []
        if changes:
            refusals = foreign_change_refusals(
                self.text, snap.text, self.roadmap, snap.roadmap, edits, self.guarded)
            if refusals:
                raise _Stop("FAILED roadmap changed: " + "; ".join(changes), caddis_exit.BLOCKED)
            self.accepted.extend(changes)
        self.roadmap = snap.roadmap
        self.text = snap.text
        return snap


def _flush_accepted(ctx: "_Ctx | None", baseline: _Baseline) -> None:
    if not baseline.accepted:
        return
    changes = list(baseline.accepted)
    baseline.accepted.clear()
    if ctx is None:
        return
    redacted = [caddis_redact.redact(c, ctx.masks) for c in changes]
    print(f"foreign roadmap change accepted: {'; '.join(redacted)}")
    ctx.log({"kind": "foreign-roadmap-change", "changes": redacted, "time": _iso(datetime.now(timezone.utc))})


def _load_observed(repo: Path, slug: str, baseline: _Baseline,
                   ctx: "_Ctx | None" = None) -> "caddis_roadmap.Snapshot":
    try:
        snap = caddis_roadmap.load(repo, slug)
    except caddis_roadmap.RoadmapError as exc:
        raise _Stop(f"FAILED roadmap changed: the origin copy no longer loads: {str(exc).splitlines()[0]}",
                    caddis_exit.BLOCKED) from None
    out = baseline.observe(snap)
    _flush_accepted(ctx, baseline)
    return out


def _audit_lines(repo: Path, slug: str) -> list[str]:
    try:
        return (caddis_roadmap.local_dir(repo, slug) / "changes.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


# -- roadmap docs PRs: auto-merge on, then wait for the merge -----------------------------------------------------------


def _opened_docs_prs(repo: Path, slug: str, seen: int, mid: str) -> list[dict]:
    """The docs PRs a write opened: the audit entries after line `seen` for `mid` that stopped at "PR open"
    (`merge_exit` "open") and name a URL. A write that changed nothing has no entry."""
    out: list[dict] = []
    for line in _audit_lines(repo, slug)[seen:]:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (isinstance(entry, dict) and entry.get("id") == mid and entry.get("merge_exit") == "open"
                and entry.get("url")):
            out.append(entry)
    return out


def _rollup_edit(mid: str, change: str) -> tuple | None:
    """The guard edit for one rollup audit entry: `Status X` or `block external`; None for anything else."""
    if change.startswith("Status "):
        return ("status", mid, change[len("Status "):])
    if change == "block external":
        return ("blocker-like", mid, "external", ROLLUP_BLOCK_RE)
    return None


def _edits_to_json(edits: Sequence[tuple]) -> list[list[str]]:
    """Guard edits for `roadmap-waiting.json`. A `blocker-like` edit keeps the word ROLLUP, never a regex, so a
    record can only ever mean ROLLUP_BLOCK_RE."""
    return [[*map(str, e[:3]), "ROLLUP"] if e[0] == "blocker-like" else [str(x) for x in e] for e in edits]


def _edits_from_json(items: object) -> list[tuple]:
    """The guard edits of a recorded wait; ValueError for anything that is not one of the three edit shapes."""
    if not isinstance(items, list):
        raise ValueError("edits is not a list")
    out: list[tuple] = []
    for item in items:
        if not isinstance(item, list) or not item or not all(isinstance(x, str) for x in item):
            raise ValueError(f"bad edit {item!r}")
        if item[0] == "status" and len(item) == 3 or item[0] == "blocker" and len(item) == 4:
            out.append(tuple(item))
        elif item[0] == "blocker-like" and len(item) == 4 and item[3] == "ROLLUP":
            out.append((*item[:3], ROLLUP_BLOCK_RE))
        else:
            raise ValueError(f"bad edit {item!r}")
    return out


def roadmap_wait_files(repo: Path, slug: str) -> tuple[Path, Path]:
    """`roadmap-waiting.json` (the docs PR wait) and `roadmap-waiting.md` (the origin text before that write)."""
    record = _state_file(repo, slug, "roadmap-waiting")
    return record, record.with_suffix(".md")


def _drop_roadmap_wait(repo: Path, slug: str) -> None:
    for path in roadmap_wait_files(repo, slug):
        path.unlink(missing_ok=True)


def _merge_docs_pr(ctx: _Ctx, entry: dict, edits: list[tuple], mid: str, before_text: str) -> None:
    """Record the wait, turn auto-merge on for the docs PR of `entry`, and wait for GitHub to say merged. Returns only
    on merged (the record goes; the caller then expects its edit). Every other end raises _Stop; the record stays, so
    the next start resumes from it, except for a PR closed without a merge (the owner decides). `edits` are every guard
    edit since `before_text`."""
    repo, slug = ctx.repo, ctx.target.slug
    url, title, head = (str(entry.get(key) or "") for key in ("url", "title", "head"))
    record_file, saved = roadmap_wait_files(repo, slug)
    try:  # the text first, then the record that names its hash
        _replace_with(saved, before_text)
    except OSError as exc:  # a restart then finds no saved text and fails closed
        print(f"caddis_roadmap_run: roadmap before the docs PR not saved: {exc}", file=sys.stderr)
    _keep_record(record_file, {
        "url": url, "pr": entry.get("pr"), "head": head, "title": title, "milestone": mid,
        "edits": _edits_to_json(edits), "roadmap_sha": _roadmap_sha(before_text),
        "utc": _iso(datetime.now(timezone.utc))})
    _auto_merge(ctx, repo, url, head)
    ctx.log({"kind": "roadmap-pr", "pr": url, "title": title, "time": _iso(datetime.now(timezone.utc))})
    merged = _wait_merge(ctx, url, ctx.merge_wait_s, f"{ROADMAP_WAIT_PREFIX} {title} {url}")
    _drop_roadmap_wait(repo, slug)
    if not merged:
        raise _Stop(f"BLOCKED roadmap PR closed without a merge: {url}", caddis_exit.BLOCKED)


def recheck_handoff(repo: Path, roadmap: str, *, roadmap_cmd: Sequence[str] | None = None,
                    automerge: Callable[..., None] = default_automerge,
                    pr_state: Callable[[Path, str], str] = default_pr_state,
                    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                    wait_s: float = ROADMAP_MERGE_WAIT_S) -> int:
    """Run `caddis_roadmap.py recheck` (never `--merge`) under the runner lock, turn auto-merge on for the docs PR it
    opened, and wait for the merge (one recheck PR at a time). Exit 0 only when the PR merged; 1 when nothing cleared,
    or the PR is open or closed; 3 when a live runner holds the lock."""
    repo = Path(repo)
    lock = _RunnerLock(runner_lock_file(repo, "roadmap", roadmap), Caps().max_hours, batch="recheck",
                       claim_path=caddis_roadmap.claim_lock_path(repo))
    try:
        lock.acquire(lambda msg: print(f"caddis_roadmap_run: {msg}", file=sys.stderr))
    except _Stop as exc:
        print(exc.reason)
        return caddis_exit.NOT_RUN
    record_path = _state_file(repo, roadmap, "recheck-pr")

    def ended(state: str, url: str) -> int:
        if state in ("merged", "closed"):
            record_path.unlink(missing_ok=True)
        print({"merged": f"merged: recheck PR {url}", "closed": f"closed: recheck PR {url} without a merge"}.get(
            state, f"waiting for merge: recheck PR {url}"))
        return caddis_exit.CLEAN if state == "merged" else caddis_exit.BLOCKED

    try:
        if record_path.exists():
            note = _read_record(record_path)
            url = str(note.get("url") or "")
            if not url:
                print(f"waiting for merge: unreadable recheck PR record {record_path}")
                return caddis_exit.BLOCKED
            state = pr_state(repo, url)
            if state == "open":  # again: the first try may have failed, and nobody reads this output
                automerge(repo, url, str(note.get("head") or ""))
            return ended(state, url)
        seen = len(_audit_lines(repo, roadmap))
        code, output = _run_script(roadmap_cmd or default_roadmap_cmd(), ["recheck"], roadmap, repo)
        if code != 0:
            print(f"no blocker cleared: {output if code is None else f'recheck exit {code}'}")
            return caddis_exit.BLOCKED
        opened = _opened_docs_prs(repo, roadmap, seen, "all")
        if not opened:
            print("no blocker cleared: recheck exited 0 without an open docs PR audit entry")
            return caddis_exit.BLOCKED
        entry, local = opened[-1], caddis_roadmap.local_dir(repo, roadmap)
        url = str(entry.get("url") or "")
        _write_record(record_path, {**{k: entry.get(k) for k in ("url", "pr", "head", "title")},
                                    "utc": _iso(datetime.now(timezone.utc))})
        automerge(repo, url, str(entry.get("head") or ""))
        return ended(await_merge(
            url, state=lambda u: pr_state(repo, u), deadline_s=clock() + wait_s, clock=clock, sleep=sleep,
            stop_file=lambda: (Path.home() / ".caddis" / "STOP").exists() or (local / "STOP").exists()), url)
    except caddis_roadmap.RoadmapError as exc:
        print(f"waiting for merge: gh error on the recheck PR {_read_record(record_path).get('url')}: {exc}")
        return caddis_exit.BLOCKED
    finally:
        lock.release()


def _git_out(repo: Path, *args: str) -> str | None:
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT_S, **_NO_WINDOW_KW)
    except subprocess.TimeoutExpired:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _phase_title(plan_text: str, phase: int) -> str:
    for line in plan_text.splitlines():
        head = _PHASE_HEAD_RE.match(line)
        if head and int(head.group(1)) == phase:
            title = re.sub(r"^ {0,3}#{2,4}\s+Phase\s+\d+\s*[-:–—]*\s*", "", line).strip()
            return " ".join(title.split())[:100]
    return ""


def default_publish(repo: Path, branch: str, base: str, title: str, body: str) -> str:
    """Push `branch` to origin and open a PR with `gh api` (REST; the account comes from GH_TOKEN). Returns its URL.
    When a PR for the branch is already open, returns that one. RoadmapError when it cannot."""
    caddis_roadmap._git(repo, "push", "--quiet", "-u", "origin", f"{branch}:{branch}")
    gh_repo = _gh_repo_or_error(repo)
    try:
        number = caddis_roadmap.open_pr(repo, gh_repo, branch, base, title, body)
    except caddis_roadmap.RoadmapError:
        owner = gh_repo.split("/", 1)[0]
        found = json.loads(_gh(gh_repo, "api", f"repos/{gh_repo}/pulls?head={owner}:{branch}&state=open") or "[]")
        if not found:
            raise
        number = int(found[0]["number"])
    return f"https://github.com/{gh_repo}/pull/{number}"


def session_branch(slug: str, plan: str, phase: int, kind: str = "roadmap") -> str:
    """The runner's branch for one phase: `caddis/roadmap/<slug>/<plan>-p<n>`, plan mode `caddis/plan/<plan>-p<n>`."""
    return f"caddis/roadmap/{slug}/{plan}-p{phase}" if kind == "roadmap" else f"caddis/plan/{plan}-p{phase}"


def runner_folder(repo: Path, kind: str, slug: str) -> Path:
    """This runner's own state folder: `<git common dir>/caddis-runner/<kind>-<slug>/` (outside a git repo, the
    local folder). Shared at the top level: `claims/` and `claim.lock`."""
    lock = caddis_roadmap.runner_lock_path(repo, kind, slug)
    return lock.parent if lock is not None else _local_dir(repo, kind, slug)


def _state_file(repo: Path, slug: str, name: str, kind: str = "roadmap") -> Path:
    """Runner state in its own folder: `<git common dir>/caddis-runner/<kind>-<slug>/<name>.json`."""
    return runner_folder(repo, kind, slug) / f"{name}.json"


def claim_file(repo: Path, ref: str) -> Path:
    return caddis_roadmap.runner_state_dir(repo) / "claims" / f"{ref}.json"


def _roadmap_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _branch_on_origin(repo: Path, branch: str) -> bool:
    proc = caddis_roadmap._git(repo, "ls-remote", "--heads", "origin", f"refs/heads/{branch}", check=False)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _registered_worktrees(repo: Path) -> set[Path]:
    out = _git_out(repo, "worktree", "list", "--porcelain") or ""
    return {Path(line[len("worktree "):]).resolve() for line in out.splitlines() if line.startswith("worktree ")}


def worktree_path(repo: Path, slug: str, root: Path | None = None, kind: str = "roadmap") -> Path:
    """The runner's session worktree: the recorded path, else (a NEW one) `caddis-<kind>-<slug>-<repo tag>` under
    `<worktree root>/<repo>/` (`caddis_worktree_root`: `root`, `$CADDIS_WORKTREE_ROOT`, else `<parent of the main
    checkout>/.worktrees`; never %TEMP%)."""
    recorded = _read_record(_state_file(repo, slug, "worktree", kind)).get("path")
    if isinstance(recorded, str) and recorded:
        return Path(recorded)
    return caddis_worktree_root.worktree_path(repo, f"caddis-{kind}-{slug}-{_repo_tag(repo)}", root)


def _repo_tag(repo: Path) -> str:
    """8 hex of sha256 of the resolved git common dir: two repos with the same roadmap slug get two worktrees."""
    base = caddis_roadmap.runner_state_dir(repo)
    common = base.parent if base is not None else Path(repo)
    return hashlib.sha256(os.path.normcase(str(common.resolve())).encode("utf-8")).hexdigest()[:8]


def ensure_worktree(repo: Path, slug: str, default: str, root: Path | None = None, kind: str = "roadmap") -> Path:
    """Reuse the runner's worktree, or make it (`git worktree add --detach` at origin/<default>) and record it."""
    path = worktree_path(repo, slug, root, kind)
    if path.resolve() in _registered_worktrees(repo):
        if path.is_dir():
            return path
        # Listed, but its folder is gone (temp cleanup): drop this one registration and make it again. Not
        # `git worktree prune`: that would drop every other tool's registration with a missing folder too.
        if caddis_worktree_safety.safe_remove_worktree(repo, path) is not None:
            raise _Stop(f"FAILED cannot drop the registration of the missing worktree {path}", caddis_exit.BLOCKED)
    if path.exists():
        raise _Stop(f"FAILED worktree path {path} exists and is not a worktree of this repo", caddis_exit.BLOCKED)
    path.parent.mkdir(parents=True, exist_ok=True)
    if _git_out(repo, "worktree", "add", "--quiet", "--detach", str(path), f"origin/{default}") is None:
        raise _Stop(f"FAILED cannot make the runner worktree {path}", caddis_exit.BLOCKED)
    caddis_created.record(path, "worktree", f"{kind} {slug} runner worktree", repo=repo, by="roadmap-run")
    _write_record(_state_file(repo, slug, "worktree", kind), {"path": str(path), "utc": _iso(datetime.now(timezone.utc))})
    return path


def _worktree_work(path: Path) -> list[str] | None:
    """Uncommitted work in a worktree (`git status --porcelain --untracked-files=all`, untracked `.caddis/relay/`
    files left out); None when the status cannot be read."""
    status = _git_out(path, "status", "--porcelain", "--untracked-files=all")
    if status is None:
        return None
    return [line for line in status.splitlines()
            if line.strip() and not (line.startswith("??") and line[3:].replace("\\", "/").startswith(".caddis/relay/"))]


def remove_worktree_if_clean(repo: Path, slug: str, root: Path | None = None, kind: str = "roadmap") -> str:
    """At the end of a plan or roadmap: remove its worktree when it holds no work (only session relays may be left);
    keep it otherwise. Returns a line for the stop."""
    path = worktree_path(repo, slug, root, kind)
    if path.resolve() not in _registered_worktrees(repo):
        _state_file(repo, slug, "worktree", kind).unlink(missing_ok=True)
        return "no worktree"
    work = _worktree_work(path)
    if work is None:
        return f"worktree kept (status not readable): {path}"
    if work:
        return f"worktree kept (not clean, {len(work)} change(s)): {path}"
    if caddis_worktree_safety.safe_remove_worktree(repo, path) is not None:
        return f"worktree kept (remove failed): {path}"
    _state_file(repo, slug, "worktree", kind).unlink(missing_ok=True)
    caddis_created.record(path, "worktree", "", repo=repo, status="removed", by="roadmap-run")
    return f"worktree removed: {path}"


def _checkout_phase(ctx: _Ctx, wt: Path, branch: str, base: str) -> None:
    """`branch` checked out in `wt`: fresh from `origin/<base>`, or as an earlier try of this runner left it (its commits
    and its uncommitted files stay). Another phase's leftovers, and a branch the runner did not make, stop."""
    made = _read_record(ctx.state_file("branches")).get("branches") or []
    local, remote = (_git_out(wt, "rev-parse", "--verify", "--quiet", name) is not None
                     for name in (f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"))
    if branch not in made and (local or _branch_on_origin(ctx.repo, branch)):
        raise _Stop(f"BLOCKED branch {branch} exists and this runner did not make it", caddis_exit.BLOCKED)
    now_on, left = _git_out(wt, "rev-parse", "--abbrev-ref", "HEAD") or "?", _worktree_work(wt)
    ahead = _git_out(wt, "rev-list", "--count", f"origin/{base}..refs/heads/{branch}") if local else "0"
    if ahead is None:
        raise _Stop(f"BLOCKED cannot compare {branch} with origin/{base}", caddis_exit.BLOCKED)
    begun = ahead != "0"
    if now_on == branch and left is not None and (left or begun):
        return
    if left is None or left:  # a blocked phase's uncommitted work must never ride into another branch
        raise _Stop(f"BLOCKED {ctx.target.kind} worktree has uncommitted work from {now_on} ({wt})", caddis_exit.BLOCKED)
    _note_branch(ctx, branch)
    pushed = branch in made and remote and not local and _branch_on_origin(ctx.repo, branch)  # else an old copy
    start = [branch] if begun else ["-B", branch, f"origin/{branch if pushed else base}"]
    if _git_out(wt, "checkout", "-q", *start) is None:
        raise _Stop(f"FAILED cannot check out the session branch {branch} in {wt}", caddis_exit.BLOCKED)


def _note_branch(ctx: _Ctx, branch: str, url: str | None = None, gone: bool = False) -> None:
    """`branches.json`: the branches this runner made and the PR of each (it tells a squash-merged branch from an
    unmerged one)."""
    record = _read_record(ctx.state_file("branches"))
    names, prs = set(record.get("branches") or []) | {branch}, dict(record.get("prs") or {})
    if url:
        prs[branch] = url
    if gone:
        names.discard(branch)
        prs.pop(branch, None)
    _write_record(ctx.state_file("branches"), {"branches": sorted(names), "prs": prs})


def default_delete_remote_branch(repo: Path, branch: str) -> None:
    """Delete the branch on GitHub (the account comes from GH_TOKEN). RoadmapError when it cannot."""
    gh_repo = _gh_repo_or_error(repo)
    _gh(gh_repo, "api", "-X", "DELETE", f"repos/{gh_repo}/git/refs/heads/{branch}")


def _checked_out_in(repo: Path, branch: str) -> list[Path]:
    """The worktrees (`git worktree list --porcelain`) that have `branch` checked out."""
    out, path = [], None
    for line in (_git_out(repo, "worktree", "list", "--porcelain") or "").splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}" and path is not None:
            out.append(path)
    return out


def _delete_local_branch(repo: Path, branch: str, wt: Path | None) -> str | None:
    """Delete a local branch. Only the runner worktree `wt` may be detached for it; HEAD never moves in any other
    checkout: a branch checked out elsewhere is kept, and that checkout is returned as the reason."""
    for path in _checked_out_in(repo, branch):
        if wt is not None and path.resolve() == Path(wt).resolve():
            _git_out(path, "checkout", "-q", "--detach")
        else:
            return f"kept locally: checked out in {path}"
    if _git_out(repo, "branch", "-q", "-D", branch) is None and \
            _git_out(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") is not None:
        return "kept locally: git branch -D failed"
    return None


def _clean_merged(ctx: _Ctx, merged: dict) -> None:
    """A merged phase: its claim, its tries and its branch go (local, on origin, the record). Whoever creates a branch
    removes it when its PR merges."""
    ref, (kind, slug) = str(merged.get("ref")), (ctx.target.kind, ctx.target.slug)
    if not caddis_roadmap.REF_RE.match(ref):  # never a path or a branch the record alone names
        return
    claim_file(ctx.repo, ref).unlink(missing_ok=True)
    if ctx.tries.pop(ref, None) is not None:
        ctx.save_brakes()
    plan, _, phase = ref.partition("#")
    branch = session_branch(slug, plan, int(phase), kind)
    if merged.get("branch") != branch:
        return
    wt = worktree_path(ctx.repo, ctx.target.slug, ctx.worktree_root, ctx.target.kind)
    kept = _delete_local_branch(ctx.repo, branch, wt if wt.is_dir() else None)
    if kept:
        print(f"caddis_roadmap_run: {branch} {kept}", file=sys.stderr)
    _delete_on_origin(ctx, branch)
    _note_branch(ctx, branch, gone=True)
    ctx.log({"kind": "branch-removed", "branch": branch, "local": kept or "deleted",
             "time": _iso(datetime.now(timezone.utc))})


def _delete_on_origin(ctx: _Ctx, branch: str) -> None:
    try:
        ctx.delete_remote_branch(ctx.repo, branch)
    except caddis_roadmap.RoadmapError as exc:
        print(f"caddis_roadmap_run: {str(exc).splitlines()[0]}", file=sys.stderr)


def _cleanup_finished_branches(ctx: _Ctx, default: str) -> str:
    """At the end of a roadmap: delete the local `caddis/roadmap/<slug>/*` branches that are merged: in
    origin/<default>'s history, or with a PR that GitHub says merged (a squash merge; that one goes on origin too).
    Keep the others and name them."""
    repo = ctx.repo
    names = _git_out(repo, "for-each-ref", "--format=%(refname:short)",
                     f"refs/heads/caddis/roadmap/{ctx.target.slug}/") or ""
    prs = dict(_read_record(ctx.state_file("branches")).get("prs") or {})
    kept: list[str] = []
    for name in names.split():
        try:
            by_pr = bool(prs.get(name)) and ctx.pr_state(repo, prs[name]) == "merged"
        except Exception:  # gh cannot answer: keep the branch and name it
            by_pr = False
        merged = by_pr or _git_out(repo, "merge-base", "--is-ancestor", name, f"origin/{default}") is not None
        if not (merged and _git_out(repo, "branch", "-q", "-D", name) is not None):
            kept.append(name)
            continue
        if by_pr:
            _delete_on_origin(ctx, name)
        _note_branch(ctx, name, gone=True)
    return f"unmerged branches kept: {', '.join(kept)}" if kept else "no roadmap branches left"


def rollup_ready(snap: "caddis_roadmap.Snapshot", failed: dict | None = None) -> list[str]:
    """Milestones that wait only for their rollup: Status not done/not-needed, every phase merged (Tracker done on
    origin), and the same runner rule as `next` (caddis_roadmap.runner_ineligible: dependencies, blockers, Owner).
    `failed` (milestone -> roadmap hash) leaves out a milestone whose rollup already failed on this same roadmap."""
    rm = snap.roadmap
    failed = failed or {}
    sha = _roadmap_sha(snap.text)
    out = []
    for ms in rm.milestones:
        if ms.status in caddis_roadmap.FINISHED or not ms.phases or caddis_roadmap.runner_ineligible(rm, ms):
            continue
        if failed.get(ms.id) == sha:  # tried on this very roadmap and nothing was written: the owner decides
            continue
        if all(snap.phases.state(r) == "done" for r in ms.phases):
            out.append(ms.id)
    return out


def _rollup_ready_without_fetch(repo: Path, slug: str) -> list[str]:
    """rollup_ready on the origin copy as the local refs have it (no fetch: --last-stop only reads)."""
    try:
        branch = caddis_roadmap.default_branch(repo)
        text = caddis_roadmap.show(repo, branch, caddis_roadmap.roadmap_path(slug))
        if text is None:
            return []
        rm = caddis_roadmap.parse_roadmap(text)
        if rm.errors:
            return []
        snap = caddis_roadmap.Snapshot(repo, slug, branch, text, rm, caddis_roadmap.PhaseIndex(repo, branch), [])
        return rollup_ready(snap, _read_record(_state_file(repo, slug, "rollup-failed")))
    except Exception:  # a read that fails: nothing to report
        return []


def _check_orphaned_claims(repo: Path, slug: str, waiting: dict, pending: dict) -> None:
    """An own claim (`roadmap` = this slug) that neither the waiting record nor pending-rollup.json names is from a run
    killed between writing the claim and recording the wait. It is never deleted here: the owner checks the branch and
    its PR first."""
    known: set[str] = set()
    if waiting.get("ref"):
        known.add(os.path.normcase(str(claim_file(repo, str(waiting["ref"])))))
    if isinstance(pending.get("claim"), str) and pending["claim"]:
        known.add(os.path.normcase(pending["claim"]))
    for _name, path in sorted(_claims_of(repo, "roadmap", slug).items()):
        if os.path.normcase(str(path)) in known:
            continue
        batch = str(_read_record(path).get("batch") or path.stem)
        match = caddis_roadmap.REF_RE.match(batch)
        branch = session_branch(slug, match.group(1), int(match.group(2))) if match else "its branch"
        raise _Stop(f"BLOCKED orphaned claim {path} from a killed run: check {branch} / its PR, then delete the claim",
                    caddis_exit.BLOCKED)


def _held_batches(repo: Path, slug: str, snap: "caddis_roadmap.Snapshot") -> list[dict]:
    """The batches `next` skipped only because another runner's lock or claim held them (ref, kind, holder), from
    caddis_roadmap's structure, never from the reason text."""
    held: list[dict] = []
    caddis_roadmap._select(snap, caddis_roadmap.other_roadmap_holders(repo, slug), held_out=held)
    return held


def _sha_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def _claims_of(repo: Path, kind: str, slug: str) -> dict[str, Path]:
    """This runner's claims (`claims/*.json` whose `roadmap` field, or `plan` for plan mode, is `slug`)."""
    base = caddis_roadmap.runner_state_dir(repo)
    out: dict[str, Path] = {}
    if base is None:
        return out
    try:
        files = sorted((base / "claims").glob("*.json"))
    except OSError:
        return out
    for path in files:
        if _read_record(path).get(kind) == slug:
            out[f"claims/{path.name}"] = path
    return out


def state_snapshot(repo: Path, kind: str, slug: str) -> dict[str, str]:
    """sha256 of every file in THIS runner's folder (`<git common dir>/caddis-runner/<kind>-<slug>/`, recursively,
    so later records such as `reviewed/` too) and of this runner's own claims. Another runner's state is not
    watched: it never stops this one. Outside a git repo: empty."""
    base = caddis_roadmap.runner_state_dir(repo)
    out: dict[str, str] = {}
    if base is None:
        return out
    own = base / f"{kind}-{slug}"
    if own.is_dir():
        for path in sorted(own.rglob("*")):
            if path.is_file():
                out[path.relative_to(base).as_posix()] = _sha_file(path)
    for name, path in _claims_of(repo, kind, slug).items():
        out[name] = _sha_file(path)
    return out


def _state_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    changes = [f"{name} removed" for name in before if name not in after]
    changes += [f"{name} added" for name in after if name not in before]
    changes += [f"{name} changed" for name in before if name in after and before[name] != after[name]]
    return changes


def _read_text(path: Path) -> str | None:
    try:
        return Path(path).read_bytes().decode("utf-8")
    except OSError:
        return None


# -- plan mode --------------------------------------------------------------------------------------------------------


def _origin(ctx: _Ctx) -> tuple[str, str]:
    """(default branch, the plan as it is on origin now): fetched, so an owner edit that merged counts from here on."""
    slug = ctx.target.slug
    try:
        base = caddis_roadmap.fetch(ctx.repo)
    except caddis_roadmap.RoadmapError as exc:
        raise _Stop(f"BLOCKED origin not read: {str(exc).splitlines()[0]}", caddis_exit.BLOCKED) from None
    text = _origin_plan(ctx.repo, base, slug)
    if text is None:
        raise _Stop(f"BLOCKED no plan {slug!r} on origin/{base}", caddis_exit.ERROR, push=False)
    return base, text


def _next_phase(ctx: _Ctx, text: str, engine: str | None, model: str | None) -> int | None:
    """The phase to run now, with `ctx.engine` and `ctx.model` set for it; None when the plan is finished."""
    slug = ctx.target.slug
    phase = next_plan_phase(text, slug)
    if phase is None:
        return None
    status = str(caddis_workstreams.split_document(text)[0].get("status", "")).strip().lower()
    if status not in ("approved", "current", "active", "in-progress"):
        raise _Stop(f"BLOCKED plan {slug} is not approved (status: {status or 'none'})", caddis_exit.NOT_RUN, push=False)
    for name in ("Lane", "Executor"):
        who = phase_line(text, phase, name) or ""
        if _NOT_RUNNER_LANE_RE.search(who):
            raise _Stop(f"OWNER-GATE {slug}#{phase} {name}: {who[:100]}", caddis_exit.CLEAN)
    ctx.engine, ctx.model = phase_engine(ctx.repo, text, phase, engine, model)
    return phase


def _run_plan(ctx: _Ctx, template: Path, dry_run: bool, engine: str | None, model: str | None) -> int:
    repo, slug = ctx.repo, ctx.target.slug
    lock = _RunnerLock(runner_lock_file(repo, "plan", slug), ctx.caps.max_hours, batch=f"{slug}#*",  # the whole plan
                       claim_path=caddis_roadmap.claim_lock_path(repo))

    def refuse_held(code: int) -> None:
        held = _holder_of(repo, slug, lock.path)
        if held is not None:
            raise _Stop(held, code, push=False)

    if dry_run:
        try:
            refuse_held(caddis_exit.NOT_RUN)
            _dry_lock_check(lock.path)
            ctx.checks()
            base, text = _origin(ctx)
            phase = _next_phase(ctx, text, engine, model)
        except _Stop as stop:
            print(f"would stop: {caddis_redact.redact(stop.reason, ctx.masks)}")
            return stop.code or caddis_exit.NOT_RUN
        waiting = _read_record(ctx.state_file("waiting"))
        if waiting or phase is None:
            print(f"would wait for {waiting.get('pr')}" if waiting else f"plan {slug} is finished")
            return caddis_exit.CLEAN
        print(f"plan {slug}: next phase {phase}, branch {session_branch(slug, slug, phase, 'plan')} from "
              f"origin/{base}; local files in {ctx.target.local}; lock {lock.path}")
        _dry_run_tail(ctx, template, render_prompt(template, slug, phase),
                      worktree_path(repo, slug, ctx.worktree_root, "plan"))
        return caddis_exit.CLEAN

    try:
        with _claim(repo):  # the holder check and the lock, atomic against a roadmap runner's choice
            refuse_held(caddis_exit.NOT_RUN)
            lock.acquire(lambda message: _stale_notice(ctx, message), claim_held=True)
    except _Stop as stop:
        return _finish(stop, ctx)
    except OSError as exc:
        return _finish(_Stop(f"BLOCKED claim not written: the runner lock ({type(exc).__name__})",
                             caddis_exit.BLOCKED), ctx)
    ctx.relay_slug = slug
    waiting_file = ctx.state_file("waiting")
    try:
        _mark_running(ctx, last_stop_file(repo, "plan", slug))
        ctx.load_brakes()
        while True:
            ctx.checks(caps=False)
            refuse_held(caddis_exit.BLOCKED)
            waiting = _waiting(ctx)
            if waiting:
                ref, url = str(waiting.get("ref")), str(waiting.get("pr"))
                # A PR that needs somebody's review record is not waited for: read its state once.
                merged = _wait_merge(ctx, url, 0 if waiting.get("needs") else ctx.merge_wait_s * PHASE_WAIT_FACTOR,
                                     _wait_text(waiting))
                if not merged:
                    waiting_file.unlink(missing_ok=True)
                    claim_file(repo, ref).unlink(missing_ok=True)
                    raise _Stop(f"BLOCKED {ref} PR closed without a merge: {url}", caddis_exit.BLOCKED)
            base, text = _origin(ctx)
            if waiting:  # only now: when origin cannot be read, the next start checks this phase again
                _clean_merged(ctx, waiting)
                waiting_file.unlink(missing_ok=True)
                if not _tracker_done(text, int(ref.rsplit("#", 1)[1])):
                    raise _Stop(f"BLOCKED {ref} merged but its Tracker row is not done", caddis_exit.BLOCKED)
            phase = _next_phase(ctx, text, engine, model)
            if phase is None:
                ctx.state_file("brakes").unlink(missing_ok=True)
                raise _Stop("plan finished", caddis_exit.CLEAN,
                            detail=remove_worktree_if_clean(repo, slug, ctx.worktree_root, "plan"))
            ctx.checks(session=True)  # before the next phase gets a branch
            branch = session_branch(slug, slug, phase, "plan")
            print(f"next: {slug}#{phase} ({ctx.engine}, {ctx.model})")
            ctx.wt = ensure_worktree(repo, slug, base, ctx.worktree_root, "plan")
            _checkout_phase(ctx, ctx.wt, branch, base)
            done = _phase_work(ctx, ctx.wt, slug, phase, branch, base, render_prompt(template, slug, phase),
                               lambda: False)
            _publish(ctx, ctx.wt, slug, phase, branch, base, text, done)
    except _Stop as stop:
        return _finish(stop, ctx)
    except Exception as exc:
        _crashed(ctx, exc)
        raise
    finally:
        lock.release()


# -- roadmap mode -----------------------------------------------------------------------------------------------------


def _saved_baseline(ctx: _Ctx, first: "caddis_roadmap.Snapshot", saved_file: Path, waiting: dict) -> _Baseline:
    """The baseline after a merge wait: the origin roadmap now must be the saved one plus the runner's own recorded
    edits. The recovery: the owner accepts the origin roadmap (--accept-roadmap)."""
    hint = (f" (if the owner made this change: roadmap-run.ps1 -Roadmap {ctx.target.slug} -AcceptRoadmap, then start "
            "again)")
    saved = _read_text(saved_file)
    if saved is None or _roadmap_sha(saved) != waiting.get("roadmap_sha"):
        raise _Stop("FAILED roadmap changed: the saved roadmap of the wait is missing or changed" + hint,
                    caddis_exit.BLOCKED)
    try:
        edits = _edits_from_json(waiting.get("edits", []))
    except ValueError as exc:
        raise _Stop(f"FAILED roadmap changed: the recorded edits of the wait are not readable ({exc})" + hint,
                    caddis_exit.BLOCKED) from None
    baseline = _Baseline(caddis_roadmap.parse_roadmap(saved), saved)
    mid = waiting.get("milestone")
    if isinstance(mid, str) and mid:
        baseline.guard(baseline.roadmap, mid)
        baseline.guard(first, mid)
    baseline.edits = edits
    try:
        baseline.observe(first)
    except _Stop as stop:
        raise _Stop(stop.reason + hint, stop.code) from None
    _flush_accepted(ctx, baseline)
    return baseline


def _resume_roadmap(ctx: _Ctx, first: "caddis_roadmap.Snapshot") -> _Baseline:
    """The baseline of this run. A recorded merge wait comes first: a PR that is still open stops again (restartable),
    a closed one is cleaned up and needs the owner, a merged phase moves to `pending-rollup.json`."""
    repo, slug = ctx.repo, ctx.target.slug
    waiting_file, (docs_file, docs_text) = ctx.state_file("waiting"), roadmap_wait_files(repo, slug)
    waiting, docs = _waiting(ctx), _read_record(docs_file)
    if docs_file.exists() and not docs.get("url"):  # fail closed: never start without its baseline
        raise _Stop("FAILED roadmap-waiting.json is not readable; the owner decides (to accept the origin roadmap: "
                    f"roadmap-run.ps1 -Roadmap {slug} -AcceptRoadmap, then start again)", caddis_exit.BLOCKED)
    if waiting and docs:  # one wait at a time: which baseline holds is not known (fail closed)
        raise _Stop("FAILED two merge waits recorded (waiting.json and roadmap-waiting.json); the owner decides",
                    caddis_exit.BLOCKED)
    if docs:
        url = str(docs["url"])
        state = _pr_state(ctx, url)
        if state == "closed":
            _drop_roadmap_wait(repo, slug)
            raise _Stop(f"BLOCKED roadmap PR closed without a merge: {url}", caddis_exit.BLOCKED)
        if state != "merged":
            raise _Stop(f"{ROADMAP_WAIT_PREFIX} {docs.get('title')} {url}", caddis_exit.BLOCKED, push=False)
        baseline = _saved_baseline(ctx, first, docs_text, docs)
        _drop_roadmap_wait(repo, slug)
        print(caddis_redact.redact(f"roadmap docs PR {url} merged; going on", ctx.masks))
        return baseline
    if not waiting:
        return _Baseline(first.roadmap, first.text)
    ref, url = str(waiting.get("ref", "")), str(waiting.get("pr", ""))
    state, done = _pr_state(ctx, url), first.phases.state(ref) == "done"
    if done and state != "merged":  # no branch goes on the Tracker row alone: keep everything, the owner decides
        raise _Stop(f"BLOCKED {ref} Tracker row is done but PR {url} is not merged", caddis_exit.BLOCKED)
    claim = claim_file(repo, ref)
    if state == "closed":
        claim.unlink(missing_ok=True)
        waiting_file.unlink(missing_ok=True)
        raise _Stop(f"BLOCKED {ref} PR closed without a merge", caddis_exit.BLOCKED)
    if state != "merged":
        raise _Stop(_wait_text(waiting), caddis_exit.BLOCKED, push=False)
    baseline = _Baseline(first.roadmap, first.text)
    if waiting.get("roadmap_sha") != _roadmap_sha(first.text):  # what the phase was published against
        baseline = _saved_baseline(ctx, first, ctx.state_file("published-roadmap").with_suffix(".md"), waiting)
    if not waiting.get("claim_sha") or _sha_file(claim) != waiting["claim_sha"]:  # fail closed
        raise _Stop(f"FAILED own claim missing or changed: {ref}", caddis_exit.BLOCKED)
    merged = {"ref": ref, "pr": url, "milestone": waiting.get("milestone"), "claim": str(claim),
              "branch": waiting.get("branch"), "utc": _iso(datetime.now(timezone.utc))}
    if not done:
        _clean_merged(ctx, merged)
        waiting_file.unlink(missing_ok=True)
        raise _Stop(f"BLOCKED {ref} merged but its Tracker row is not done", caddis_exit.BLOCKED)
    _keep_record(ctx.state_file("pending-rollup"), merged)  # rollup first, cleanup after, then this file goes
    waiting_file.unlink(missing_ok=True)
    return baseline


def _rollup(ctx: _Ctx, roadmap_cmd: Sequence[str], baseline: _Baseline, mid: str) -> int:
    """Roll the milestone up and wait for its docs PR; the guard excuses only what the audit log says this rollup
    wrote, once that PR merged. Returns how many changes it wrote."""
    repo, slug = ctx.repo, ctx.target.slug
    baseline.guard(baseline.roadmap, mid)
    seen, before = len(_audit_lines(repo, slug)), baseline.text
    rc = _roadmap_write(ctx, roadmap_cmd, ["rollup", "--id", mid])
    if rc == caddis_exit.NOT_RUN:  # a retry would fail the same way: the owner decides
        prs = []
        for line in _audit_lines(repo, slug)[seen:]:
            with contextlib.suppress(ValueError, AttributeError):
                entry = json.loads(line)
                if entry.get("id") == mid and entry.get("pr") is not None:
                    prs.append(f"#{entry['pr']}")
        written = f"docs PR {', '.join(prs)} opened and may still be open: check it" if prs else "nothing written"
        raise _Stop(f"{ROLLUP_NOT_RUN}: {mid} (its exit check or Exit setup could not run, or a git, lock or merge "
                    f"step; {written}; output in {caddis_roadmap.local_dir(repo, slug)}); the owner decides",
                    caddis_exit.BLOCKED)
    if rc not in (caddis_exit.CLEAN, caddis_exit.BLOCKED):
        raise _Stop(f"FAILED roadmap rollup {mid} exit {rc}", caddis_exit.BLOCKED)
    opened = _opened_docs_prs(repo, slug, seen, mid)
    edits = [_rollup_edit(mid, str(entry.get("change", ""))) for entry in opened]
    if len(opened) > 1 or None in edits:  # rollup opens at most one docs PR, of a known kind: touch none, name them
        raise _Stop(f"FAILED rollup {mid} opened " + ", ".join(f"{e.get('url')} ({e.get('change')!r})" for e in opened)
                    + ": expected one known change; auto-merge is not on; the owner decides", caddis_exit.BLOCKED)
    for entry, edit in zip(opened, edits):
        _merge_docs_pr(ctx, entry, [*baseline.edits, edit], mid, before)
        baseline.expect(*edit)
    return len(opened)


def _dry_run_roadmap(ctx: _Ctx, template: Path, lock: Path) -> int:
    """No host check, no lock, no write: read origin and print what one iteration would do."""
    repo, slug = ctx.repo, ctx.target.slug
    try:
        _dry_lock_check(lock)
        ctx.checks()
        try:
            batch, snap = caddis_roadmap.next_with_snapshot(repo, slug)
        except caddis_roadmap.RoadmapError as exc:
            raise _Stop(f"FAILED roadmap not read: {exc}", exc.code, push=False) from None
        docs, waiting = _read_record(roadmap_wait_files(repo, slug)[0]), _read_record(ctx.state_file("waiting"))
        if docs:  # no gh call for it in a dry run
            print(f"recorded roadmap docs PR wait: {docs.get('url')} (a real start checks it first: open stops, closed "
                  "needs the owner, merged goes on)")
        if waiting:  # a real start begins with the recorded wait
            ref, url = str(waiting.get("ref", "")), str(waiting.get("pr", ""))
            if _pr_state(ctx, url) != "merged":
                print(f"still waiting for merge of {ref}: {url} (a real start stops here)")
                return caddis_exit.CLEAN
            if snap.phases.state(ref) != "done":
                raise _Stop(f"BLOCKED {ref} merged but its Tracker row is not done", caddis_exit.BLOCKED)
            print(f"merged path: {ref} merged ({url}); would check the roadmap against the published one, roll up "
                  f"{waiting.get('milestone')} when every phase is merged, then remove the claim and "
                  f"{waiting.get('branch')}, then take the next batch")
            return caddis_exit.CLEAN
        if batch is None:
            raise _Stop(f"BLOCKED nothing ready: {_status_line(repo, slug)}", caddis_exit.BLOCKED)
    except _Stop as stop:
        print(f"would stop: {caddis_redact.redact(stop.reason, ctx.masks)}")
        return stop.code or caddis_exit.NOT_RUN
    mid, plan, phase = batch["milestone"], batch["plan"], batch["phase"]
    ready = rollup_ready(snap, _read_record(ctx.state_file("rollup-failed")))
    if ready:
        print(f"would roll up first: {', '.join(ready)}")
    pending = _read_record(ctx.state_file("pending-rollup"))
    if pending:
        print(f"pending rollup: {pending.get('ref')} (would roll up {pending.get('milestone')} and clean up "
              f"{pending.get('branch')} first)")
    print(f"next: {mid} {plan}#{phase}")
    print(f"roadmap {slug}: runner host {snap.roadmap.runner_host or '(none)'} (not checked in a dry run); "
          f"lock {lock}; local files in {ctx.target.local}")
    lane = phase_line(_origin_plan(repo, snap.branch, plan) or "", phase, "Lane") or "none"
    if not lane_runs_here(lane, ctx.engine):
        print(f"would block {mid}: owner-gate phase {phase} lane: {lane}")
        return caddis_exit.CLEAN
    if snap.roadmap.get(mid).status == "todo":
        print(f"would set {mid} Status in-progress (docs PR with auto-merge; waits up to {ctx.merge_wait_s / 60:g} min)")
    wt = worktree_path(repo, slug, ctx.worktree_root)
    verb = "reuse" if wt.resolve() in _registered_worktrees(repo) else "create"
    print(f"would {verb} the roadmap worktree {wt}")
    print(f"would make the session branch {session_branch(slug, plan, phase)} from origin/{snap.branch} in it")
    _dry_run_tail(ctx, template, render_prompt(template, plan, phase), wt)
    print("then: run the tests and a review by another vendor, push the branch, open its PR with auto-merge and stop "
          f"`{WAITING_PREFIX}`; the recheck task restarts the runner after the merge")
    return caddis_exit.CLEAN


def _run_roadmap(ctx: _Ctx, template: Path, dry_run: bool, roadmap_cmd: list[str], hostname: str) -> int:
    repo, slug = ctx.repo, ctx.target.slug
    lock = _RunnerLock(runner_lock_file(repo, "roadmap", slug), ctx.caps.max_hours,
                       claim_path=caddis_roadmap.claim_lock_path(repo))
    if dry_run:
        return _dry_run_roadmap(ctx, template, lock.path)

    def refuse_other_host(host: str) -> None:
        if host.casefold() != hostname.casefold():
            raise _Stop(f"BLOCKED this host {hostname} is not the roadmap's Runner host {host}", caddis_exit.NOT_RUN,
                        push=False)

    try:  # the Runner host first, read only: a wrong-host start must change nothing (no lock, no record)
        with contextlib.suppress(caddis_roadmap.RoadmapError):  # the read under the lock reports it
            refuse_other_host(caddis_roadmap.load(repo, slug).roadmap.runner_host)
        lock.acquire(lambda message: _stale_notice(ctx, message))
    except _Stop as stop:
        return _finish(stop, ctx)
    except OSError as exc:
        return _finish(_Stop(f"BLOCKED claim not written: the runner lock ({type(exc).__name__})",
                             caddis_exit.BLOCKED), ctx)

    baseline: _Baseline | None = None

    def write(args: list[str], edit: tuple) -> None:
        """One roadmap write (`args[2]` is the `--id` value). When it opened a docs PR, wait for the merge before the
        guard expects the edit; a write that changed nothing opened none."""
        seen, before = len(_audit_lines(repo, slug)), baseline.text
        rc = _roadmap_write(ctx, roadmap_cmd, args)
        if rc != caddis_exit.CLEAN:
            raise _Stop(f"FAILED roadmap {' '.join(args[:3])} exit {rc}", caddis_exit.BLOCKED)
        opened = _opened_docs_prs(repo, slug, seen, args[2])
        if opened:
            _merge_docs_pr(ctx, opened[-1], [*baseline.edits, edit], args[2], before)
        baseline.expect(*edit)

    stuck, swept = 0, False
    last_write: tuple[str, str] | None = None
    pending_file, failed_file = ctx.state_file("pending-rollup"), ctx.state_file("rollup-failed")
    try:
        try:
            first = caddis_roadmap.load(repo, slug)
            refuse_other_host(first.roadmap.runner_host)  # before the record: a wrong host changes nothing
        except caddis_roadmap.RoadmapError as exc:
            _mark_running(ctx, last_stop_file(repo, "roadmap", slug))
            raise _Stop(f"FAILED roadmap not read: {str(exc).splitlines()[0]}", exc.code) from None
        _mark_running(ctx, last_stop_file(repo, "roadmap", slug))
        ctx.load_brakes()
        baseline = _resume_roadmap(ctx, first)
        _check_orphaned_claims(repo, slug, _read_record(ctx.state_file("waiting")), _read_record(pending_file))
        while True:
            ctx.checks(caps=False)
            pending = _read_record(pending_file)
            if pending:
                mid = pending.get("milestone")
                if isinstance(mid, str):
                    baseline.guard(baseline.roadmap, mid)
                    snap = _load_observed(repo, slug, baseline, ctx)
                    if mid in rollup_ready(snap):
                        _rollup(ctx, roadmap_cmd, baseline, mid)  # _Stop on a failed rollup: the file stays
                _clean_merged(ctx, pending)
                pending_file.unlink(missing_ok=True)
            if not swept:  # once per run: roll up every milestone that waits only for its rollup
                swept = True
                snap = _load_observed(repo, slug, baseline, ctx)
                for mid in rollup_ready(snap, _read_record(failed_file)):
                    if _rollup(ctx, roadmap_cmd, baseline, mid) == 0:  # a recorded stop; recheck must not retry it
                        _write_record(failed_file, {**_read_record(failed_file), mid: _roadmap_sha(snap.text)})
                        raise _Stop(f"BLOCKED rollup of {mid} wrote nothing; the owner decides", caddis_exit.BLOCKED)
            with _claim(repo):  # choose and claim atomically: no other runner can choose the same batch
                try:
                    batch, snap = caddis_roadmap.next_with_snapshot(repo, slug)
                except caddis_roadmap.RoadmapError as exc:
                    raise _Stop(f"FAILED roadmap changed: the origin copy no longer loads: "
                                f"{str(exc).splitlines()[0]}", caddis_exit.BLOCKED) from None
                baseline.observe(snap)
                _flush_accepted(ctx, baseline)
                if batch is not None:
                    baseline.guarded = set()
                    baseline.guard(snap, batch["milestone"])
                    lock.set_batch(f"{batch['plan']}#{batch['phase']}")
            if batch is None:
                detail = _status_line(repo, slug)
                if snap.roadmap.milestones and all(ms.status in caddis_roadmap.FINISHED
                                                   for ms in snap.roadmap.milestones):
                    ctx.state_file("brakes").unlink(missing_ok=True)
                    gone = remove_worktree_if_clean(repo, slug, ctx.worktree_root)
                    detail += "; roadmap finished; " + gone
                    if gone.startswith(("worktree removed", "no worktree")):
                        detail += "; " + _cleanup_finished_branches(ctx, snap.branch)
                raise _Stop(RESTARTABLE_STOP, caddis_exit.BLOCKED, detail=detail,
                            record={"held": _held_batches(repo, slug, snap)})
            mid, plan, phase = batch["milestone"], batch["plan"], batch["phase"]
            ref = f"{plan}#{phase}"
            print(f"next: {mid} {ref}")
            if last_write == (mid, ref):  # the runner's own block did not take the batch off `next`
                raise _Stop(f"FAILED roadmap unchanged after the runner's write for {mid} {ref}", caddis_exit.BLOCKED)
            ctx.relay_slug = plan
            plan_text = _origin_plan(repo, snap.branch, plan) or ""
            lane = phase_line(plan_text, phase, "Lane") or "none"  # no Lane line: not the runner's (fail closed)
            if not lane_runs_here(lane, ctx.engine):
                reason = f"phase {phase} lane: {' '.join(lane.split())[:160]}".strip()
                write(["block", "--id", mid, "--type", "owner-gate", "--reason", reason],
                      ("blocker", mid, "owner-gate", reason))
                last_write = (mid, ref)
                continue
            last_write = None
            ctx.checks(session=True)  # before the milestone is marked and its phase gets a branch
            if snap.roadmap.get(mid).status == "todo":
                write(["set", "--id", mid, "--col", "Status", "--value", "in-progress"], ("status", mid, "in-progress"))
                snap = _load_observed(repo, slug, baseline, ctx)  # the write window is guarded too
            # Every session runs in the roadmap's own worktree, on the runner's branch.
            ctx.wt = wt = ensure_worktree(repo, slug, snap.branch, ctx.worktree_root)
            branch = session_branch(slug, plan, phase)
            _checkout_phase(ctx, wt, branch, snap.branch)
            done_before = _done_phases(snap, plan)
            after = snap

            def merged_already() -> bool:
                """The one origin read after a session: the guard sees every session, also one that stops."""
                nonlocal after
                after = _load_observed(repo, slug, baseline, ctx)
                return after.phases.state(ref) == "done"

            try:
                done = _phase_work(ctx, wt, plan, phase, branch, snap.branch, render_prompt(template, plan, phase),
                                   merged_already)
            except _Stop as stop:
                stuck = 0 if _done_phases(after, plan) > done_before else stuck + 1
                if stop.status is None or stop.status[0] not in ("OWNER-GATE", "BLOCKED"):
                    raise
                btype = "owner-gate" if stop.status[0] == "OWNER-GATE" else "external"
                # the session wrote this text and it goes into a PR: masked before the cut
                reason = caddis_redact.redact(" ".join(f"{ref}: {stop.status[1]}".split()), ctx.masks)[:200]
                write(["block", "--id", mid, "--type", btype, "--reason", reason], ("blocker", mid, btype, reason))
                last_write = (mid, ref)
                if stuck >= STUCK_SESSIONS:
                    raise _Stop("BLOCKED stuck", caddis_exit.BLOCKED) from None
                continue
            stuck = 0
            if done is not None:
                _publish(ctx, wt, plan, phase, branch, snap.branch, plan_text, done, mid, after.text)
                raise _Stop(_wait_text(_read_record(ctx.state_file("waiting"))), caddis_exit.BLOCKED)
            ms = after.roadmap.get(mid)
            if ms is not None and all(after.phases.state(r) == "done" for r in ms.phases):
                _rollup(ctx, roadmap_cmd, baseline, mid)
    except _Stop as stop:
        return _finish(stop, ctx)
    except Exception as exc:
        _crashed(ctx, exc)
        raise
    finally:
        lock.release()


# -- running a child, and the stop ------------------------------------------------------------------------------------


def _spend_reserve(home: Path, slug: str, moment: datetime, model: str | None = None) -> str:
    """Write the pending line of one agy session to the usage log (caddis_spend.py; there is no cap). _Stop only when
    the log cannot be locked or written (a file error never crashes the runner: the stop is logged and notified,
    redacted, like any other). The caller name in the spend log is `runner-<slug>`. At or above the advise level it
    prints the ADVISORY line and goes on."""
    try:
        rid = caddis_spend.reserve(home, f"runner-{slug}", moment, model=model)
    except TimeoutError:
        raise _Stop("BLOCKED spend log lock busy", caddis_exit.BLOCKED) from None
    except Exception as exc:
        raise _Stop(f"FAILED spend log error: {exc!r}", caddis_exit.BLOCKED) from None
    caddis_spend.advise(home, moment)
    return rid


def _spend_settle(ctx: _Ctx, rid: str, cwd: Path, outcome: "_Outcome | None", began: datetime,
                  duration_s: float) -> float | None:
    """Record the session's real cost and return its EUR: from its JSON, else (it was killed) from agy's conversation
    database. None when neither can be read; 0 when it never started."""
    try:
        counts, cached = None, 0
        if outcome is not None and not outcome.started:
            counts = (0, 0)  # nothing ran, nothing was spent
        elif outcome is not None:
            counts = caddis_spend.tokens_from_output(outcome.stdout)
            cached = caddis_spend.cached_from_output(outcome.stdout)
        if counts is None:
            counts, cached = caddis_spend.killed_run_tokens(ctx.home, cwd, began)
        eur = caddis_spend.settle(ctx.home, rid, counts, ctx.now(), duration_s=duration_s, cached=cached)
        return None if counts is None else eur
    except Exception as exc:  # the pending line stays unsettled; never lose the session's result
        print(f"caddis_roadmap_run: could not settle spend {rid}: {exc}", file=sys.stderr)
        return None


@dataclass
class _Outcome:
    code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    started: bool = True


def _launch(cmd: list[str], cwd: Path, timeout_s: float, stdin_text: str | None = None) -> _Outcome:
    try:
        proc = subprocess.run(cmd, cwd=cwd, input=stdin_text if stdin_text is not None else "", capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout_s,
                              env=session_env(), **_NO_WINDOW_KW)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return _Outcome(-1, out, err, timed_out=True)
    except OSError as exc:
        return _Outcome(-1, "", f"cannot start session: {exc}", started=False)
    return _Outcome(proc.returncode, proc.stdout or "", proc.stderr or "")


def _decide(engine: str, outcome: _Outcome, result: dict | None, relay_text: str, hash_before: str | None,
            hash_after: str | None) -> _Stop | None:
    """None to go on; else the stop. A missing or bad status line is FAILED, never CONTINUE (design 8.1). A relay
    this session did not change is FAILED whatever its status: its line belongs to an earlier session (audit 10)."""
    failed = _session_failed(engine, outcome, result)
    if failed is not None:
        return failed
    if hash_after is None:
        return _Stop("FAILED no relay", caddis_exit.BLOCKED)
    if hash_after == hash_before:
        return _Stop("FAILED no relay written", caddis_exit.BLOCKED)
    try:
        kind, arg = caddis_workstreams.parse_status(relay_text)
    except ValueError as exc:
        return _Stop(f"FAILED bad status line: {exc}", caddis_exit.BLOCKED)
    if kind == "CONTINUE":
        return None
    if kind == "FAILED":
        return _Stop(f"FAILED {arg}", caddis_exit.BLOCKED, from_relay=True, status=(kind, arg))
    return _Stop(f"{kind} {arg}", caddis_exit.CLEAN, from_relay=True, status=(kind, arg))


def _context_block(stop: _Stop | None) -> bool:
    """True for a relay `STATUS: BLOCKED context <n>` (the context_size hook's 280k stop line, headless)."""
    return (stop is not None and stop.status is not None and stop.status[0] == "BLOCKED"
            and _CONTEXT_RE.match(stop.status[1]) is not None)


def _session_failed(engine: str, outcome: _Outcome, result: dict | None) -> _Stop | None:
    """The stop for a session that did not finish cleanly (usage limit, timeout, exit code, output, error); None when
    it did. The relay is not read here: a review fix session writes no status line."""
    if usage_limited(engine, outcome.stdout + "\n" + outcome.stderr):
        return _Stop(USAGE_STOP, caddis_exit.BLOCKED, push=False)
    if outcome.timed_out:
        return _Stop("FAILED session timeout", caddis_exit.BLOCKED)
    if outcome.code != 0:
        tail = " ".join(outcome.stderr.split())[-160:]
        return _Stop(f"FAILED session exit {outcome.code}" + (f": {tail}" if tail else ""), caddis_exit.BLOCKED)
    if result is None:
        return _Stop("FAILED session output is not JSON", caddis_exit.BLOCKED)
    if result.get("is_error") is True:
        return _Stop(f"FAILED session error: {result.get('subtype', 'unknown')}", caddis_exit.BLOCKED)
    return None


def _finish(stop: _Stop, ctx: _Ctx) -> int:
    masks, target = ctx.masks, ctx.target
    stop.reason = caddis_redact.redact(stop.reason, masks)
    line = f"STATUS: {stop.reason}" if stop.from_relay else f"RUNNER STOP: {stop.reason}"
    if stop.detail:
        message = caddis_redact.redact(f"{line}. {stop.detail}", masks)
    else:
        relay_text = _read_relay(ctx.wt or ctx.repo, ctx.relay_slug)[0] if ctx.relay_slug else ""
        # Redact BEFORE _next_step cuts the text to 120 characters: a key cut in half is no longer an exact match.
        relay_text = caddis_redact.redact(relay_text, masks)
        next_step = caddis_workstreams._next_step(relay_text) if relay_text else "next step unrecorded"
        message = caddis_redact.redact(f"{line}. Next: {next_step}", masks)  # relay text is session-written
    if ctx.last_stop is not None:
        _write_options(ctx)  # re-written from memory at every stop: a changed file can never raise the caps
        _write_last_stop(ctx.last_stop, stop)  # always the REAL stop
    toast_exit = ctx.toast(f"caddis {target.kind} {target.slug}", message)
    push_exit = None
    if stop.push and not (ctx.pushed and stop.from_relay):  # PUSH-SENT covers only the stop the session reported
        push_exit = ctx.push(f"{target.kind} {target.slug}: {message}")
    ctx.log({"kind": "stop", "stop": stop.reason, "exit": stop.code, "sessions": ctx.sessions, "usd": round(ctx.spent, 4),
             "toast_exit": toast_exit, "push_exit": push_exit, "time": _iso(datetime.now(timezone.utc))})
    print(caddis_redact.redact(f"RUNNER STOP: {stop.reason} (sessions {ctx.sessions}, USD {ctx.spent:.2f}, "
                               f"exit {stop.code})", masks))
    return stop.code


def _write_record(path: Path, record: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace_with(path, json.dumps(record))
    except OSError as exc:  # the recheck task then finds an old record; it restarts only after "nothing ready"
        print(f"caddis_roadmap_run: runner state not written to {path}: {exc}", file=sys.stderr)


def _keep_record(path: Path, record: dict) -> None:
    """`_write_record` for a record the next start needs: _Stop when it did not reach the disk."""
    _write_record(path, record)
    if _read_record(path) != record:
        raise _Stop(f"BLOCKED runner state not written: {path}", caddis_exit.BLOCKED)


def _write_last_stop(path: Path, stop: _Stop) -> None:
    _write_record(path, {**stop.record, "reason": stop.reason, "exit": stop.code,
                         "utc": _iso(datetime.now(timezone.utc))})


def options_file(last_stop: Path) -> Path:
    """The launch options of the run that holds (or last held) the lock, next to its last stop."""
    return last_stop.with_name("options.json")


def _write_options(ctx: _Ctx) -> None:
    """The launch options, from the run's memory (never from the file, which a session can write)."""
    caps = ctx.caps
    _write_record(options_file(ctx.last_stop), {
        "engine": ctx.engine, "model": ctx.model, "max_hours": caps.max_hours, "max_sessions": caps.max_sessions,
        "session_timeout_min": caps.session_timeout_min, "max_usd_per_session": caps.max_usd_per_session,
        "max_usd_total": caps.max_usd_total, "gh_account": ctx.gh_account})


def _mark_running(ctx: _Ctx, last_stop: Path) -> None:
    """At lock time: the last stop becomes `running` (not restartable) and the launch options are recorded, so a run
    that is killed without a stop needs the owner, and the recheck task restarts with the same options."""
    ctx.last_stop = last_stop
    _write_options(ctx)
    _write_record(last_stop, {"reason": RUNNING, "exit": None, "utc": _iso(datetime.now(timezone.utc)),
                              "pid": os.getpid()})


def _crashed(ctx: _Ctx, exc: Exception) -> None:
    """An unexpected exception in the loop: record `FAILED crash: <type>` and notify once; the caller re-raises."""
    stop = _Stop(f"FAILED crash: {type(exc).__name__}", caddis_exit.BLOCKED)
    for claim in list(ctx.written_claims):  # a claim with no waiting record must not hold the phase for ever
        Path(claim).unlink(missing_ok=True)
    ctx.written_claims.clear()
    try:
        _finish(stop, ctx)
    except Exception as again:  # never hide the first exception
        print(f"caddis_roadmap_run: crash not notified: {again!r}", file=sys.stderr)
        if ctx.last_stop is not None:
            _write_last_stop(ctx.last_stop, stop)


_ARG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]*$")  # never a flag
_RESTART_ARGS = (("engine", "-Engine"), ("model", "-Model"), ("max_hours", "-MaxHours"),
                 ("max_sessions", "-MaxSessions"), ("session_timeout_min", "-SessionTimeoutMin"),
                 ("max_usd_per_session", "-MaxUsdPerSession"), ("max_usd_total", "-MaxUsdTotal"),
                 ("gh_account", "-GhAccount"))


def restart_args(repo: Path, roadmap: str) -> list[str]:
    """`roadmap-run.ps1` arguments that repeat the last run's launch options; [] when none are recorded. ValueError
    for a record that is not readable or holds an unsafe value."""
    path = options_file(last_stop_file(Path(repo), "roadmap", roadmap))
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise ValueError(f"launch options not readable: {type(exc).__name__}") from None
    if not isinstance(record, dict):
        raise ValueError("launch options are not an object")
    out: list[str] = []
    defaults = Caps()
    for key, flag in _RESTART_ARGS:
        value = record.get(key)
        if value is None:
            continue
        if hasattr(defaults, key):  # a cap: never above the built-in default (the options file is writable)
            cap = getattr(defaults, key) or ENGINES.get(str(record.get("engine")), ENGINES["claude"])["timeout_min"]
            number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
            if number is None or not (0 < number <= cap):
                print(f"caddis_roadmap_run: launch option {key} {value!r} is not in (0, {cap:g}]; using {cap:g}",
                      file=sys.stderr)
                number = cap
            value = max(1, int(number)) if key == "max_sessions" else float(number)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f"launch option {key} is not a value")
        text = value if isinstance(value, str) else (f"{value:g}" if isinstance(value, float) else str(value))
        if key == "engine" and text not in ENGINES:
            raise ValueError(f"launch option engine {text!r} is unknown")
        if not _ARG_RE.match(text):
            raise ValueError(f"launch option {key} holds an unsafe value")
        out += [flag, text]
    return out


def accept_roadmap(repo: Path, roadmap: str, yes: bool = False, dry_run: bool = False,
                   confirm: Callable[[str], str] = input) -> int:
    """Owner only (refused headless): accept the origin roadmap as it is now as the baseline of the current merge
    wait (the roadmap hash and the saved text in waiting.json), after an owner edit during the wait. For a roadmap
    docs PR wait it removes `roadmap-waiting.json` and `.md`, so the next start takes the origin roadmap as its
    baseline. It takes the runner lock (refuses a live runner), prints the unified diff from each saved baseline, and
    asks for `accept` at the console unless `yes`. `dry_run` prints the diff and writes nothing (no lock either)."""
    if not dry_run and caddis_roadmap.is_headless():  # the dry run only reads, so it may run anywhere
        print("caddis_roadmap_run: --accept-roadmap is owner-only and this session is headless "
              f"({', '.join(caddis_roadmap.HEADLESS_VARS)} in the environment, or stdin is not a console)",
              file=sys.stderr)
        return caddis_exit.ERROR
    repo = Path(repo)
    lock = None
    if not dry_run:  # the lock FIRST; everything below is read under it
        lock = _RunnerLock(runner_lock_file(repo, "roadmap", roadmap), Caps().max_hours,
                           claim_path=caddis_roadmap.claim_lock_path(repo))
        try:
            lock.acquire(lambda message: print(f"caddis_roadmap_run: {message}", file=sys.stderr))
        except _Stop as stop:
            print(f"caddis_roadmap_run: {stop.reason}", file=sys.stderr)
            return stop.code
    try:
        waiting_file = _state_file(repo, roadmap, "waiting")
        waiting = _read_record(waiting_file)
        rw_files = roadmap_wait_files(repo, roadmap)
        roadmap_wait = [p for p in rw_files if p.exists()]  # a roadmap docs PR wait (also a broken one)
        if not waiting and not roadmap_wait:
            print("nothing to accept: no merge wait recorded")
            return caddis_exit.CLEAN
        try:
            snap = caddis_roadmap.load(repo, roadmap)
        except caddis_roadmap.RoadmapError as exc:
            print(f"caddis_roadmap_run: {exc}", file=sys.stderr)
            return exc.code
        saved = _state_file(repo, roadmap, "published-roadmap").with_suffix(".md")
        if waiting:
            before = _read_text(saved) or ""
            diff = "".join(difflib.unified_diff(before.splitlines(keepends=True), snap.text.splitlines(keepends=True),
                                                "published (baseline of the wait)", f"origin/{snap.branch} (now)"))
            print(diff or "no difference")
        if roadmap_wait:
            url = _read_record(rw_files[0]).get("url") or "(record not readable)"
            before = _read_text(rw_files[1]) or ""
            diff = "".join(difflib.unified_diff(before.splitlines(keepends=True), snap.text.splitlines(keepends=True),
                                                "saved before the roadmap docs PR", f"origin/{snap.branch} (now)"))
            print(f"roadmap docs PR wait: {url}; accepting removes {', '.join(p.name for p in roadmap_wait)}, "
                  "and the next start takes the origin roadmap as its baseline")
            print(diff or "no difference")
        if dry_run:
            print("dry run: nothing written")
            return caddis_exit.CLEAN
        if not yes and confirm("type accept to accept this roadmap as the baseline of the wait: ").strip() != "accept":
            print("not accepted; nothing written")
            return caddis_exit.BLOCKED
        if waiting:
            _replace_with(saved, snap.text)
            _write_record(waiting_file, {**waiting, "roadmap_sha": _roadmap_sha(snap.text),
                                         "accepted_by_owner_utc": _iso(datetime.now(timezone.utc))})
            print(f"roadmap {roadmap}: the origin roadmap is accepted as the baseline of the wait for "
                  f"{waiting.get('ref')}")
        if roadmap_wait:
            _drop_roadmap_wait(repo, roadmap)
            print(f"roadmap {roadmap}: the origin roadmap is accepted; the roadmap docs PR wait is removed")
        return caddis_exit.CLEAN
    finally:
        if lock is not None:
            lock.release()


def lock_state(repo: Path, roadmap: str) -> str:
    """`absent`, `stale` or `live`: the roadmap runner lock, judged with the lock's own `max_hours`."""
    stale = caddis_roadmap.runner_lock_stale(runner_lock_file(Path(repo), "roadmap", roadmap))
    return "absent" if stale is None else ("stale" if stale else "live")


def _dry_run_tail(ctx: _Ctx, template: Path, prompt: str, cwd: Path) -> None:
    caps = ctx.caps
    cmd = build_command(ctx.engine, ctx.model, "<resume prompt>", usd=min(caps.max_usd_per_session, caps.max_usd_total),
                        timeout_min=caps.session_timeout_min or ENGINES[ctx.engine]["timeout_min"],
                        governor=ctx.governor, engine_cmd=ctx.engine_cmd, worktree=cwd)
    print(f"would launch (cwd {cwd}, CADDIS_HEADLESS=1): {subprocess.list2cmdline(cmd)}"
          + (" (resume prompt on stdin)" if ctx.engine in PROMPT_ON_STDIN else ""))
    print(f"resume prompt from {template}:\n{prompt}")
    if ctx.engine != "claude":
        print(f"note: engine {ctx.engine} is an adapter, not live-tested")


def _dry_lock_check(lock: Path) -> None:
    stale = caddis_roadmap.runner_lock_stale(lock)
    if stale is False:
        raise _Stop("BLOCKED another runner holds the lock", caddis_exit.NOT_RUN, push=False)
    if stale:
        print(f"would remove a stale lock {lock}")


def run(*, repo: Path, plan: str | None = None, roadmap: str | None = None, caps: Caps, engine: str | None = None,
        model: str | None = None, engine_cmd: Sequence[str] | None = None, governor: Sequence[str] | None = None,
        prompt_template: Path | None = None, dry_run: bool = False, home: Path | None = None,
        toast: Callable[[str, str], int] | None = None, push: Callable[[str], int] | None = None,
        clock: Callable[[], float] = time.monotonic, now: Callable[[], datetime] | None = None,
        roadmap_cmd: Sequence[str] | None = None, hostname: str | None = None, gh_account: str | None = None,
        gh_login: Callable[[str | None], str | None] | None = None, **seams) -> int:
    """One run. `engine` and `model`: roadmap mode defaults to Claude; plan mode reads each phase's Model line when they
    are not given. `seams`: the other _Ctx fields (night_ok, and what the tests replace)."""
    repo = Path(repo).resolve()
    kind, slug = ("plan", plan) if roadmap is None else ("roadmap", roadmap)
    template = prompt_template or find_prompt_template()
    problem = None
    if (plan is None) == (roadmap is None):
        problem = "give exactly one of --plan and --roadmap"
    elif not isinstance(slug, str) or not caddis_roadmap.SLUG_RE.match(slug):
        problem = f"bad {kind} {slug!r}: invalid slug"
    elif engine is not None and engine not in ENGINES:
        problem = f"unknown engine {engine!r}"
    elif template is None or not Path(template).is_file():
        problem = f"resume prompt template {PLAN_PROMPT_NAME} not found"
    elif caddis_roadmap.runner_state_dir(repo) is None:
        problem = f"{repo} is not a git repo"
    if problem:
        print(f"caddis_roadmap_run: {problem}", file=sys.stderr)
        return caddis_exit.ERROR
    template = Path(template)
    try:  # the prompt names ~/.caddis/bin/caddis_run.py; the SessionStart hook keeps it there, this covers a first run
        caddis_run.install_launcher(_HERE / "caddis_run.py")
    except OSError as exc:
        print(f"caddis_roadmap_run: cannot install the caddis_run.py launcher: {exc}", file=sys.stderr)
    governor = default_governor() if governor is None else governor
    if governor is None:
        print("caddis_roadmap_run: caddis_governor.py not found; refusing to start ungoverned", file=sys.stderr)
        return caddis_exit.NOT_RUN
    home = home or Path.home()
    first = engine or "claude"
    ctx = _Ctx(repo, Target(kind, slug, _local_dir(repo, kind, slug)), caps, first, model or default_model(repo, first),
               governor, home, now or (lambda: datetime.now(timezone.utc)), clock, toast or caddis_notify.toast,
               push or caddis_notify.push, caddis_redact.load_secrets(home), engine_cmd=engine_cmd,
               gh_account=gh_account or None, **seams)
    ctx.start = clock()
    ctx.publish = ctx.publish or default_publish
    ctx.delete_remote_branch = ctx.delete_remote_branch or default_delete_remote_branch
    if not dry_run:
        try:
            if gh_account:  # every gh call of this run (and its caddis_roadmap.py children) uses it
                value = (gh_login or use_gh_account)(gh_account)
                if value:
                    ctx.masks.append(value)
                    caddis_roadmap.AUTH_ENV["GH_TOKEN"] = value  # the runner's own calls only; never a session's env
            night = night_of(ctx.now())
            if night and night != ctx.night_ok:  # no toast: a scheduled restart may ask every 2 hours
                print(f"{NIGHT_PREFIX}: no start 22:00-07:00 without --night-ok {night} from the owner")
                return caddis_exit.NOT_RUN
            if not ctx.merge_queue(repo):
                raise _Stop("BLOCKED the default branch has no merge queue: auto-merge could merge a PR at once",
                            caddis_exit.NOT_RUN, push=False)
        except caddis_roadmap.RoadmapError as exc:
            return _finish(_Stop(f"BLOCKED {exc}", caddis_exit.BLOCKED, push=False), ctx)
        except _Stop as stop:  # nothing started: no lock, no last stop
            return _finish(stop, ctx)
    if kind == "roadmap":
        return _run_roadmap(ctx, template, dry_run, list(roadmap_cmd or default_roadmap_cmd()),
                            hostname or socket.gethostname())
    return _run_plan(ctx, template, dry_run, engine, model)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", help="run a plain plan: .caddis/plans/<slug>.md (plan mode)")
    mode.add_argument("--roadmap", help="run a roadmap: .caddis/roadmaps/<slug>/roadmap.md on origin (roadmap mode)")
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--max-hours", type=float, default=Caps.max_hours)
    parser.add_argument("--max-sessions", type=int, default=Caps.max_sessions)
    parser.add_argument("--session-timeout-min", type=float, default=None,
                        help="minutes per session (default 120, agy 60; the owner sets a longer one)")
    parser.add_argument("--max-usd-per-session", type=float, default=Caps.max_usd_per_session)
    parser.add_argument("--max-usd-total", type=float, default=Caps.max_usd_total)
    parser.add_argument("--engine", choices=sorted(ENGINES), default=None,
                        help="default: claude; plan mode: the phase's Model line")
    parser.add_argument("--model", default=None)
    parser.add_argument("--night-ok", default=None, metavar="YYYY-MM-DD",
                        help="the owner said yes to sessions 22:00-07:00 in the night of this evening's date; refused "
                             "in a headless process (the recheck task)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--gh-account", default=None,
                        help="the gh account every gh call uses (GH_TOKEN from `gh auth token -u <account>`); give "
                             "the repo's account on a machine with several gh logins")
    parser.add_argument("--lock-state", action="store_true",
                        help="roadmap mode: print absent, stale or live for the runner lock; exit 0 unless live (3)")
    parser.add_argument("--restart-args", action="store_true",
                        help="roadmap mode: print the roadmap-run.ps1 arguments of the last launch options, one per "
                             "line (none when not recorded); exit 1 when they cannot be read")
    parser.add_argument("--accept-roadmap", action="store_true",
                        help="roadmap mode, owner only (refused headless): accept the origin roadmap as it is now as "
                             "the baseline of the current merge wait, after an owner edit during the wait")
    parser.add_argument("--yes", action="store_true", help="--accept-roadmap without the console confirmation")
    parser.add_argument("--last-stop", action="store_true",
                        help="roadmap mode: exit 0 when the recheck task may restart the runner: no recorded "
                             "stop, BLOCKED nothing ready, BLOCKED night by day (day:), or a stop that waits for a "
                             "PR (BLOCKED waiting for merge, BLOCKED waiting for roadmap merge, BLOCKED auto-merge "
                             "not on) once that PR merged (merged:); else 1 (running, any FAILED stop, a cap, no "
                             "tries left); prints why")
    parser.add_argument("--recheck-handoff", action="store_true",
                        help="roadmap mode: under the runner lock, run caddis_roadmap.py recheck (never --merge), "
                             "turn auto-merge on for its docs PR and wait for the merge; exit 0 only when merged, "
                             "1 otherwise, 3 when a live runner holds the lock")
    args = parser.parse_args(argv)
    for name in ("max_hours", "max_sessions", "session_timeout_min", "max_usd_per_session", "max_usd_total"):
        value = getattr(args, name)
        if value is not None and not (0 < value < float("inf")):
            parser.error(f"--{name.replace('_', '-')} must be a finite number above 0")
    for flag in ("lock_state", "accept_roadmap", "restart_args", "last_stop", "recheck_handoff"):
        if getattr(args, flag) and not (args.roadmap and caddis_roadmap.SLUG_RE.match(args.roadmap)):
            parser.error(f"--{flag.replace('_', '-')} needs --roadmap <slug>")
    if args.night_ok and "CADDIS_HEADLESS" in os.environ:
        parser.error("--night-ok is the owner's: not in a headless process")
    if args.lock_state:
        state = lock_state(args.repo, args.roadmap)
        print(state)
        return caddis_exit.NOT_RUN if state == "live" else caddis_exit.CLEAN
    if args.accept_roadmap:
        return accept_roadmap(args.repo, args.roadmap, yes=args.yes, dry_run=args.dry_run)
    if args.restart_args:
        try:
            print("\n".join(restart_args(args.repo, args.roadmap)))
        except ValueError as exc:
            print(f"caddis_roadmap_run: {exc}", file=sys.stderr)
            return caddis_exit.BLOCKED
        return caddis_exit.CLEAN
    account = args.gh_account
    needs_gh = args.last_stop or args.recheck_handoff
    if needs_gh and not account:
        account = str(_read_record(options_file(last_stop_file(Path(args.repo), "roadmap", args.roadmap))).get(
            "gh_account") or "")  # the account the run recorded
        account = account if _ARG_RE.match(account) else None
    if account and needs_gh:
        try:
            use_gh_account(account)
        except caddis_roadmap.RoadmapError as exc:
            print(f"gh error: {exc}")
            return caddis_exit.BLOCKED
    if args.last_stop:
        ok, why = last_stop_restartable(args.repo, args.roadmap)
        print(why)
        return caddis_exit.CLEAN if ok else caddis_exit.BLOCKED
    if args.recheck_handoff:
        return recheck_handoff(args.repo, args.roadmap)
    try:
        caddis_spend.bump_headless_depth(os.environ)  # a check only: the sessions get the bump in headless_env
    except caddis_spend.HeadlessDepthExceeded as exc:
        print(f"caddis_roadmap_run: {exc}", file=sys.stderr)
        return caddis_exit.BLOCKED
    caps = Caps(args.max_hours, args.max_sessions, args.session_timeout_min, args.max_usd_per_session,
                args.max_usd_total)
    return run(repo=args.repo, plan=args.plan, roadmap=args.roadmap, caps=caps, engine=args.engine, model=args.model,
               dry_run=args.dry_run, gh_account=args.gh_account, night_ok=args.night_ok)


if __name__ == "__main__":
    raise SystemExit(main())
