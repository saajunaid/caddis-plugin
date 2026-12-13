"""PreCompact hook: save what a compaction would lose, and steer the summary.

Claude Code runs this hook before every compaction (trigger `manual` or `auto`; idle compaction is
`auto`). When the hook exits 0, its STDOUT becomes instructions for the summary writer (at most
10,000 characters per hook). So this hook prints short instructions and nothing else: never the relay
text. Until 2026-12-08 `inject_relay.py` ran here, and the previous session's relay steered the
summary of this one.

Three jobs, in this order:
  1. Write this session's state file from the transcript (`.caddis/session-state/<id>.md`), with
     the same code the Stop hook uses (session_end.write_session_state).
  2. Run the DOC-MAP reindex (check_doc_coverage.reindex), additive only, never prune. Only when
     `.caddis/kb/DOC-MAP.md` exists. It runs in a thread with a deadline, so a slow disk cannot use
     the hook's whole timeout.
  3. Print the summary instructions. The manual `/compact <focus>` text (`custom_instructions`)
     comes first. The instructions name this session's facts file (scripts/caddis_facts.py), which
     the SessionStart hook (source `compact`) puts back word for word after the compaction.

Headless runs (CADDIS_HEADLESS non-empty) do job 3 only: a headless run leaves no state file (session_end.py)
and does not change a tracked DOC-MAP. Job 2 runs only when DOC-MAP.md exists; /kb creates it.

Fail-open: nothing here may raise or exit non-zero. A failure goes to the hook error ledger
(scripts/hook_log.py) and the hook goes on. Pure Python, stdlib only, cross-platform.
"""
import json
import os
import sys
import threading

_HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
_SCRIPTS_DIR = os.path.join(os.path.dirname(_HOOKS_DIR), "scripts")
for _p in (_HOOKS_DIR, _SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

REINDEX_DEADLINE_S = 8.0  # hooks.json gives the hook 20 s; state + instructions take well under 1 s
MAX_FOCUS_CHARS = 4000  # the user's /compact focus, cut so the whole output stays under 10,000
MAX_OUTPUT_CHARS = 9000


def _note(feature, exc, root=None):
    """Record that `feature` failed in the hook error ledger. Never raises."""
    try:
        import hook_log  # noqa: E402

        hook_log.record("precompact", feature, exc, root)
    except Exception:
        pass


def _headless() -> bool:
    """Same rule as session_end._headless: any non-empty CADDIS_HEADLESS value. `CADDIS_HEADLESS=` is not headless."""
    return bool(str(os.environ.get("CADDIS_HEADLESS", "")).strip())


def _read_input() -> dict:
    try:
        data = json.load(sys.stdin)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _repo_root(data: dict):
    """Nearest folder at or above the payload's cwd that holds .git, or None. No subprocess."""
    try:
        start = os.path.abspath(str(data.get("cwd") or os.getcwd()))
        current = start
        while True:
            if os.path.exists(os.path.join(current, ".git")):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                return None
            current = parent
    except Exception:
        return None


def _art_dir(root: str) -> str:
    try:
        from claudster_config import artifact_root  # noqa: E402

        return str(artifact_root(root))
    except Exception:
        return os.path.join(str(root), ".caddis")


def write_state(data: dict, root) -> None:
    """Job 1: the session-state file, exactly as the Stop hook writes it."""
    try:
        import session_end  # noqa: E402 - the sibling hook; importing it runs nothing

        session_end.write_session_state(data)
    except Exception as exc:
        _note("session-state write", exc, root)


def reindex_docmap(root, deadline: float = REINDEX_DEADLINE_S) -> bool:
    """Job 2: additive DOC-MAP reindex when the repo has a KB folder. True when it ran to the end."""
    # Only an existing DOC-MAP is updated: creating one is /kb's job, not a side effect of a compaction.
    if not root or not os.path.isfile(os.path.join(_art_dir(root), "kb", "DOC-MAP.md")):
        return False
    done = threading.Event()
    failed = []

    def _run():
        try:
            from pathlib import Path

            import check_doc_coverage  # noqa: E402

            check_doc_coverage.reindex(Path(root), Path(root).name, write=True, prune=False)
        except Exception as exc:
            failed.append(exc)
            _note("DOC-MAP reindex", exc, root)
        finally:
            done.set()

    worker = threading.Thread(target=_run, name="caddis-precompact-reindex", daemon=True)
    worker.start()
    if not done.wait(deadline):
        _note("DOC-MAP reindex", TimeoutError(f"not done after {deadline:g} s"), root)
        return False
    return not failed


def facts_file(root, session_id: str):
    """This session's facts file path (it may not exist yet), or None."""
    if not root or not session_id or not os.path.isdir(_art_dir(root)):
        return None
    try:
        from pathlib import Path

        import caddis_facts  # noqa: E402

        return caddis_facts.facts_path(Path(root), session_id)
    except Exception as exc:
        _note("facts path", exc, root)
        return None


def instructions(custom: str = "", facts=None, headless: bool = False) -> str:
    """The summary instructions. Never the relay text."""
    parts = []
    custom = str(custom or "").strip()
    if custom:
        if len(custom) > MAX_FOCUS_CHARS:
            custom = custom[:MAX_FOCUS_CHARS] + " [cut]"
        parts.append("The user's focus for this summary comes first:\n" + custom + "\n")
    parts.append(
        "caddis summary rules. Keep these items word for word. Do not paraphrase them:\n"
        "- Decisions and answers from the owner (the user). Quote short answers exactly.\n"
        "- PR numbers with their commit SHAs.\n"
        "- Branch names and worktree paths.\n"
        "- Paths of the files that were edited or created.\n"
        "- Open questions that have no answer yet.\n"
        "- The exact next step.\n"
        "- List every open item, promise or owner request from the conversation that is not already a task; "
        "the next turn must create a task for each.\n"
        "- Numbers that were measured: timings, counts, sizes, test results.\n"
        "Drop tool output, file contents, logs and chatter. Keep only the result of a tool call that matters."
    )
    back = "the relay" if not headless else ""
    if facts:
        what = f"this session's facts file ({facts})" + (f" and {back}" if back else "")
    else:
        what = "this session's facts file" + (f" and {back}" if back else "")
    parts.append(
        f"After the compaction, a SessionStart hook puts back {what} word for word. "
        "It also lists every open task from the task list. "
        "Say this in the summary. You do not need to copy their lines into it."
    )
    text = "\n".join(parts)
    return text[:MAX_OUTPUT_CHARS]


def main() -> None:
    data = _read_input()
    root = _repo_root(data)
    headless = _headless()
    if not headless:  # session_end.py: a headless run leaves no state file (and writes no .ended marker)
        write_state(data, root)
        try:
            reindex_docmap(root)
        except Exception as exc:
            _note("DOC-MAP reindex", exc, root)
    try:
        sid = str(data.get("session_id", "") or "").strip()
        text = instructions(data.get("custom_instructions") or "", facts_file(root, sid), headless)
        reconfig = getattr(sys.stdout, "reconfigure", None)
        if reconfig:
            try:
                reconfig(encoding="utf-8", errors="replace")
            except Exception:
                pass
        print(text)
        sys.stdout.flush()
    except Exception as exc:
        _note("summary instructions", exc, root)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
