"""Stop hook: write this session's state file, and nothing else.

The same script also runs on `SessionEnd` (hooks.json). There it writes only an `<id>.ended`
marker next to the state file, so the SessionStart live-peer warning does not call a session that
was just closed or cleared (`/clear` starts a NEW session id) a live peer.

`Stop` fires at the end of EVERY assistant turn in EVERY session, so whatever runs here is a
per-turn tax. Since Phase 13 (2026-09-27) it has one job: render
`.caddis/session-state/<session-id>.md` from the tail of the transcript (see session_state.py).
Since handoff-resume-check Phase 2 it also writes `<session-id>.resume`: the resume check of a session whose
first prompt names `.caddis/relay/<ws>.tasks.md`. After that marker says ok or skip, the check is one file read.

Moved to `/handoff`, which runs once per session instead of once per turn:
  - the token/skill usage record (`session_state.py usage`) — it used to parse the whole
    transcript twice more and append a duplicate cumulative record every turn;
  - pruning the state folder (`session_state.py prune`);
  - the relay / knowledge-transfer reminder, which /handoff's own Step 1 already states.

Rules this file keeps:
  - Headless runs (CADDIS_HEADLESS set and non-empty) write only the live file, and only where
    `[autosave]` is on (session_state.write_live).
  - No subprocess: the repo root is found by walking up to the nearest `.git`.
  - Opt-in only: it writes nothing unless that repo already has a `.caddis/` folder, and
    nothing at all outside a git repository. It never creates `.caddis/` itself.
  - Fail-open: nothing here may raise or exit non-zero, and it prints nothing.

Cross-platform (pure Python, stdlib only).
"""
import json
import os
import sys
from datetime import datetime, timezone

# Shared artifact-dir resolution (scripts/claudster_config.py) with an inline fallback — a Stop
# hook must never die on an import problem.
try:
    _CFG_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
    if _CFG_SCRIPTS not in sys.path:
        sys.path.insert(0, _CFG_SCRIPTS)
    from claudster_config import artifact_root  # noqa: E402
except Exception:  # pragma: no cover — defensive
    def artifact_root(root):
        return os.path.join(str(root), ".caddis")

# Session-state capture. Optional by construction: if the module is missing or fails to
# import, the hook does nothing. A recovery aid that could break a turn would cost more than
# the sessions it saves.
try:
    from session_state import (  # noqa: E402
        extract_state, read_carry, read_task_store, record_worktrees, render, repo_root_or_none,
        release_live, resume_check_on_stop, with_task_store, write_live, write_state,
    )
except Exception:  # pragma: no cover — defensive
    extract_state = None

_HEADLESS_MARKERS = ("CADDIS_HEADLESS",)


def _headless() -> bool:
    """True when CADDIS_HEADLESS is set to a non-empty value. `CADDIS_HEADLESS=` is not headless."""
    return any(str(os.environ.get(name, "")).strip() for name in _HEADLESS_MARKERS)


def _read_input() -> dict:
    try:
        data = json.load(sys.stdin)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _opted_in_root(data: dict):
    """(repo root, artifact dir) for the payload's cwd, or None when there is nothing to write to.

    Anchor to the repo the SESSION is operating in (the payload's cwd), not the hook process's
    launch cwd. Mirrors guard.py. The root is the nearest folder holding `.git` (a FILE in a
    worktree), found without a `git rev-parse` subprocess.
    """
    root = repo_root_or_none(str(data.get("cwd") or os.getcwd()))
    if not root:
        return None  # in no git repository: there is no project to attach state to
    art_dir = str(artifact_root(root))
    if not os.path.isdir(art_dir):
        return None  # the repo never opted in: the hook must not create the artifact folder
    return root, art_dir


def _slug(data: dict) -> tuple:
    sid = str(data.get("session_id", "") or "").strip()
    return sid, "".join(c for c in sid if c.isalnum() or c in "-_")[:64]


def write_session_state(data: dict, live_only: bool = False):
    """Render this session's state file from the transcript named in `data`, and write its live file (contract C2
    of the plan caddis-autopilot). `live_only`: a headless run leaves only the live file.

    Shared with hooks/precompact.py, so a compaction writes the same file the same way.
    Returns the path written, or None when there is nothing to write to. It does not check
    CADDIS_HEADLESS (the caller decides) and it MAY raise: each caller catches.
    """
    if extract_state is None:
        return None
    found = _opted_in_root(data)
    if not found:
        return None
    root, art_dir = found
    # ONE FILE PER SESSION, not one shared name: two sessions routinely share a working
    # tree, and a flat name let whichever stopped last overwrite the other. Falls back to
    # the flat name when the payload carries no session id (the layout inject_relay.py
    # still reads). The flat file is shared, so it never seeds a carry.
    sid, slug = _slug(data)
    if slug:
        target = os.path.join(art_dir, "session-state", slug + ".md")
        carry = read_carry(target)
    else:
        target = os.path.join(art_dir, "session-state.md")
        carry = None
    transcript = str(data.get("transcript_path", "") or "")
    state = extract_state(transcript, carry=carry)
    have_transcript = os.path.isfile(transcript)
    store = None
    if have_transcript:
        # The task store holds every task; the transcript tail loses the early ones (9 Dec 2026). With no
        # transcript nothing is rewritten: a tasks-only file would replace a fuller previous one.
        # ONE store read per Stop: the resume check below uses the same list.
        store = read_task_store(sid)
        state = with_task_store(state, sid, store=store)
        write_live(root, sid, "claude", state)
    if live_only:
        return None
    record_worktrees(state, sid)  # new `git worktree add` calls go to the created list; render reads it by the same id
    text = render(state, {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "session": sid,
        "branch": state.get("branch", ""),
        "root": root,
    })
    write_state(target, text)
    if have_transcript and slug:
        try:
            # A resumed session loaded every open row of its tasks file? The marker it writes is read by the
            # next UserPromptSubmit (context_size.py), which shows a miss once. After ok or skip it is one read.
            resume_check_on_stop(art_dir, sid, transcript, store)
        except Exception:
            pass  # the check is an aid: it never stops the state write or the turn
    return target


def main() -> None:
    data = _read_input()
    if extract_state is None:
        return
    try:
        if str(data.get("hook_event_name", "") or "") == "SessionEnd":
            release_live(str(data.get("cwd") or os.getcwd()), _slug(data)[0])
            if _headless():
                return
            found = _opted_in_root(data)
            _sid, slug = _slug(data)
            if found and slug and os.path.isdir(os.path.join(found[1], "session-state")):
                with open(os.path.join(found[1], "session-state", slug + ".ended"), "w",
                          encoding="utf-8") as marker:
                    marker.write(str(data.get("reason", "") or "ended") + "\n")
            return
        write_session_state(data, live_only=_headless())
    except Exception:
        pass  # never let a recovery aid break the turn it is trying to protect


if __name__ == "__main__":
    main()
    sys.exit(0)
