"""Session facts file: the short list of facts that must survive a compaction.

One file per session at `<repo>/.caddis/session-state/<session-id>.facts` (no `.md` ending: every reader of
`session-state/*.md` takes such a file for a session state file; machine-local, git-ignored with
the rest of session-state). The model adds a line with `add` at the context warn line, at a checkpoint and at a
handoff. The PreCompact hook names the file in the summary instructions, and the SessionStart hook (source
`compact`) puts it back into the context word for word, so these facts do not depend on the summary.

At handoff, lasting items move to git (relay, parking-lot, KB) through the normal docs PR: this file is a
convenience for one session, never the only record.

Commands:
  add   --session-id ID --kind KIND TEXT   add one fact (KIND: decision, owner, pr, path, next, fact)
  show  --session-id ID [--max-chars N]    print the file (cut to N characters, newest kept)
  path  --session-id ID                    print the file path
All commands take --cwd (default: the current folder); the repo root is found from it.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("decision", "owner", "pr", "path", "next", "fact")
MAX_LINES = 60  # fact lines kept; the oldest go first
MAX_TEXT = 400  # characters per fact
SHOW_MAX_CHARS = 6000


def slug(session_id: str) -> str:
    """Same file stem as session_end.py: letters, digits, - and _ only, at most 64 characters."""
    return "".join(c for c in str(session_id or "").strip() if c.isalnum() or c in "-_")[:64]


def repo_root(cwd: str) -> Path | None:
    """Nearest folder at or above cwd that holds .git (a file in a worktree)."""
    p = Path(cwd).resolve()
    for cand in (p, *p.parents):
        if (cand / ".git").exists():
            return cand
    return None


def facts_path(root: Path, session_id: str) -> Path | None:
    """The facts file path, or None for an empty session id."""
    s = slug(session_id)
    if not s:
        return None
    return root / ".caddis" / "session-state" / f"{s}.facts"


def _header(session_id: str) -> str:
    return f"# Session facts ({slug(session_id)[:8]})\n"


def read_lines(path: Path) -> list[str]:
    """The fact lines; [] when the file does not exist. Any other read error is retried once, then raised,
    so a caller never overwrites or drops the facts because of a short lock (Windows antivirus after a rename)."""
    for attempt in (1, 2):
        try:
            return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.startswith("- ")]
        except FileNotFoundError:
            return []
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.1)
    return []


def add(root: Path, session_id: str, kind: str, text: str, now: datetime | None = None) -> Path:
    """Add one fact line. A new `next` replaces the older `next` line. Raises ValueError on bad input."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("text is empty")
    if not (root / ".caddis").is_dir():
        raise ValueError(f"{root} has no .caddis folder")
    path = facts_path(root, session_id)
    if path is None:
        raise ValueError("session id is empty")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%MZ")
    lines = read_lines(path)
    if kind == "next":
        lines = [ln for ln in lines if " [next] " not in ln]
    lines.append(f"- {stamp} [{kind}] {text[:MAX_TEXT]}")
    lines = lines[-MAX_LINES:]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".facts-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_header(session_id) + "\n".join(lines) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def show(root: Path, session_id: str, max_chars: int = SHOW_MAX_CHARS) -> str:
    """The facts text, newest lines kept when it is longer than max_chars; '' when there is none."""
    path = facts_path(root, session_id)
    if path is None:
        return ""
    lines = read_lines(path)
    if not lines:
        return ""
    head = _header(session_id)
    kept: list[str] = []
    size = len(head)
    for ln in reversed(lines):
        if size + len(ln) + 1 > max_chars:
            break
        kept.append(ln)
        size += len(ln) + 1
    kept.reverse()
    cut = len(lines) - len(kept)
    note = f"({cut} older line(s) not shown; full file: {path})\n" if cut else ""
    return head + note + "\n".join(kept) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Session facts that survive a compaction.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("add", "show", "path"):
        p = sub.add_parser(name)
        p.add_argument("--session-id", required=True)
        p.add_argument("--cwd", default=os.getcwd())
        if name == "add":
            p.add_argument("--kind", required=True, choices=KINDS)
            p.add_argument("text", nargs="+")
        if name == "show":
            p.add_argument("--max-chars", type=int, default=SHOW_MAX_CHARS)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if reconfig:
            try:
                reconfig(encoding="utf-8")
            except Exception:
                pass
    root = repo_root(args.cwd)
    if root is None:
        print(f"FACTS: refused: {args.cwd} is in no git repository", file=sys.stderr)
        return 2
    if args.cmd == "path":
        path = facts_path(root, args.session_id)
        if path is None:
            print("FACTS: refused: session id is empty", file=sys.stderr)
            return 2
        print(path)
        return 0
    if args.cmd == "show":
        print(show(root, args.session_id, args.max_chars), end="")
        return 0
    try:
        path = add(root, args.session_id, args.kind, " ".join(args.text))
    except (ValueError, OSError) as exc:
        print(f"FACTS: refused: {exc}", file=sys.stderr)
        return 2
    print(f"FACTS: added [{args.kind}] to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
