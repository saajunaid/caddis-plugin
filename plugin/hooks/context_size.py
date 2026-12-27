"""UserPromptSubmit + PostToolUse — advise the session when context crosses its warn or stop line.

Reads the latest main-thread usage from the session transcript (via scripts/caddis_ctx_report.py)
and emits a [caddis] advisory when the context level rises to warn or force, and on every
UserPromptSubmit while at force. Lines follow the model's context window:
  warn = min(200,000, window * 60 // 100), force = min(280,000, window * 75 // 100).
The window comes from (1) payload `context_window.context_window_size`, then (2) the status line's
`~/.caddis/sessions/<id>.ctxwindow` file (valid range 50,000..10,000,000), else defaults 200,000 /
280,000 (unchanged on a 1M window; 120,000 / 150,000 on a 200k window). `CADDIS_CTX_WARN` and
`CADDIS_CTX_FORCE` still win when set. The text names one exact command: the checkpoint
(`caddis_handoff.py checkpoint --session-id <id>`), or the full handoff when that script is not
installed. A headless session (CADDIS_HEADLESS truthy) gets no warn text and a BLOCKED force text,
because headless sessions never checkpoint. An unattended session (~/.caddis/UNATTENDED under 16h old
or CADDIS_UNATTENDED truthy) is told to checkpoint and keep working, up to CADDIS_UNATTENDED_MAX_FORCE
(default 6) stop lines per session. Never blocks a tool and always exits 0.

Silent inside a subagent (the payload has agent_id): the transcript_path there gives the main thread's size.
The hook then prints nothing and does not read or write the session's .ctxlevel file. A missing, empty or
null agent_id means the main session.

At warn and at force, a session that is not headless first gets one sentence that names the facts command
(`caddis_facts.py add --session-id <id> --kind <kind> "<text>"`). An auto or idle compaction can come before
the checkpoint, and the facts file (.caddis/session-state/<id>.facts) is what the next context reads back.
The sentence is left out when caddis_facts.py is not installed. A headless session never gets it.

On UserPromptSubmit it also shows a resume-check miss (handoff-resume-check Phase 2). The Stop hook
(session_end.py) writes `.caddis/session-state/<id>.resume`; when it says `miss`, this hook prints one
`[caddis] RESUME CHECK: ...` notice with the rows that are not in the task list and the commands that fix it.
The marker's `notified` field (a sha1 of the missing row numbers) keeps the notice to once per distinct
missing set. The notice and a context message share ONE output object, joined by a blank line. This path
does not import session_state (a large module): it walks up to `.git` and reads one small JSON file.
Only a prompt that names a phase loads it: `session_state.write_live` records the phase, and when another session holds
it, the notice says who and tells the session to ask the owner.
"""
import json
import os
import re
import sys
import time

_HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
for _cand in (
    os.path.join(os.path.dirname(_HOOKS_DIR), "scripts"),
    os.path.join(os.path.dirname(os.path.dirname(_HOOKS_DIR)), "scripts"),
):
    if os.path.isdir(_cand) and _cand not in sys.path:
        sys.path.insert(0, _cand)

_reconfig = getattr(sys.stdout, "reconfigure", None)
if _reconfig:
    try:
        _reconfig(encoding="utf-8")
    except Exception:
        pass

try:
    from caddis_ctx_report import last_context
except Exception:
    sys.exit(0)

_LEVEL_RANK = {"ok": 0, "warn": 1, "force": 2}
_TRUTHY = {"1", "true", "yes", "on"}


def _headless() -> bool:
    return str(os.environ.get("CADDIS_HEADLESS", "")).strip().lower() in _TRUTHY


def _in_subagent(data: dict) -> bool:
    """True when the hook runs for a call inside a subagent: the payload has a non-empty agent_id.

    A main-session payload has no agent_id key (measured, .caddis/kb/context-hook-subagent-probe.md), so a
    missing key, None, "" or blanks all mean the main session. Never use agent_type: it is sometimes absent.
    """
    return bool(str(data.get("agent_id") or "").strip())


def _unattended() -> bool:
    if _headless():
        return False
    if str(os.environ.get("CADDIS_UNATTENDED", "")).strip().lower() in _TRUTHY:
        return True
    marker = os.path.join(os.path.expanduser("~"), ".caddis", "UNATTENDED")
    try:
        return os.path.isfile(marker) and (time.time() - os.path.getmtime(marker) < 16 * 3600)
    except OSError:
        return False


def _find_script(name: str) -> str | None:
    """First existing script: <hooks>/../scripts (plugin; in the source tree this is claude-harness/scripts),
    then <hooks>/../../scripts (source tree root)."""
    for folder in (
        os.path.join(os.path.dirname(_HOOKS_DIR), "scripts"),
        os.path.join(os.path.dirname(os.path.dirname(_HOOKS_DIR)), "scripts"),
    ):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None


def _checkpoint_script() -> str | None:
    return _find_script("caddis_handoff.py")


def _facts_sentence(session_id: str, cwd: str = "") -> str:
    """The first sentence of a warn or stop line: record facts now. Empty when caddis_facts.py is not installed
    or there is no session id. `--cwd` is the payload's cwd, so the facts land in the repo the SessionStart
    hook reads them from, whatever folder the shell is in."""
    script = _find_script("caddis_facts.py")
    if script is None or not str(session_id or "").strip():
        return ""
    at = f' --cwd "{cwd}"' if cwd else ""
    return (
        f'First record this session\'s facts: python "{script}" add --session-id {session_id}{at} '
        '--kind <decision|owner|pr|path|next|fact> "<text>". '
        "Add one line per decision, owner answer, PR number with SHA, and the next step. "
        "An auto or idle compaction can come before the checkpoint. "
    )


def _message(
    level: str,
    n: int,
    warn: int,
    force: int,
    session_id: str,
    unattended: bool = False,
    unattended_count: int = 0,
    unattended_max: int = 6,
    cwd: str = "",
) -> str | None:
    if level == "force":
        first = f"[caddis] Context is {n:,} tokens (stop line {force:,}). "
        if _headless():
            return (
                first + "Headless: finish the current card and commit it. Start no new card. "
                f"Write BLOCKED context {n} and your state (cards done, commits, next card) "
                "where your prompt asks for the end status; a runner relay ends with the line "
                f"STATUS: BLOCKED context {n}. Do not run the checkpoint."
            )
        facts = _facts_sentence(session_id, cwd)
        if unattended:
            if unattended_count > unattended_max:
                return (
                    first + facts + f"Unattended limit: stop line {unattended_count} of {unattended_max} in this session. "
                    "Finish the current card, run /caddis:handoff, send a push notification with the next step, then stop."
                )
            script = _checkpoint_script()
            if script is None:
                return (
                    first + facts + "Write the relay with /caddis:handoff, then keep working on the plan. "
                    "Do not stop and do not ask for /clear."
                )
            return (
                first + facts + "Unattended: finish the current card. At the card end, when no agent or background command runs, run the checkpoint: "
                f'python "{script}" checkpoint --session-id {session_id}. '
                "Then keep working on the plan. Auto-compact will shorten the context and bring the relay back. "
                "Do not stop and do not ask for /clear."
            )
        script = _checkpoint_script()
        if script is None:
            return first + facts + "Finish the current card, then write the handoff (/caddis:handoff) and ask for /clear."
        return (
            first + facts + "Finish the current card, then start no new card. At the card end, when no agent or background command runs, run the checkpoint: "
            f'python "{script}" checkpoint --session-id {session_id}. Then ask for /clear.'
        )
    if _headless():
        return None
    first = f"[caddis] Context is {n:,} tokens (warn at {warn:,}). "
    script = _checkpoint_script()
    facts = _facts_sentence(session_id, cwd)
    if unattended:
        if script is None:
            return (
                first + facts + "Write the relay with /caddis:handoff, then keep working on the plan. "
                "Do not stop and do not ask for /clear."
            )
        return (
            first + facts + f'Unattended: at the next card end, run the checkpoint: python "{script}" checkpoint --session-id {session_id}. '
            "Then keep working on the plan. Do not stop and do not ask for /clear."
        )
    if script is None:
        return first + facts + "Write the handoff (/caddis:handoff), then ask for /clear."
    return (
        first + facts + f'At the next card end, run the checkpoint: python "{script}" checkpoint --session-id {session_id}. '
        "If 1 card or less is left in the phase, finish the phase and run /caddis:handoff instead."
    )


def _env_int(name: str, default: int) -> int:
    """Integer from the environment. A bad value is named on stderr and the default is used.

    Before, a bad value raised inside main(), the blanket except swallowed it, and the hook went silent.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        print(f"[caddis] {name}={raw!r} is not a whole number; using the default {default}.", file=sys.stderr)
        return default


_WINDOW_MIN = 50_000
_WINDOW_MAX = 10_000_000
_DEFAULT_WARN = 200_000
_DEFAULT_FORCE = 280_000


def _valid_window(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if _WINDOW_MIN <= value <= _WINDOW_MAX else None


def _session_window(session_id: str, data: dict | None = None) -> int | None:
    """Model context window in tokens, or None when unknown or outside 50,000..10,000,000.

    Reads in order:
    1. data["context_window"]["context_window_size"] when it is a valid positive int;
    2. ~/.caddis/sessions/<session_id>.ctxwindow written by the status line;
    3. None (caller falls back to 200k warn / 280k stop defaults).
    """
    if isinstance(data, dict):
        cw = data.get("context_window")
        if isinstance(cw, dict):
            from_payload = _valid_window(cw.get("context_window_size"))
            if from_payload is not None:
                return from_payload
    if not session_id or "/" in session_id or "\\" in session_id or session_id in (".", ".."):
        return None
    window_file = os.path.join(os.path.expanduser("~"), ".caddis", "sessions", f"{session_id}.ctxwindow")
    try:
        with open(window_file, encoding="utf-8") as fh:
            raw = fh.read().strip()
        return _valid_window(int(raw))
    except (OSError, ValueError):
        return None


def _lines_for_window(window: int | None) -> tuple[int, int]:
    """(warn, force) defaults for `window`: 200k/280k on 1M+ or unknown, 60%/75% below."""
    if window is None:
        return (_DEFAULT_WARN, _DEFAULT_FORCE)
    return (min(_DEFAULT_WARN, window * 60 // 100), min(_DEFAULT_FORCE, window * 75 // 100))


_RESUME_MAX_ROWS = 5


def _repo_root(start: str) -> str | None:
    """The nearest folder at or above `start` holding `.git` (a folder, or a worktree's file); None outside a repo."""
    current = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _artifact_dir(root: str) -> str:
    try:
        from claudster_config import artifact_root
        return str(artifact_root(root))
    except Exception:
        return os.path.join(root, ".caddis")


def _caddis_run_prefix() -> str:
    try:
        from caddis_run import stable_prefix
        return stable_prefix()
    except Exception:
        home = os.path.join(os.path.expanduser("~"), ".caddis", "bin", "caddis_run.py").replace("\\", "/")
        return f'python "{home}"'


def _resume_notice(data: dict) -> str:
    """The resume-check notice for this prompt, or "". UserPromptSubmit only.

    Prints when the marker of the Stop hook says `miss` and its `notified` differs from a sha1 of the sorted
    missing row numbers; then writes that sha1 to `notified`, so the same set is shown once. Never raises."""
    try:
        if str(data.get("hook_event_name") or "").strip() != "UserPromptSubmit":
            return ""
        slug = "".join(c for c in str(data.get("session_id") or "") if c.isalnum() or c in "-_")[:64]
        if not slug:
            return ""
        root = _repo_root(str(data.get("cwd") or "").strip() or os.getcwd())
        if not root:
            return ""
        marker = os.path.join(_artifact_dir(root), "session-state", slug + ".resume")
        try:
            with open(marker, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            return ""
        if not isinstance(state, dict) or state.get("state") != "miss":
            return ""
        missing = [m for m in state.get("missing") or [] if isinstance(m, list) and len(m) == 2]
        relay = str(state.get("relay") or "")
        if not missing or not relay:
            return ""
        import hashlib

        keys = sorted(str(num) or str(subject) for num, subject in missing)
        digest = hashlib.sha1(json.dumps(keys).encode("utf-8")).hexdigest()
        if state.get("notified") == digest:
            return ""
        expected = int(state.get("expected") or 0)
        loaded = int(state.get("loaded") or 0)
        shown = "; ".join("#%s %s" % (num, subject) for num, subject in missing[:_RESUME_MAX_ROWS])
        if len(missing) > _RESUME_MAX_ROWS:
            shown += "; +%d more" % (len(missing) - _RESUME_MAX_ROWS)
        text = (
            f"[caddis] RESUME CHECK: {expected - loaded} of {expected} open rows of .caddis/relay/{relay}.tasks.md "
            f"are not in your task list: {shown}. Load each with TaskCreate (subject unchanged). If one is done, "
            f'close it: {_caddis_run_prefix()} session_state.py tasks-close --relay {relay} --row <#> --reason "<why>".'
        )
        state["notified"] = digest
        tmp = marker + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(state, ensure_ascii=False) + "\n")
            os.replace(tmp, marker)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return ""  # could not record it: stay silent rather than repeat on every prompt
        return text
    except Exception:
        return ""


def _autosave_possible(cwd: str) -> bool:
    """A cheap check, so that a repo without [autosave] does not pay the import of session_state on every prompt."""
    here = os.path.abspath(cwd)
    while not os.path.exists(os.path.join(here, ".git")) and os.path.dirname(here) != here:
        here = os.path.dirname(here)
    try:
        with open(os.path.join(here, ".caddis", "config.toml"), encoding="utf-8", errors="replace") as fh:
            return "autosave" in fh.read()
    except OSError:
        return False


def _hold_notice(data: dict) -> str:
    """Save the request in the live file. Who else holds the phase that this prompt names, or ""."""
    prompt = str(data.get("prompt") or "")
    system = prompt.lstrip().startswith(("<", "[SYSTEM NOTIFICATION"))
    cwd = str(data.get("cwd") or os.getcwd())
    if data.get("hook_event_name") != "UserPromptSubmit" or system or not _autosave_possible(cwd):
        return ""
    try:
        import session_state
        held = session_state.write_live(cwd, data.get("session_id"), "claude", request=prompt)
        return held if re.search(r"\bphase|#\d", prompt, re.I) else ""
    except Exception:
        return ""


def _context_message(data: dict) -> str | None:
    """The context-size advisory for this event, or None."""
    session_id = str(data.get("session_id") or "").strip()
    transcript_path = str(data.get("transcript_path") or "").strip()
    hook_event_name = str(data.get("hook_event_name") or "").strip()
    if not session_id or not transcript_path or not hook_event_name:
        return None
    if "/" in session_id or "\\" in session_id or session_id in (".", ".."):
        return None

    warn_default, force_default = _lines_for_window(_session_window(session_id, data))
    WARN = _env_int("CADDIS_CTX_WARN", warn_default)
    FORCE = _env_int("CADDIS_CTX_FORCE", force_default)

    n = last_context(transcript_path)
    if n is None:
        return None

    if n >= FORCE:
        level = "force"
    elif n >= WARN:
        level = "warn"
    else:
        level = "ok"

    sessions_dir = os.path.join(os.path.expanduser("~"), ".caddis", "sessions")
    state_file = os.path.join(sessions_dir, f"{session_id}.ctxlevel")

    stored_level = "ok"
    try:
        with open(state_file, encoding="utf-8") as fh:
            raw = fh.read().strip()
        if raw in _LEVEL_RANK:
            stored_level = raw
    except OSError:
        pass

    try:
        os.makedirs(sessions_dir, exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as fh:
            fh.write(level)
    except OSError:
        pass

    risen = _LEVEL_RANK[level] > _LEVEL_RANK[stored_level]
    should_emit = (
        risen
        or (level == "force" and hook_event_name == "UserPromptSubmit")
    )
    if not should_emit:
        return None

    unattended = _unattended()
    unattended_max = _env_int("CADDIS_UNATTENDED_MAX_FORCE", 6)
    unattended_count = 0
    if unattended and level == "force":
        count_file = os.path.join(sessions_dir, f"{session_id}.unattended")
        try:
            with open(count_file, encoding="utf-8") as fh:
                unattended_count = int(fh.read().strip())
        except (OSError, ValueError):
            unattended_count = 0
        if risen:
            unattended_count += 1
            try:
                os.makedirs(sessions_dir, exist_ok=True)
                with open(count_file, "w", encoding="utf-8") as fh:
                    fh.write(str(unattended_count))
            except OSError:
                pass

    msg = _message(
        level,
        n,
        WARN,
        FORCE,
        session_id,
        unattended=unattended,
        unattended_count=unattended_count,
        unattended_max=unattended_max,
        cwd=str(data.get("cwd") or "").strip(),
    )
    return msg or None


def main() -> None:
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict):
            return
        if _in_subagent(data):
            return
        notice = _resume_notice(data)
        try:
            msg = _context_message(data)
        except Exception:
            msg = None
        text = "\n\n".join(part for part in (notice, _hold_notice(data), msg) if part)
        if not text:
            return
        out = {
            "systemMessage": text,
            "hookSpecificOutput": {
                "hookEventName": str(data.get("hook_event_name") or "").strip(),
                "additionalContext": text,
            },
        }
        print(json.dumps(out), flush=True)
    except Exception:
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)
