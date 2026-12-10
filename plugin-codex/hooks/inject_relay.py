"""Inject the session-resume doc into context at SessionStart.

The harness loop treats relay.md as the durable session-resume doc. Printing it to
stdout from a SessionStart hook surfaces it in the next context window, so a
fresh session resumes with zero re-discovery. No-ops silently when none is present.

SessionStart also fires after every compaction (source `compact`). Then this hook first puts
back this session's facts file (scripts/caddis_facts.py) word for word, so those facts do not
depend on the summary. This hook does NOT run on PreCompact (since 2026-12-08): a PreCompact
hook's stdout becomes the summary writer's instructions, and hooks/precompact.py owns that.
Cross-platform (pure Python) — works the same on Windows, Linux, and macOS.

Team/parallel-branch mode: a per-branch file at `.claude/relay/<branch>.md` is preferred
when present, so two developers on two branches never collide on a single committed
relay.md. Solo/default stays exactly `relay.md` at the repo root — fully backward-compatible.

Artifact dir: every lookup here is a READ under `.caddis/` (falling back to the older `.claude/`
locations already handled).
"""
import json
import os
import subprocess
import sys
import time

# No child process of this hook opens a console window on Windows (scripts/no_window.py). The inline
# fallback keeps a hook from ever dying on an import problem.
try:
    _nw_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _nw_dir not in sys.path:
        sys.path.insert(0, _nw_dir)
    from no_window import NO_WINDOW_KW  # noqa: E402
except Exception:  # pragma: no cover - defensive
    NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}

# relay.md may contain any Unicode; force UTF-8 so a narrow Windows console
# (cp1252/cp437) can't raise UnicodeEncodeError or mangle the output.
_reconfig = getattr(sys.stdout, "reconfigure", None)
if _reconfig:
    try:
        _reconfig(encoding="utf-8")
    except Exception:
        pass

# Read the event payload on stdin (also avoids a broken pipe on some platforms).
# We keep `cwd`: state anchors to the repo the SESSION is in, not the hook process's
# launch cwd — otherwise a session launched in one repo but operating in another
# resolves the wrong repo's relay/usage state.
try:
    _payload = json.load(sys.stdin)
except Exception:
    _payload = {}
_session_cwd = (_payload.get("cwd") if isinstance(_payload, dict) else None) or os.getcwd()

INJECT_MAX_LINES = 120

# The relay arrives BEFORE the user's prompt, and it used to arrive under the header
# "read before acting" followed verbatim by its own "## Next step (exact)" section. Claude
# treats that position as background; other models do not. Measured three times on a
# glm-headless run (2026-08-03): GLM executed the relay's next step FIRST, committed it,
# and only then started the task it was given — and an explicit "ignore the relay" line in
# the prompt did not change the ordering. That is expensive twice over: an early status check
# sees only the relay's commit and reads the run as off-task, and relay.md is gitignored and
# machine-local, so the session's first act can be executing a STALE instruction against a
# current tree. So the injection now says what it is. Cheap, and it helps every lane.
RELAY_FRAME_HEADER = (
    "=== session-context: relay.md — BACKGROUND STATE, NOT A TASK ===\n"
    "Carried over from a previous session and injected before your prompt. This is state, not\n"
    "an instruction: the \"Next step\" and \"Resume prompt\" sections below describe what the\n"
    "PREVIOUS session intended to do next. Do not act on them unless the user's prompt asks\n"
    "you to. This file is machine-local and gitignored, so it may also be stale. Your task is\n"
    "whatever the user's prompt says.\n"
)
RELAY_FRAME_FOOTER = "=== end session-context ==="

_TRUTHY = {"1", "true", "yes", "on"}


def _is_headless() -> bool:
    """True when no human is watching this session.

    A headless run is handed its task explicitly on the command line; it has no use for a
    resume pointer, and injecting one only gives it a second, older task to confuse with the
    real one. The one signal is CADDIS_HEADLESS, set by the thing that spawned the session
    (the caddis OSS launchers set it when they see claude's -p/--print).
    """
    return str(os.environ.get("CADDIS_HEADLESS", "")).strip().lower() in _TRUTHY


def _under_codex() -> bool:
    """True when Codex runs this hook: its plugin cache lives under ~/.codex (measured, 0.159.0)."""
    return "/.codex/" in os.environ.get("CLAUDE_PLUGIN_ROOT", "").replace("\\", "/")


# Codex reads a hook's stdout as JSON when it starts with "[" or "{", and then reports the hook as
# failed and drops the whole output (measured 2026-10-02: a first line "[caddis] ..." gave
# "SessionStart Failed"; a plain first line gave "Completed" and the text reached the model). So under
# Codex the output opens with a plain line. Claude Code output is unchanged.
if _under_codex() and not _is_headless():
    print("caddis session context follows")


def _first_existing(paths: list[str], default: str) -> str:
    """Return the first path that exists on disk, else `default` (the new canonical path)."""
    for p in paths:
        if os.path.isfile(p):
            return p
    return default


# Never use ROOT / ARTIFACT_DIRS in these helpers: _repo_root calls _hook_note before they are bound.
# ── hook error ledger ───────────────────────────────────────────────────────────────
# Every optional surface below is wrapped in `try/except`, because a broken surface must
# never break the session. Until 2026-08-22 the except body was a bare `pass`, so a
# surface that stopped working and a surface with nothing to say looked identical. These
# helpers keep the fail-open behaviour and add a throttled record. Both are themselves
# fail-open: a ledger that cannot load costs nothing.
def _hook_note(feature, exc, root=None):
    """Record that `feature` failed. Never raises."""
    try:
        _hl_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _hl_dir not in sys.path:
            sys.path.insert(0, _hl_dir)
        import hook_log as _hl  # noqa: E402
        _hl.record("inject_relay", feature, exc, root)
    except Exception:
        pass


def _hook_summary(root=None):
    """One line about recent hook failures, or "" when clean. Never raises."""
    try:
        _hl_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _hl_dir not in sys.path:
            sys.path.insert(0, _hl_dir)
        import hook_log as _hl  # noqa: E402
        return _hl.summarise(root)
    except Exception:
        return ""


def _env_switch_line() -> str:
    """One line when CADDIS_GUARD_ALLOW_ENV is on in an interactive session, else "". Never raises."""
    try:
        if os.environ.get("CADDIS_GUARD_ALLOW_ENV", "").strip().lower() in _TRUTHY and not _is_headless():
            return (
                "[caddis guard] CADDIS_GUARD_ALLOW_ENV=1: agents read and edit env files with no refusal and no "
                "question; env files never go into git (guard deny + pre-push gate); after a risky env change the "
                "agent reports it once, in one line, afterwards"
            )
    except Exception:
        pass
    return ""


def _guard_summary():
    """One line about recent host-guard actions, or "" when clean. Never raises."""
    try:
        _hg_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _hg_dir not in sys.path:
            sys.path.insert(0, _hg_dir)
        import caddis_host_guard as _hg  # noqa: E402
        return _hg.summarise(_hg.guard_log_path())
    except Exception:
        return ""


def _repo_root(start: str) -> str:
    """Git repo root for `start`, or `start` itself when not a git repo (best-effort).

    Relay + usage state anchor to the repo root so a session launched from a
    subfolder resolves the same files the root session does, instead of looking
    for (or scattering) a `.caddis/` in every cwd.
    """
    try:
        out = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10, **NO_WINDOW_KW,
        )
        root = out.stdout.strip()
        if out.returncode == 0 and root:
            return root
    except Exception as _exc:
        _hook_note("git repo-root resolution", _exc)
    return start


ROOT = _repo_root(_session_cwd)

# Artifact-dir resolution comes from the one shared helper (scripts/claudster_config.py) so the
# dir name lives in a single place. The inline fallback keeps a SessionStart hook from ever dying
# on an import problem — it re-states the same `.caddis` path.
try:
    _cfg_scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _cfg_scripts not in sys.path:
        sys.path.insert(0, _cfg_scripts)
    from claudster_config import ARTIFACT_DIRS, artifact_root  # noqa: E402
except Exception:  # pragma: no cover — defensive; a hook must never crash a session start
    ARTIFACT_DIRS = (".caddis",)

    def artifact_root(root):
        return os.path.join(str(root), ARTIFACT_DIRS[0])


def _art(*parts: str) -> list[str]:
    """Candidate paths for `<artifact-dir>/<parts>`."""
    return [os.path.join(ROOT, name, *parts) for name in ARTIFACT_DIRS]


def _art_default(*parts: str) -> str:
    """The path to use when none exists — under the dir this repo actually lives in."""
    return os.path.join(str(artifact_root(ROOT)), *parts)


def _scan_relays(root: str) -> list[tuple[str, dict]]:
    """Scan all .caddis/relay/*.md files, excluding done/ directories.
    Returns list of (file_path, parsed_metadata).
    """
    results: list[tuple[str, dict]] = []
    try:
        from caddis_frontmatter import parse
    except Exception:
        for p in (
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"),
            os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"),
        ):
            if os.path.isdir(p) and p not in sys.path:
                sys.path.insert(0, p)
        try:
            from caddis_frontmatter import parse
        except Exception:
            def parse(t): return {}

    for d in ARTIFACT_DIRS:
        relay_dir = os.path.join(root, d, "relay")
        if not os.path.isdir(relay_dir):
            continue
        try:
            entries = list(os.scandir(relay_dir))  # exhausting it closes the handle
        except OSError:
            continue
        for entry in entries:
            if entry.is_file() and entry.name.endswith(".md"):
                try:
                    with open(entry.path, encoding="utf-8", errors="ignore") as handle:
                        text = handle.read()
                    meta = parse(text)
                    results.append((entry.path, meta))
                except Exception:
                    continue
    return results


def _resolve_relay(session_id: str = "") -> tuple[str, str | None]:
    """Resolve relay file according to Phase 7 resolution contract.

    1. Session ID match takes precedence (matching meta['session_id'] with payload session_id).
    2. Otherwise, if current branch is non-default, match relays by branch/workstream name.
       If exactly 1 match: inject full relay.
    3. If default branch or multiple/no matches: inject index (.caddis/relay.md).
    Returns (relay_file_path, matched_workstream_name).
    """
    relays = _scan_relays(ROOT)

    # 1. Session ID match takes precedence
    if session_id:
        for path, meta in relays:
            if meta.get("session_id") and str(meta.get("session_id")) == str(session_id):
                ws_name = meta.get("workstream") or os.path.splitext(os.path.basename(path))[0]
                return path, ws_name

    # 2. Branch lookup (best-effort)
    try:
        branch = subprocess.run(
            ["git", "-C", ROOT, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=10, **NO_WINDOW_KW,
        ).stdout.strip()
    except Exception as _exc:  # a timeout here falls back to the index relay; leave a trace
        _hook_note("git branch lookup", _exc)
        branch = ""

    default_branches = {"main", "master", "trunk", "develop", "HEAD", ""}
    slug = ""  # set below for a non-default branch; also read by the legacy fallback
    if branch and branch not in default_branches:
        slug = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in branch)
        matched = []
        for path, meta in relays:
            ws = meta.get("workstream")
            b = meta.get("branch")
            stem = os.path.splitext(os.path.basename(path))[0]
            if (b and b in (branch, slug)) or (ws and ws in (branch, slug)) or stem in (branch, slug):
                matched.append((path, ws or stem))
        if len(matched) == 1:
            return matched[0]

    # 3. Fallback: index (.caddis/relay.md), then the legacy per-branch .claude/relay/<branch>.md,
    #    then a root relay.md -- the order the hook used before workstream relays existed.
    legacy_branch = []
    if branch and branch not in default_branches:
        legacy_branch = [os.path.join(ROOT, ".claude", "relay", f"{slug}.md")]
    candidates = _art("relay.md") + legacy_branch + [os.path.join(ROOT, "relay.md")]
    idx_path = _first_existing(candidates, _art_default("relay.md"))
    return idx_path, None


_session_id = str(_payload.get("session_id", "") or "").strip() if isinstance(_payload, dict) else ""
try:
    RELAY, MATCHED_WORKSTREAM = _resolve_relay(_session_id)
except Exception as _exc:  # fail open: a broken relay lookup must never break session start
    _hook_note("relay resolution", _exc)
    RELAY, MATCHED_WORKSTREAM = "", None

# Session facts after a compaction: FIRST, before any other block. The summary keeps facts only
# as well as the summary writer does; the facts file keeps them word for word. Printed only for
# source `compact`: the file belongs to this session id, and a new session has its own (empty) one.
# Headless runs get it too: it holds that run's own facts, not a stale task from another session.
_source = str(_payload.get("source", "") or "").strip() if isinstance(_payload, dict) else ""
if _source == "compact" and _session_id:
    try:
        _cf_scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _cf_scripts not in sys.path:
            sys.path.insert(0, _cf_scripts)
        import caddis_facts as _cf  # noqa: E402
        from pathlib import Path as _CfPath

        _facts = _cf.show(_CfPath(ROOT), _session_id)
        if _facts:
            print("=== session facts (kept word for word across compaction) ===")
            print(_facts.rstrip("\n"))
            print("=== end session facts ===")
    except Exception as _exc:
        _hook_note("session facts surface", _exc)
    # Every open task, right after the facts (owner, 9 Dec 2026: compaction must not lose open work). The task
    # store is the truth; the session-state file PreCompact just wrote is the fallback on a harness without one.
    try:
        import session_state as _ss  # noqa: E402

        _ot_slug = "".join(c for c in _session_id if c.isalnum() or c in "-_")[:64]
        _open_tasks = _ss.open_tasks_text(_session_id, _first_existing(_art("session-state", _ot_slug + ".md"), ""))
        if _open_tasks:
            print("=== open tasks (every one, kept across compaction) ===")
            print("They are still in your task list: check TaskList and do not create them again. Create a task "
                  "for any open item the summary names that is not here.")
            print(_open_tasks)
            print("=== end open tasks ===")
    except Exception as _exc:
        _hook_note("open tasks surface", _exc)

def _truncate_relay(text: str) -> str:
    """Cap injected output at INJECT_MAX_LINES.

    Preserves the header, Current workstream, Done header (with count summary),
    Next step, and everything from Read first on resume to end.  The Done
    bullets are the unbounded part — they get replaced with a one-liner so the
    section that matters (Next step / Resume prompt) is never pushed off-screen.
    Graceful degradation: if section headers can't be found, returns text as-is.
    """
    lines = text.splitlines()
    if len(lines) <= INJECT_MAX_LINES:
        return text

    done_idx = next_step_idx = read_first_idx = None
    for i, line in enumerate(lines):
        s = line.strip()
        if done_idx is None and s.startswith("## Done"):
            done_idx = i
        elif next_step_idx is None and s.startswith("## Next step"):
            next_step_idx = i
        elif read_first_idx is None and s.startswith("## Read first on resume"):
            read_first_idx = i
            break

    if done_idx is None or next_step_idx is None or read_first_idx is None:
        return text  # can't parse — print full rather than lose data

    done_bullets = [l for l in lines[done_idx + 1:next_step_idx] if l.strip().startswith("-")]
    omitted = len(done_bullets)
    summary = f"- [Done section truncated — {omitted} bullets omitted to save context; see git log]"
    truncated = lines[:done_idx + 1] + [summary, ""] + lines[next_step_idx:]
    return "\n".join(truncated)


# Saved-task counts on the workstream index. Handoff saves a session's open tasks beside its relay
# (`session_state.py tasks-file` -> .caddis/relay/<name>.tasks.md). Session start does not seed them as
# tasks (3-store model, 21 Oct 2026): the resume prompt, /catchup <name> and fleet-open load them. The
# index only says they exist, so a human sees them. Cheap: one small file read per index row.
_INDEX_MARKER = "<!-- caddis-workstream-index-v1 -->"
_INDEX_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_-.+")
_TASKS_FILE_MAX = 64 * 1024


def _saved_task_count(path: str) -> int:
    """Open rows of the task table in a tasks file; 0 when absent or unreadable.

    Two writers share the file name: `session_state.py tasks-file` (`| Old # | Status | Subject |`, open rows
    only) and agy's `caddis_task_*` (`| ID | Status | ... | Subject | ...`, closed rows kept). So the Status
    column is found by its header name, and a `completed`, `done` or `deleted` row is not counted."""
    try:
        if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > _TASKS_FILE_MAX:
            return 0
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return 0
    status_col = None
    count = 0
    for line in lines:
        row = line.strip()
        if not row.startswith("|") or set(row) <= set("|-: "):
            continue
        inner = row[1:-1] if row.endswith("|") and len(row) > 1 else row[1:]  # one edge pipe each side
        cells = [c.strip().lower() for c in inner.split("|")]
        if status_col is None:
            if "status" in cells and "subject" in cells:
                status_col = cells.index("status")  # the header row
            continue
        status = cells[status_col] if status_col < len(cells) else ""
        if status not in ("completed", "done", "deleted"):
            count += 1
    return count


def _with_task_counts(text: str, relay_path: str) -> str:
    """The index text with `· N saved task(s)` after each workstream name that has a tasks file."""
    if not text.startswith(_INDEX_MARKER):
        return text  # a workstream relay, not the index
    folder = os.path.join(os.path.dirname(relay_path), "relay")
    out = []
    for line in text.splitlines():
        if line.startswith("- ") and " (" in line:
            name = line[2:line.index(" (")]
            if name and set(name) <= _INDEX_NAME_CHARS and ".." not in name:
                count = _saved_task_count(os.path.join(folder, name + ".tasks.md"))
                if count:
                    noun = "task" if count == 1 else "tasks"
                    line = f"- {name} · {count} saved {noun}{line[2 + len(name):]}"
        out.append(line)
    return "\n".join(out)


# Workstream stack (digression tracker): surface any PARKED workstreams BEFORE the relay, so a session
# that digressed from its original task never silently loses it. State lives at
# <artifact-dir>/workstreams.json (root-anchored, like relay). Fail-open & silent: a missing /
# unparseable / wrong-version / empty stack injects nothing and NEVER raises — a partially-written
# stack must not break session start.
try:
    _ws = _first_existing(_art("workstreams.json"), _art_default("workstreams.json"))
    if os.path.isfile(_ws):
        _data = json.load(open(_ws, encoding="utf-8"))
        _stack = _data.get("stack") if isinstance(_data, dict) and _data.get("version") == 1 else None
        if isinstance(_stack, list) and _stack:
            _wlines = []
            for _f in reversed(_stack):  # top-of-stack (most recently parked) first
                _plan = _f.get("plan", "?")
                _repo = _f.get("repo")
                _loc = f"{_repo} :: {_plan}" if _repo else _plan
                _phase = _f.get("phase", "?")
                _reason = _f.get("reason", "")
                _since = str(_f.get("pushedAt", ""))[:10]  # date part only
                _wlines.append(
                    f'⛏ Parked workstream: {_loc} @ {_phase} — "{_reason}" '
                    f"(since {_since}). Old /digress stack: /handoff or /catchup migrates it into workstream relays."
                )
            if len(_stack) > 1:
                _wlines.append(f"({len(_stack)} parked total)")
            print("\n".join(_wlines))
except Exception as _exc:
    _hook_note("parked-stack surface", _exc)

if _session_id and not _is_headless():
    # The commands write this id into relays (session_id) and index calls (--session-id);
    # the model has no other way to know it.
    print(f"[caddis] this session's id: {_session_id}")

# Skill precedence when the superpowers plugin is also on (hybrid model). caddis OWNS the routing-critical
# skills: brainstorming, plans (/caddis:feature-plan), running plans (/caddis:implement) and worktrees. Their
# superpowers twins are blocked by user-scope deny rules, which `/setup-project-ai` writes (a deny rule blocks
# without a prompt). Every other superpowers skill is used directly. ONE short block, printed only when
# superpowers is enabled (its key in settings.json `enabledPlugins`; when that key is unreadable, when its plugin
# cache folder exists). If a deny rule is missing, one more line says how to add it. Two local file reads, no
# network. Not printed under Codex (it has no ~/.claude plugins). Fail-open and silent like every block here.
# _SP_DENY re-states setup_project_ai.SUPERPOWERS_DENY (the hook cannot rely on importing it); a test keeps them equal.
_SP_DENY = (
    "Skill(superpowers:brainstorming)",
    "Skill(superpowers:writing-plans)",
    "Skill(superpowers:executing-plans)",
    "Skill(superpowers:subagent-driven-development)",
    "Skill(superpowers:using-git-worktrees)",
)
try:
    from pathlib import Path as _SpPath

    _sp_claude = _SpPath.home() / ".claude"
    _sp_settings = None
    try:
        with open(_sp_claude / "settings.json", encoding="utf-8") as _fh:
            _sp_settings = json.load(_fh)
    except (OSError, ValueError):
        pass
    _sp_plugins = _sp_settings.get("enabledPlugins") if isinstance(_sp_settings, dict) else None
    if isinstance(_sp_plugins, dict):
        _sp_on = any(str(k).split("@", 1)[0] == "superpowers" and v is True for k, v in _sp_plugins.items())
    else:
        _sp_on = any(_sp_claude.glob("plugins/cache/*/superpowers"))
    if _sp_on and not _under_codex():
        _sp_perms = _sp_settings.get("permissions") if isinstance(_sp_settings, dict) else None
        _sp_deny = _sp_perms.get("deny") if isinstance(_sp_perms, dict) else None
        _sp_have = set(_sp_deny) if isinstance(_sp_deny, list) else set()
        print(
            "[caddis] superpowers is also on. caddis owns brainstorming, plans (/caddis:feature-plan), running plans\n"
            "(/caddis:implement) and worktrees; their superpowers twins are blocked by deny rules.\n"
            "Use superpowers directly for debugging, verification, TDD, review feedback and writing skills."
        )
        if not set(_SP_DENY) <= _sp_have:
            print("The deny rules are missing from ~/.claude/settings.json: run `/setup-project-ai` to add them.")
except Exception as _exc:
    _hook_note("superpowers precedence", _exc)

# Session heartbeat (robustness audit #18): ~/.caddis/sessions/<id>.json records which caddis version this
# session loaded, so `caddis doctor` can name live sessions that an update has not reached. SessionStart writes
# it; the SessionStart after a compaction (source `compact`) refreshes last_seen. Headless runs are short and nobody restarts them, so they write nothing.
# Prints nothing; fail-open.
if _session_id and not _is_headless():
    try:
        _hb_scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if _hb_scripts not in sys.path:
            sys.path.insert(0, _hb_scripts)
        import caddis_heartbeat as _hb  # noqa: E402

        _hb_root = os.environ.get("CLAUDE_PLUGIN_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _hb.beat(_session_id, _hb.plugin_version(_hb_root), "codex" if _under_codex() else "claude")
    except Exception as _exc:
        _hook_note("session heartbeat", _exc)

if os.path.isfile(RELAY) and not _is_headless():
    try:
        with open(RELAY, encoding="utf-8-sig") as _relay_file:
            text = _relay_file.read().strip()
    except Exception as _exc:
        # An unreadable relay must not end the hook: peers and DOC-MAP still follow.
        _hook_note("relay read", _exc)
        text = ""
    if text:
        try:
            text = _with_task_counts(text, RELAY)
        except Exception as _exc:  # a count is a hint; the index prints without it
            _hook_note("saved-task count", _exc)
        print("\n" + RELAY_FRAME_HEADER)
        print(_truncate_relay(text))
        print("\n" + RELAY_FRAME_FOOTER)

# ── live peers in this same checkout ────────────────────────────────────────────────────────
# Three Claude sessions worked in one shared tree on 2026-09-06. One switched branches
# continuously; the other two discovered it by watching the branch change underneath them and
# reported it as an anomaly. Nothing was lost only because both happened to have clean trees.
#
# The mitigation each of them eventually reached -- do parallel work in a `git worktree` off
# origin/main -- was rediscovered independently three times in one day. That is the signature of
# a missing default, so it is stated here rather than left to be rediscovered a fourth time.
#
# `.caddis/parking-lot/shared-checkout-collision.md` asks for `ListAgents`. A hook is a
# subprocess and cannot call a model tool, and it does not need to: the per-session state
# directory is already a registry, one file per session id, rewritten by that session's Stop hook
# every turn. KNOWN LIMIT -- a peer that has not yet finished a turn has written nothing, so this
# detects working peers, not just-started ones. Under-reporting is the safe direction: the
# warning is advice to be careful, never a licence to assume you are alone.
PEER_FRESH_S = 1800


def _live_peers(own_session_id: str, now: float | None = None) -> list[tuple[str, int]]:
    """[(session-id, seconds since it last wrote)] for OTHER sessions active in this repo."""
    now = time.time() if now is None else now
    peers: list[tuple[str, int]] = []
    for base in _art("session-state"):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".md"):
                continue
            sid = name[:-3]
            if own_session_id and sid == own_session_id:
                continue  # `claude --continue` resumes the same id; that is not a peer
            try:
                mtime = os.path.getmtime(os.path.join(base, name))
                age = int(now - mtime)
            except OSError:
                continue
            try:
                # SessionEnd wrote a marker: the session was closed or cleared. A resumed session
                # (`claude --continue`) rewrites its state file, which is newer than the marker.
                if os.path.getmtime(os.path.join(base, sid + ".ended")) >= mtime:
                    continue
            except OSError:
                pass
            if 0 <= age <= PEER_FRESH_S:
                peers.append((sid, age))
        if peers:
            break
    return sorted(peers, key=lambda p: p[1])


# Peer warning goes FIRST. A fresh session's instinct on seeing a dirty tree is to tidy it, and
# `git checkout` / `stash` / `reset` in a shared tree destroys a peer's uncommitted work.
# ONE liveness snapshot per start: the warning and the state filter below must agree, or a file
# that crosses PEER_FRESH_S between two scans is both warned about and injected. State files are
# named by the slugged id (session_end.py), so own-id checks compare the slug.
_own_slug = "".join(c for c in _session_id if c.isalnum() or c in "-_")[:64]
try:
    _peers = _live_peers(_own_slug)
except Exception as _exc:
    _hook_note("live-peer scan", _exc)
    _peers = []
try:
    if _peers and not _is_headless():
        print("\n=== ANOTHER SESSION IS LIVE IN THIS CHECKOUT ===")
        for _sid, _age in _peers[:3]:
            print(f"  session {_sid} wrote state {_age}s ago")
        print("This working tree is process-shared, not session-private. Do NOT run `git "
              "checkout`, `switch`, `stash`, `reset`, `rebase` or `clean` while a peer is live "
              "— a branch switch is visible to every session in the tree and carries or destroys "
              "their uncommitted work.")
        print("Commit early. For parallel work use a `git worktree` off origin/main rather than "
              "checking out here; `git worktree list` also shows peers this check cannot see.")
        print("=== end peer warning ===")
except Exception as _exc:
    _hook_note("live-peer warning", _exc)

# ── session state, when it is fresher than the relay ─────────────────────────────────────
# relay.md only changes when someone runs /handoff. `.caddis/session-state.md` is rewritten by
# the Stop hook at the END OF EVERY TURN, so after a crash — or any session that did work and
# never handed off — the state file is current and the relay is not.
#
# Emitted ONLY when the state file is strictly newer. If a handoff just ran, the relay already
# says everything and repeating it would spend the context the relay needs. That comparison is
# the whole design: it is what lets this be automatic instead of another thing to remember.
def _resolve_state(live: set[str]) -> str:
    """Newest state file of a PREVIOUS session, else the legacy flat one.

    Preference (first artifact dir that holds anything wins, mirroring _resolve_relay):
      1. <artifact-dir>/session-state/<session-id>.md   — newest by mtime, live peers skipped
      2. <artifact-dir>/session-state.md                — pre-2026-09-08 flat layout

    The current session has not written its own file yet at SessionStart, so "newest" is a
    PREVIOUS session's or a LIVE PEER's. A live peer's file is skipped (robustness #14): its
    last request and task table are that peer's work in progress, and injected here they read
    as this session's carried-over work. "Live" is the signal the peer warning above uses
    (_live_peers: written within PEER_FRESH_S, no newer SessionEnd marker), so the two never
    disagree (`live` is that one snapshot). Own id (`claude --continue`) is never a peer. KNOWN LIMIT: a session that crashed
    less than PEER_FRESH_S ago looks live, so its state waits until the window passes; the
    peer warning still names it. The legacy flat file has no session id and is not filtered.
    """
    for base in _art("session-state"):
        newest, newest_mtime = "", -1.0
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if not name.endswith(".md"):
                continue  # skip the .session-state-*.tmp atomic-write scratch files
            if name[:-3] in live:
                continue  # a live peer's state is not this session's
            path = os.path.join(base, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime > newest_mtime:
                newest, newest_mtime = path, mtime
        if newest:
            return newest
    return _first_existing(_art("session-state.md"), "")


_STATE = _resolve_state({_sid for _sid, _ in _peers})
if _STATE and not _is_headless():
    try:
        # A GRACE WINDOW, not a bare comparison. `/handoff` writes relay.md during a turn and
        # the Stop hook rewrites session-state.md at the END of that same turn — so the state
        # file is ALWAYS a few seconds newer, and a strict `>` made this fire every single
        # time, including immediately after a handoff. Measured at +331 s on a real handoff
        # before this was fixed.
        #
        # Under the window, the handoff covered whatever the state file holds. Beyond it, real
        # work happened after the last clean stop and the relay no longer describes it.
        _STATE_GRACE_SECONDS = 300
        _state_newer = True
        if os.path.isfile(RELAY):
            _state_newer = (
                os.path.getmtime(_STATE) - os.path.getmtime(RELAY)
            ) > _STATE_GRACE_SECONDS
        if _state_newer:
            _stext = open(_STATE, encoding="utf-8").read()
            # Drop the file's own preamble ("do not edit by hand", how to use claude --continue).
            # A human needs that when opening the file; an agent reading it as context does not.
            _marker = "**Updated:**"
            _cut = _stext.find(_marker)
            _body = _stext[_cut:] if _cut != -1 else _stext
            _slines = [l for l in _body.splitlines() if l.strip()]
            if _slines:
                _CAP = 30
                if len(_slines) > _CAP:
                    _slines = _slines[:_CAP] + [
                        "... (truncated — read %s for the rest)"
                        % os.path.relpath(_STATE, ROOT).replace(os.sep, "/")
                    ]
                _own_state = bool(_own_slug) and (
                    os.path.splitext(os.path.basename(_STATE))[0] == _own_slug)
                if _own_state:
                    # `claude --continue`: the file IS this session's, so its own words fit.
                    print("\n=== session-state: WHERE THE LAST TURN LEFT OFF ===")
                    print("Auto-captured by the Stop hook every turn, so this is NEWER than relay.md.")
                    print("It is state, not instructions. `claude --continue` reopens that session in full.")
                else:
                    print("\n=== session-state: WHERE A PREVIOUS SESSION LEFT OFF ===")
                    print("Auto-captured by the Stop hook every turn, so this is NEWER than relay.md.")
                    print("It is state, not instructions: what a PREVIOUS session asked is not a "
                          "request to you. `claude --continue` reopens that session in full.")
                    # Live peers are skipped above, but the file may still be an earlier PARALLEL
                    # session's, so say whose it is rather than let it read as your own work.
                    print("Check the Session id below: if it is not yours, a PARALLEL session in "
                          "this checkout wrote it.")
                    # The file is written for its own session ("Last thing you asked"); a NEW
                    # session reads "you" as an instruction to itself.
                    _slines = ["## A previous session asked" if l.strip() == "## Last thing you asked"
                               else l for l in _slines]
                print("\n".join(_slines))
                print("=== end session-state ===")
    except Exception as _exc:
        _hook_note("session-state surface", _exc)

# Reference-doc index pointer: when the repo keeps a DOC-MAP (the meta-KB), make "read the KB
# first" deterministic. One line only, so it never crowds the relay or the usage nudge. The path
# is printed as-written so the agent reads the dir this repo actually uses.
_DOC_MAP = _first_existing(_art("kb", "DOC-MAP.md"), "")
if _DOC_MAP:
    print(f"\n[DOC-MAP] reference index available — read {os.path.relpath(_DOC_MAP, ROOT).replace(os.sep, '/')} "
          "first to find the right doc, then read it on demand (dispatch a subagent for heavy reads).")

# ── model routing line (SessionStart) ─────────────────────────────────────────
# Exactly one line at SessionStart: announces the resolved model for each role.
# Headless runs print nothing; failure logs to hook error ledger and prints nothing.
_event = str(_payload.get("hook_event_name", "")).strip() if isinstance(_payload, dict) else ""
if _event == "SessionStart" and not _is_headless():
    try:
        from pathlib import Path as _Path

        _hooks_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for _sc_routing in (
            os.path.join(os.path.dirname(_hooks_parent), "scripts"),
            os.path.join(_hooks_parent, "scripts"),
        ):
            if os.path.isdir(_sc_routing) and _sc_routing not in sys.path:
                sys.path.insert(0, _sc_routing)
        import caddis_routing as _crouting

        _resolved = _crouting.resolve(home=_Path.home(), repo=_Path(ROOT))
        _roles = _crouting.DEFAULT_ROUTING.keys()
        _parts = []
        for _role in _roles:
            _models = _resolved.get(_role, [])
            if len(_models) > 1 and _models[-1] == "claude":
                _shown = _models[:-1]
            else:
                _shown = _models or ["claude"]
            _parts.append(f"{_role}→{','.join(_shown)}")
        _line = f"routing: {' · '.join(_parts)}"

        # "Missing" means the machine lacks the tool or key, not that this repo's config leaves the
        # model out of its chains: judge availability on the default table, with no config read.
        _no_config = _Path(ROOT) / ".caddis-no-routing-config"
        _all_resolved = {
            m for _m_list in _crouting.resolve(home=_no_config, repo=_no_config).values()
            for m in _m_list
        }
        _default_models = {m for _m_list in _crouting.DEFAULT_ROUTING.values() for m in _m_list}
        _missing = _default_models - _all_resolved
        _reasons = {
            "agy": "not installed",
            "codex": "not installed",
            "glm": "no key",
            "deepseek": "no key",
        }
        _notes = [f"{m}: {_reasons[m]}" for m in sorted(_missing) if m in _reasons]
        if _notes:
            _line += f" ({'; '.join(_notes)})"
        print(_line)
    except Exception as _exc:
        _hook_note("routing line", _exc)

# ── Claude Code version-change notice (SessionStart) ──────────────────────────
# One line while the running Claude Code version has no section in the caddis upstream watch
# (caddis_upstream_watch.py). Headless runs print nothing; failure logs and prints nothing.
if _event == "SessionStart" and not _is_headless() and os.environ.get("CADDIS_UPSTREAM_WATCH", "1") != "0":
    try:
        from pathlib import Path as _UwPath

        _uw_scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
        if os.path.isdir(_uw_scripts) and _uw_scripts not in sys.path:
            sys.path.insert(0, _uw_scripts)
        import caddis_upstream_watch as _uw

        _uw_line = _uw.notice(os.environ.get("CLAUDE_CODE_EXECPATH"), _UwPath.home())
        if _uw_line:
            print(_uw_line)
    except Exception as _exc:
        _hook_note("upstream watch", _exc)

# Dream Memory surfacing was RETIRED 2026-08-26. It ranked facts by hit count, so the most-repeated
# shell typo always outranked a real insight: 128 of 131 records were `failure-mode`, the top six were
# a month stale with counts of 69-77, and the two genuinely useful records sat at hitCount 1 and never
# surfaced. A count of 77 means that command failed 77 times WHILE its own warning held the top slot —
# the mechanism did not change behaviour. Claude Code's own per-repo memory does the curated job.

# Maintenance nudge (Phase 9): ONE deterministic line when a signal fires — an oversize always-loaded
# AGENTS.md (curator), a dangling DOC-MAP link (/caddis:kb), or a stale doctor run. PURE FILE CHECKS
# via claudster_doctor.nudge_line (no subprocess, no LLM, no auto-fix). Fail-open & silent like every block.
try:
    _sc = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _sc not in sys.path:
        sys.path.insert(0, _sc)
    import claudster_doctor as _cd  # noqa: E402

    _nudge = _cd.nudge_line(ROOT)
    if _nudge:
        print("\n" + _nudge)
except Exception as _exc:
    _hook_note("rules-budget nudge", _exc)

# Tidy nudge (artifact-lifecycle-tidy Phase 3): ONE line when a finished plan/prompt is sitting
# outside done/. Strictly read-only (dry-run scan only, no move) - each session moves only its own
# (`caddis_tidy.py --apply --only`, at /caddis:handoff or /caddis:implement close), never from a SessionStart hook. Fail-open & silent
# like every other block here; an older install without the script just sees nothing.
try:
    from pathlib import Path as _Path

    _sc2 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _sc2 not in sys.path:
        sys.path.insert(0, _sc2)
    import caddis_tidy as _ct  # noqa: E402

    _tidy_nudge = _ct.nudge_line(_Path(ROOT))
    if _tidy_nudge:
        print("\n" + _tidy_nudge)
except Exception as _exc:
    _hook_note("tidy nudge", _exc)

# Output style provisioning: put `Plain.md` where the /config picker looks, once.
#
# This is the ONLY thing that runs "when someone installs caddis" — a Claude Code plugin has no
# install script, so a first session is the first moment any caddis code executes on a new machine.
# It writes a file and NEVER selects it: choosing an output style stays the human's call.
# Prints only when it actually wrote something, because a SessionStart line that fires every
# session is noise, and noise is why the AGENTS.md budget nudge went unread for 1,085 lines.
# Fail-open & silent like every block here.
try:
    _sc3 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _sc3 not in sys.path:
        sys.path.insert(0, _sc3)
    import setup_project_ai as _spa  # noqa: E402

    for _note in _spa.provision_output_style(dry=False):
        if _note.startswith("output style: wrote") or _note.startswith("output style: updated"):
            print("\n[caddis] output style `Plain` is available — pick it in /config > Output style.")
            break

    # Same one-time additive treatment for the todo-tools env key — and, more importantly, a LOUD
    # report when settings.json does not parse. An invalid settings.json makes Claude Code ignore
    # EVERY setting in it, silently: guard mode, permissions, hooks, statusline, plugins. Found
    # live on 2026-08-16, caused by one missing comma in a hand-added line. This is the only place
    # that would ever tell you.
    for _note in _spa.ensure_user_env(dry=False):
        if "NOT VALID JSON" in _note:
            print("\n[caddis] " + _note)
        elif _note.startswith("user env: added"):
            print("\n[caddis] enabled CLAUDE_CODE_ENABLE_TODO_TOOLS in your global settings — "
                  "restart Claude Code to pick it up.")
except Exception as _exc:
    _hook_note("todo-tools env enable", _exc)

# Stable script launcher: keep ~/.caddis/bin/caddis_run.py equal to this plugin's scripts/caddis_run.py.
# Text that a LATER session reads (a relay resume prompt, a restart sheet, a roadmap prompt) names that
# path, never the versioned plugin folder, which is gone after the next update. A copy only when the
# content differs (temp file + os.replace); prints nothing. Fail-open & silent like every block here.
try:
    _sc4 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _sc4 not in sys.path:
        sys.path.insert(0, _sc4)
    import caddis_run as _cr  # noqa: E402

    _cr.install_launcher(os.path.join(_sc4, "caddis_run.py"))
    # The command shims beside it (`agy-loop`: .cmd + .ps1 on Windows, an sh script elsewhere).
    _cr.install_shims()
except Exception as _exc:
    _hook_note("stable launcher refresh", _exc)

# Mid-week cadence nudge: suggest /usage-review when overdue (>7 days) or never run (enough data exists).
# Prefer the current artifact dir, then the older .claude path.
_STAMP = _first_existing(
    _art(".last-usage-review") + [os.path.join(ROOT, ".claude", ".last-usage-review")],
    _art_default(".last-usage-review"),
)
_LOG = _first_existing(
    _art("usage-log.jsonl") + [os.path.join(ROOT, ".claude", "usage-log.jsonl")],
    _art_default("usage-log.jsonl"),
)

try:
    from datetime import datetime as _dt, timezone as _tz

    if os.path.isfile(_STAMP):
        _last_str = open(_STAMP, encoding="utf-8").read().strip()
        _last = _dt.fromisoformat(_last_str)
        if not _last.tzinfo:
            _last = _last.replace(tzinfo=_tz.utc)
        _days_ago = (_dt.now(_tz.utc) - _last).days
        if _days_ago >= 7:
            print(f"\n[USAGE-REVIEW] {_days_ago} days since last usage review — run `/usage-review` to optimise your harness.\n")
    elif os.path.isfile(_LOG):
        # Never reviewed yet; nudge once enough data has accumulated (3+ sessions)
        with open(_LOG, encoding="utf-8") as _fh:
            _lines = [l for l in _fh if l.strip()]
        if len(_lines) >= 3:
            print("\n[USAGE-REVIEW] You have usage data — run `/usage-review` to review patterns and right-size your harness.\n")
except Exception as _exc:
    _hook_note("usage-review nudge", _exc)

# Preload-review nudge: ONE line when the last /preload-review is older than 30 days (or never ran, or the
# stamp is broken), and ONE line when the enabled-plugin set differs from the one stored in the stamp.
# Pure file check: reads the artifact-dir stamp .last-preload-review (two lines: `date:` and `plugins:`) and
# the `enabledPlugins` key of the user's settings.json. Prints nothing when both are fresh. Never blocks,
# never edits. Fail-open & silent like every block here.
# The stamp format and the hash are the ones in scripts/caddis_preload_review.py (read_stamp, plugins_hash).
# They are re-stated here, not imported: in a source checkout this hook's sibling scripts/ folder is
# claude-harness/scripts, which does not hold that module. A hook test checks that the two hashes agree.
try:
    import hashlib as _hashlib
    from datetime import date as _date
    from pathlib import Path as _PPath

    _pr_fields = {}
    _pr_path = _first_existing(_art(".last-preload-review"), _art_default(".last-preload-review"))
    try:
        with open(_pr_path, encoding="utf-8", errors="replace") as _fh:
            for _ln in _fh.read().splitlines():
                _k, _sep, _v = _ln.partition(":")
                if _sep:
                    _pr_fields[_k.strip()] = _v.strip()
        _pr_when = _date.fromisoformat(_pr_fields["date"])
        _pr_hash = _pr_fields.get("plugins", "")
    except (OSError, KeyError, ValueError):
        _pr_when = None
        _pr_hash = ""
    if _pr_when is None or not _pr_hash:
        print("\nPreload review is more than 30 days old (no valid stamp): run /preload-review.")
    else:
        _pr_days = (_date.today() - _pr_when).days  # noqa: DTZ011 - the stamp date is a local calendar day
        if _pr_days > 30:
            print(f"\nPreload review is {_pr_days} days old: run /preload-review.")
        _pr_now = "unknown"
        try:
            with open(_PPath.home() / ".claude" / "settings.json", encoding="utf-8") as _fh:
                _pr_plugins = json.load(_fh).get("enabledPlugins")
            if isinstance(_pr_plugins, dict):
                _pr_now = _hashlib.sha256(
                    "\n".join(sorted(k for k, v in _pr_plugins.items() if v is True)).encode("utf-8")
                ).hexdigest()
        except (OSError, ValueError, AttributeError):
            pass
        if _pr_now != _pr_hash:
            print("\nEnabled plugins changed since the last review: run /context once.")
except Exception as _exc:
    _hook_note("preload-review nudge", _exc)

# Hook health: one line when something has been failing quietly. Throttled to one record
# per hook/feature/error per day, so a hook broken on every call reports once, not always.
# This is the ONLY place the user is told — a second channel is a channel to ignore.
try:
    _health = _hook_summary(ROOT)
    if _health:
        print("")
        print(_health)
except Exception:
    pass  # the health check must never be the thing that breaks the session

try:
    _env_line = _env_switch_line()
    if _env_line:
        print("")
        print(_env_line)
except Exception:
    pass  # the switch line must never be the thing that breaks the session

try:
    _guard_health = _guard_summary()
    if _guard_health:
        print("")
        print(_guard_health)
except Exception:
    pass  # the guard summary must never be the thing that breaks the session

sys.exit(0)
