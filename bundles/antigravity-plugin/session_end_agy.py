#!/usr/bin/env python3
"""caddis `session_end` hook for agy (Antigravity) — Stop event.

Ports claude-harness/hooks/session_end.py to agy's contract. On Stop, appends ONE session-end record to
the workspace's usage log (`<workspace>/.caddis/usage-log.jsonl`), and marks the session `waiting` in
its status file `~/.caddis/sessions/<conversationId>.json` (the caddis hub's session list). Self-contained (the agy bundle does not
ship claudster_config.py), stdlib-only, and fully defensive:
a Stop hook must never fail the turn, and must not print a non-JSON line to stdout (agy parses Stop-hook
stdout as a `{"decision":…}` object — a stray string trips its "unsupported hook decision" path). So this
does a pure side effect and prints NOTHING: empty stdout is agy's "no decision", while
`{"decision": "continue"}` would stop the session from ending.

It also writes the session's live file (session_state.write_live_agy). Headless runs (CADDIS_HEADLESS set and
non-empty) write only that file, as in the Claude Stop hook. The record is one append with no
transcript read, so it stays here rather than moving to /handoff (Phase 13).

agy Stop stdin (camelCase protojson):
  {"executionNum":N, "terminationReason":"model_stop|max_steps_exceeded|error", "error":"",
   "fullyIdle":true, "conversationId":"…", "workspacePaths":["…"], "transcriptPath":"…", "modelName":"…"}
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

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


def _artifact_root(root: str) -> str:
    return os.path.join(str(root), ".caddis")


def _repo_root(path: str):
    """The git top-level folder that holds `path`, or None when `path` is not inside a repository.

    agy can run with its working folder in a SUB-folder of the repo (a monorepo app). The artifact
    folder belongs at the repo root, where the project's ignore rule (`/.caddis/`) covers it. Creating
    it in the sub-folder left untracked files that every lane had to delete before staging
    (UI-upgrade run, 2026-10-08).
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5, **NO_WINDOW_KW,
        )
        top = done.stdout.strip()
        return os.path.normpath(top) if done.returncode == 0 and top else None
    except Exception:
        return None


def _user_artifact_root() -> str:
    """Where usage goes when the workspace is in no repository: the user's own folder, never the cwd.
    The caller writes there only when it already exists."""
    return _artifact_root(os.path.expanduser("~"))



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

_HEADLESS_MARKERS = ("CADDIS_HEADLESS",)


def _headless() -> bool:
    """True when CADDIS_HEADLESS is set to a non-empty value. `CADDIS_HEADLESS=` is not headless."""
    return any(str(os.environ.get(name, "")).strip() for name in _HEADLESS_MARKERS)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    try:
        import session_state  # scripts/ is on sys.path since the no_window import
        session_state.write_live_agy(data)
        # A headless run that finished its work ended cleanly: it is not a stopped chat.
        if _headless() and data.get("terminationReason") == "model_stop" and data.get("fullyIdle") is not False:
            for root in _workspace_roots(data):
                session_state.release_live(root, data.get("conversationId"))
    except Exception as _exc:
        _hook_note("agy live file", _exc)
    if _headless():
        return
    # The turn ended: the session waits for the user. `fullyIdle: false` means agy is not idle yet: it stays working.
    _status_beat(data, "working" if isinstance(data, dict) and data.get("fullyIdle") is False else "waiting")
    try:
        roots = _workspace_roots(data) or [os.getcwd()]
        # A workspace folder may sit inside a repo: the artifact dir is the REPO ROOT's, not the sub-folder's.
        # A folder in no repository is skipped: it has no project, and its cwd is never a fallback.
        resolved = [top for top in (_repo_root(r) for r in roots) if top]
        # Write the record only to roots that ALREADY have a .caddis dir. A multi-root session's usage
        # belongs to each repo that participates in it, and creating .caddis in a repo that never opted in
        # would be caddis littering someone else's tree.
        targets = []
        for root in resolved:
            art = _artifact_root(root)
            if os.path.isdir(art) and art not in targets:
                targets.append(art)
        if not resolved:
            # No workspace is in a repository. Usage goes to the user's own folder, and only when
            # that folder already exists. It is never created and never the cwd.
            user_art = _user_artifact_root()
            if os.path.isdir(user_art):
                targets = [user_art]
        if not targets:
            return  # nothing has opted in: write nothing
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": "session_end",
            "agent": "agy",
            "conversationId": data.get("conversationId"),
            "executionNum": data.get("executionNum"),
            "terminationReason": data.get("terminationReason"),
            "model": data.get("modelName"),
        }
        for art in targets:
            with open(os.path.join(art, "usage-log.jsonl"), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
    except Exception as _exc:
        _hook_note("agy usage-log write", _exc)  # never fail the turn
    # No stdout: agy interprets a Stop hook's stdout as a decision object.


if __name__ == "__main__":
    main()
