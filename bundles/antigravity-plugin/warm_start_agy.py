#!/usr/bin/env python3
"""caddis warm-start hook for agy (Antigravity) — PreInvocation event.

Ports the relay half of claude-harness/hooks/inject_relay.py. agy has NO SessionStart event, so the
nearest equivalent is PreInvocation with `invocationNum == 0` — the first model turn of a session.
**agy's invocations are 0-indexed** (confirmed via a live-fire session against the real `agy` binary
2026-07-30 -- the original code checked `== 1`, which is agy's SECOND turn, so this hook silently
never fired at all until the live check caught it; see .caddis/plans/agy-hooks-port.md step 5).
On that turn only, the workspace's relay doc is injected as an ephemeral step so a fresh agy session
resumes with zero re-discovery. Every later invocation emits nothing (re-injecting the relay on every
turn would burn context and drown the conversation).

Every invocation (not only the first) also marks the session `working` in its status file
`~/.caddis/sessions/<conversationId>.json`, which the caddis hub reads (scripts/caddis_heartbeat.py).

Stdlib-only. The relay logic is self-contained; only the optional helpers (no_window, hook_log,
caddis_heartbeat, repo_freshness) are imported, from the bundle's scripts/ or the source tree.

agy PreInvocation stdin (camelCase protojson):
  {"invocationNum": 1, "initialNumSteps": N, "conversationId": "…", "workspacePaths": ["…"], …}
  NOTE: cwd is the PLUGIN dir, not the workspace — the repo root comes from workspacePaths[0].

agy PreInvocation stdout:
  {"injectSteps": [{"ephemeralMessage": "…"}]}   — or nothing at all.

Fail open: any error, missing relay, or non-first invocation prints NOTHING and exits 0.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

# No child process of this hook opens a console window on Windows (scripts/no_window.py). agy hooks ship
# FLAT at the plugin root with scripts/ beside them; in the source repo scripts/ is one level up.
try:
    _nw_here = os.path.dirname(os.path.abspath(__file__))
    for _nw_cand in (os.path.join(_nw_here, "scripts"), os.path.join(os.path.dirname(_nw_here), "scripts")):
        if os.path.isfile(os.path.join(_nw_cand, "no_window.py")):
            if _nw_cand not in sys.path:
                sys.path.insert(0, _nw_cand)
            break
    from no_window import NO_WINDOW_KW  # noqa: E402
except Exception:  # pragma: no cover - defensive
    NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}

_ARTIFACT_DIRS = (".caddis",)

INJECT_MAX_LINES = 120      # same budget as the Claude Code hook
INJECT_MAX_CHARS = 24000    # hard backstop: an ephemeralMessage should never be a context bomb

# Deliberately duplicated from hooks/inject_relay.py rather than imported — the agy bundle ships
# neither claude-harness/hooks/ nor scripts/, so this file must stay self-contained (same rule the
# guard and the doctor already follow). Keep the two copies in step; the reason they exist is in
# inject_relay.py: injected before the prompt and headed "read before acting", the relay was being
# EXECUTED first by a non-Claude model, ahead of the task the session was actually given.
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

# The freshness report (fetch, then say how far this checkout is from the remote default
# branch) is the ONE piece here that is imported rather than duplicated: the agy bundle ships
# hooks/repo_freshness.py beside this file, listed in runtime-targets.json. In the source repo
# it sits one directory over, so both layouts resolve. Fail open — an older bundle without it
# simply reports no freshness.
try:
    _HOOKS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks")
    if os.path.isdir(_HOOKS_DIR) and _HOOKS_DIR not in sys.path:
        sys.path.append(_HOOKS_DIR)
    import repo_freshness  # noqa: E402
except Exception:
    repo_freshness = None  # type: ignore[assignment]


def freshness_lines(root: str) -> list[str]:
    """Where `root` stands against the remote default branch, once a day; [] on any problem."""
    if repo_freshness is None:
        return []
    try:
        return repo_freshness.daily_report(root)
    except Exception:
        return []


def is_headless() -> bool:
    """True when no human is watching — a run given its task explicitly needs no resume pointer."""
    return str(os.environ.get("CADDIS_HEADLESS", "")).strip().lower() in _TRUTHY


def _first_existing(paths: list[str]) -> str:
    for p in paths:
        try:
            if os.path.isfile(p):
                return p
        except Exception:
            continue
    return ""


def scan_relays(root: str) -> list[tuple[str, dict]]:
    results: list[tuple[str, dict]] = []
    try:
        from caddis_frontmatter import parse
    except Exception:
        _here = os.path.dirname(os.path.abspath(__file__))
        for p in (
            # Source tree: caddis_frontmatter.py is authored in claude-harness/scripts/.
            os.path.join(os.path.dirname(_here), "scripts"),
            # agy plugin: this file sits at the plugin root; scripts are in <plugin>/scripts/.
            os.path.join(_here, "scripts"),
            # Source tree, top-level scripts/ (harmless if the module is not there).
            os.path.join(os.path.dirname(os.path.dirname(_here)), "scripts"),
        ):
            if os.path.isdir(p) and p not in sys.path:
                sys.path.insert(0, p)
        try:
            from caddis_frontmatter import parse
        except Exception:
            def parse(t): return {}

    for d in _ARTIFACT_DIRS:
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


def resolve_relay(root: str, session_id: str = "") -> tuple[str, str | None]:
    """First existing relay doc for `root` and matched workstream name, else ("", None).

    1. Session ID match takes precedence (matching meta['session_id'] with session_id).
    2. Otherwise, if current branch is non-default, match relays by branch/workstream name.
       If exactly 1 match: inject full relay.
    3. If default branch or multiple/no matches: inject index (.caddis/relay.md).
    """
    relays = scan_relays(root)

    # 1. Session ID match takes precedence
    if session_id:
        for path, meta in relays:
            if meta.get("session_id") and str(meta.get("session_id")) == str(session_id):
                ws = meta.get("workstream") or os.path.splitext(os.path.basename(path))[0]
                return path, ws

    # 2. Branch lookup (best-effort)
    try:
        branch = subprocess.run(
            ["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=3, **NO_WINDOW_KW,
        ).stdout.strip()
    except Exception:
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

    # 3. Fallback: index (.caddis/relay.md) or legacy files
    # Index, then the legacy per-branch .claude/relay/<branch>.md, then a root relay.md --
    # the order used before workstream relays existed.
    legacy_branch = []
    if branch and branch not in default_branches:
        legacy_branch = [os.path.join(root, ".claude", "relay", f"{slug}.md")]
    candidates = ([os.path.join(root, d, "relay.md") for d in _ARTIFACT_DIRS] + legacy_branch
                  + [os.path.join(root, "relay.md")])
    idx_path = _first_existing(candidates)
    return idx_path, None


def truncate_relay(text: str) -> str:
    """Cap the injected doc.

    Line pass (from inject_relay.py): over INJECT_MAX_LINES, replace the unbounded `## Done` bullets
    with a one-liner so `## Next step` / the resume prompt is never pushed off-screen; if the section
    headers can't be found, keep the text as-is rather than lose data. Char pass: a hard tail-cut so a
    pathological relay can't blow up the ephemeral message.
    """
    lines = text.splitlines()
    if len(lines) > INJECT_MAX_LINES:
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
        if done_idx is not None and next_step_idx is not None and read_first_idx is not None:
            omitted = len([l for l in lines[done_idx + 1:next_step_idx] if l.strip().startswith("-")])
            summary = f"- [Done section truncated — {omitted} bullets omitted to save context; see git log]"
            text = "\n".join(lines[:done_idx + 1] + [summary, ""] + lines[next_step_idx:])
    if len(text) > INJECT_MAX_CHARS:
        text = text[:INJECT_MAX_CHARS] + "\n\n[…relay truncated — read the file for the rest]"
    return text



def _hook_note(feature, exc, root=None):
    """Record a swallowed failure in the caddis hook ledger. Never raises, never prints.

    agy hooks ship FLAT at the plugin root while hook_log.py ships under scripts/, and in
    the source repo this file sits in claude-harness/agy/ with hook_log.py one level up in
    claude-harness/scripts/. Try both layouts.
    """
    try:
        _here = os.path.dirname(os.path.abspath(__file__))
        for _cand in (os.path.join(_here, "scripts"),
                      os.path.join(os.path.dirname(_here), "scripts")):
            if os.path.isdir(_cand) and _cand not in sys.path:
                sys.path.insert(0, _cand)
        import hook_log as _hl  # noqa: E402
        _hl.record(os.path.basename(__file__).replace(".py", ""), feature, exc, root)
    except Exception:
        pass



def _safe_conversation(conversation):
    return "".join(c for c in str(conversation) if c.isalnum() or c in "-_")[:64]


def _injected_markers(root, conversation):
    """Where the "relay already injected" marker for this conversation may be: (repo marker, temp marker).

    The repo marker lives in `.caddis/.relay-injected/`. The temp marker lives in the user's temp
    folder, keyed by the repo path, for a repo that has no `.caddis/` (the hook must not create one).
    """
    safe = _safe_conversation(conversation)
    if not safe:
        return None, None
    import hashlib
    import tempfile
    repo_marker = os.path.join(str(root), ".caddis", ".relay-injected", safe)
    key = hashlib.sha1(os.path.normcase(os.path.abspath(str(root))).encode("utf-8", "replace")).hexdigest()[:16]
    temp_marker = os.path.join(tempfile.gettempdir(), "caddis-relay-injected", key + "-" + safe)
    return repo_marker, temp_marker


def _already_injected(root, conversation):
    """True when this conversation has had its relay injected before. Fail-open: on any
    error return False, because a duplicate relay is a smaller harm than none at all."""
    try:
        return any(m and os.path.isfile(m) for m in _injected_markers(root, conversation))
    except Exception:
        return False


def _mark_injected(root, conversation):
    """Record that this conversation received its relay. Never raises.

    The marker goes in `.caddis/` when the repo already has it, else in the user's temp folder:
    this hook never creates `.caddis/` in a repo that did not opt in. A failure here means the
    next truncation may re-inject, which is the fail-open direction we want.
    """
    try:
        repo_marker, temp_marker = _injected_markers(root, conversation)
        if not repo_marker:
            return
        marker = repo_marker if os.path.isdir(os.path.join(str(root), ".caddis")) else temp_marker
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("")
    except Exception as _exc:
        _hook_note("agy relay injection marker", _exc, root)


def _status_beat(data, status):
    """Write this agy session's status for the caddis hub (~/.caddis/sessions/). Never raises, never prints.

    caddis_heartbeat.py ships under scripts/ in the agy bundle; in the source repo it is in
    claude-harness/scripts/. Headless runs (review and lane runs) write nothing.
    """
    try:
        if str(os.environ.get("CADDIS_HEADLESS", "")).strip():
            return
        _here = os.path.dirname(os.path.abspath(__file__))
        for _cand in (os.path.join(_here, "scripts"),
                      os.path.join(os.path.dirname(_here), "scripts")):
            if os.path.isfile(os.path.join(_cand, "caddis_heartbeat.py")):
                if _cand not in sys.path:
                    sys.path.insert(0, _cand)
                break
        import caddis_heartbeat as _hb  # noqa: E402
        _hb.agy_beat(data, status, plugin_root=_here)  # the bundle's plugin.json sits beside the hook
    except Exception as _exc:
        _hook_note("agy session status", _exc)

def _workspace_roots(data):
    """Every workspace root in the payload, as a list. Empty when the payload has none.

    agy sends `workspacePaths` as a LIST. All three caddis agy hooks used to read
    `workspacePaths[0]` and treat it as "the workspace" — silently, with no signal that a
    choice had been made. In a single-root workspace that is correct and the behaviour here
    is unchanged. In a MULTI-root workspace it is a coin toss: the hook acts on the first
    root regardless of which one the session is actually working in.

    Nothing on this machine is multi-root today, so this has never fired. It is a live trap
    for exactly the multi-repo workspaces the leakage investigation was about, which is why
    each caller below now handles the list rather than assuming its first element.
    """
    roots = data.get("workspacePaths") if isinstance(data, dict) else None
    if not isinstance(roots, list):
        return []
    return [str(r) for r in roots if isinstance(r, (str, bytes)) and str(r).strip()]

_AGY_WARN_TOKENS = 250_000
_AGY_FORCE_TOKENS = 380_000
_BOT_WARN_TOKENS = 180_000
_BOT_FORCE_TOKENS = 240_000
_CTX_LEVEL_RANK = {"ok": 0, "warn": 1, "force": 2}


def _last_agy_tokens(transcript_path: str, tail_bytes: int = 262_144) -> int | None:
    if not transcript_path or not os.path.isfile(transcript_path):
        return None
    try:
        size = os.path.getsize(transcript_path)
        with open(transcript_path, "rb") as fh:
            fh.seek(max(0, size - tail_bytes))
            lines = fh.read().decode("utf-8", errors="ignore").split("\n")
    except OSError:
        return None
    for line in reversed(lines):
        if '"input_tokens"' not in line and '"cache_read_tokens"' not in line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        try:
            in_tok = int(rec.get("input_tokens") or 0)
            cache_tok = int(rec.get("cache_read_tokens") or 0)
        except (TypeError, ValueError):
            continue
        total = in_tok + cache_tok
        if total > 0:
            return total
    return None


def _ctx_thresholds(roots: list[str]) -> tuple[int, int]:
    role = (os.environ.get("CADDIS_ROLE") or "").strip().lower()
    is_bot = role in ("coordinator", "bot", "core")
    if is_bot:
        warn, force = _BOT_WARN_TOKENS, _BOT_FORCE_TOKENS
    else:
        warn, force = _AGY_WARN_TOKENS, _AGY_FORCE_TOKENS
    # Optional config.toml [context] overrides: global ~/.caddis/config.toml first, then repo overrides on top.
    cfg_paths = [os.path.join(os.path.expanduser("~"), ".caddis", "config.toml")] + [
        os.path.join(r, ".caddis", "config.toml") for r in roots
    ]
    for cfg in cfg_paths:
        if not os.path.isfile(cfg):
            continue
        try:
            in_ctx = False
            with open(cfg, encoding="utf-8", errors="ignore") as fh:
                for raw in fh:
                    line = raw.split("#", 1)[0].strip()
                    if not line:
                        continue
                    if line.startswith("["):
                        in_ctx = line.lower() == "[context]"
                        continue
                    if in_ctx and "=" in line:
                        k, v = [p.strip() for p in line.split("=", 1)]
                        try:
                            n = int(v.replace("_", ""))
                        except ValueError:
                            continue
                        if k == "agy_warn" and not is_bot:
                            warn = n
                        elif k == "agy_force" and not is_bot:
                            force = n
                        elif k == "bot_warn" and is_bot:
                            warn = n
                        elif k == "bot_force" and is_bot:
                            force = n
        except OSError:
            continue
    return warn, force


def _context_advisory(data: dict) -> str:
    """Return a [caddis] context advisory when agy crosses WARN (once) or FORCE (every turn)."""
    if is_headless():
        return ""
    transcript = str(data.get("transcriptPath") or "").strip()
    tokens = _last_agy_tokens(transcript)
    if tokens is None:
        return ""
    roots = _workspace_roots(data)
    warn, force = _ctx_thresholds(roots)
    level = "force" if tokens >= force else ("warn" if tokens >= warn else "ok")
    conv = str(data.get("conversationId") or "default").strip() or "default"
    safe_conv = "".join(c if c.isalnum() or c in "-_" else "_" for c in conv)[:80]
    state_dir = (os.environ.get("CADDIS_AGY_CTX_STATE_DIR") or "").strip() or os.path.join(
        os.path.expanduser("~"), ".caddis", "tmp", "agy-ctx-state"
    )
    state_file = os.path.join(state_dir, f"{safe_conv}.json")
    prev_level = "ok"
    try:
        if os.path.isfile(state_file):
            with open(state_file, encoding="utf-8") as fh:
                prev_level = str(json.loads(fh.read()).get("level") or "ok")
    except Exception:
        prev_level = "ok"
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as fh:
            json.dump({"level": level, "tokens": tokens}, fh)
    except OSError:
        pass
    if level == "ok":
        return ""
    if level == "warn":
        if _CTX_LEVEL_RANK.get(prev_level, 0) >= _CTX_LEVEL_RANK["warn"]:
            return ""
        return (
            f"[caddis] Context is {tokens:,} tokens (agy warn at {warn:,}). "
            "Finish the current card or run /compact (or /caddis:handoff before starting a fresh session)."
        )
    return (
        f"[caddis] Context is {tokens:,} tokens (agy stop line {force:,}). "
        "Start no new card. Update the relay/tasks, run /caddis:handoff, and run /compact or start a fresh session."
    )


def main() -> None:
    try:
        _reconfig = getattr(sys.stdout, "reconfigure", None)
        if _reconfig:
            try:
                _reconfig(encoding="utf-8")
            except Exception as _exc:
                _hook_note("agy stdout utf-8 reconfigure", _exc)
        try:
            data = json.load(sys.stdin)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        # Every invocation: the session is working (the hub's session list). Before the first-turn gate.
        _status_beat(data, "working")
        # SessionStart equivalent: the FIRST invocation only (agy 0-indexes invocationNum, so the
        # first turn is 0, not 1). Later invocations emit only the context advisory if triggered.
        try:
            is_first = int(data.get("invocationNum")) == 0
        except Exception:
            is_first = False
        if not is_first:
            ctx_msg = _context_advisory(data)
            if ctx_msg:
                sys.stdout.write(json.dumps({"injectSteps": [{"ephemeralMessage": ctx_msg}]}))
            return
        if is_headless():
            return
        roots = _workspace_roots(data)
        if not roots:
            return

        # DOUBLE-INJECTION GUARD (2026-08-22). The gate above is `invocationNum == 0`, and
        # agy RESTARTS invocation numbering after a CHECKPOINT truncation. A long session
        # therefore hits invocation 0 a second time mid-conversation and injected the relay
        # again — observed at steps 53 and 56 of one transcript, after a truncation at 50.
        # A relay injected mid-task is worse than noise: it carries a "next step" from a
        # PREVIOUS session, and that has been seen executed in place of the real prompt.
        #
        # Conversation ids are unique per session, so a marker file per id is enough. Stale
        # markers are harmless — they only ever suppress a re-injection into a conversation
        # that already received one.
        conversation = str(data.get("conversationId") or "").strip()

        blocks = []
        for root in roots:
            if conversation and _already_injected(root, conversation):
                continue
            relay, _ws = resolve_relay(root, conversation)
            text = ""
            if relay:
                try:
                    with open(relay, encoding="utf-8") as handle:
                        text = handle.read().strip()
                except Exception as _exc:
                    _hook_note("agy relay read", _exc, root)
            if text:
                # Label the block ONLY when there is more than one root. A single-root session
                # must produce byte-identical output to before this change.
                if len(roots) > 1:
                    blocks.append("relay for " + os.path.basename(root.rstrip("/\\")) + ":")
                blocks.append(truncate_relay(text))

            if conversation and text:
                _mark_injected(root, conversation)

        # agy has no SessionStart event, so this first invocation is also where the freshness
        # report belongs. It is emitted even when there is no relay to inject, and it stays
        # silent in a repo that is clean, level and on the default branch.
        fresh: list[str] = []
        for root in roots:
            fresh.extend(freshness_lines(root))

        if not blocks and not fresh:
            return
        parts = []
        if blocks:
            parts.append(RELAY_FRAME_HEADER + "\n" + "\n\n".join(blocks)
                         + "\n\n" + RELAY_FRAME_FOOTER)
        if fresh:
            parts.append("\n".join(fresh))
        payload = json.dumps({"injectSteps": [{"ephemeralMessage": "\n\n".join(parts)}]})
        sys.stdout.write(payload)
    except Exception:
        return  # fail open: no injection is always better than a broken invocation
    finally:
        sys.exit(0)


if __name__ == "__main__":
    main()
