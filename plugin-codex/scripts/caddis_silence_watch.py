"""Watch a git worktree for signs of life and exit non-zero when it goes silent.

An orchestrating session runs this in the shell beside a background subagent worktree so it can tell a slow agent
from a stuck one without polling from a model. The script only reads git and file metadata; it never writes, locks,
fetches, commits or kills anything.

A sign of life is the newest timestamp (seconds since the epoch) among:
  1. HEAD's commit time (`git log -1 --format=%ct`, or 0 when the repo has no commits yet);
  2. the mtime of every changed or untracked path from `git status --porcelain=v1 -z --untracked-files=all`;
  3. the mtime of every existing `--extra-file` (such as a subagent's log or output file).

Exit codes:
  0  `--max-min` elapsed while the worktree kept showing activity (`WATCH-END: ...`).
  2  invalid arguments or `--worktree` is not a git worktree (`ERROR: not a git worktree: ...`).
  3  no commit, file change or extra-file output for `--silent-min` minutes (`SILENT: ...`).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

_CREATIONFLAGS = 0x08000000 if os.name == "nt" else 0


def _git(worktree: str | Path, *args: str) -> str | None:
    """Run a read-only git command in `worktree` without taking optional locks. Return stdout on exit 0, else None."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        res = subprocess.run(
            ["git", "-C", str(worktree), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            stdin=subprocess.DEVNULL,
            env=env,
            creationflags=_CREATIONFLAGS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout if res.returncode == 0 else None


def last_activity(worktree: str | Path, extra_files: Iterable[str | Path] = ()) -> float:
    """Return the newest sign-of-life timestamp (epoch seconds) in `worktree` and `extra_files`, or 0.0."""
    wt = Path(worktree)
    newest = 0.0
    log_out = _git(wt, "log", "-1", "--format=%ct")
    if log_out and log_out.strip():
        try:
            newest = max(newest, float(log_out.strip()))
        except ValueError:
            pass
    status_out = _git(wt, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status_out:
        entries = status_out.split("\0")
        i = 0
        while i < len(entries):
            rec = entries[i]
            i += 1
            if len(rec) < 4:
                continue
            xy, rel = rec[:2], rec[3:]
            if "R" in xy or "C" in xy:
                i += 1
            try:
                newest = max(newest, (wt / rel).stat().st_mtime)
            except OSError:
                pass
    for path in extra_files or ():
        try:
            newest = max(newest, Path(path).stat().st_mtime)
        except OSError:
            pass
    return newest


def is_silent(now: float, last: float, silent_s: float) -> bool:
    """True when at least `silent_s` seconds have passed since `last`."""
    return now - last >= silent_s


def watch(
    worktree: str | Path,
    silent_min: float = 20,
    poll_s: float = 60,
    max_min: float = 240,
    extra_files: Iterable[str | Path] = (),
    clock=time.time,
    sleep=time.sleep,
) -> int:
    """Poll `worktree` until it is silent for `silent_min` minutes (exit 3) or `max_min` minutes pass (exit 0)."""
    files = list(extra_files or ())
    silent_s = silent_min * 60
    max_s = max_min * 60
    start = float(clock())
    baseline = start  # the loop reads the worktree on its first round
    while True:
        baseline = max(baseline, last_activity(worktree, files))
        now = float(clock())
        if is_silent(now, baseline, silent_s):
            iso = datetime.fromtimestamp(baseline, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            mins = int((now - baseline) // 60)
            print(f"SILENT: no commit, file change or output for {mins} min in {worktree} (last activity {iso})")
            return 3
        if now - start >= max_s:
            print(f"WATCH-END: {max_min} min passed with activity in {worktree}")
            return 0
        sleep(poll_s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Watch a git worktree and exit 3 when it shows no activity for too long.")
    ap.add_argument("--worktree", required=True, help="path to the git worktree to watch")
    ap.add_argument("--silent-min", type=int, default=20, help="minutes without activity before exiting 3 (default: 20)")
    ap.add_argument("--poll-s", type=int, default=60, help="seconds between checks (default: 60)")
    ap.add_argument("--max-min", type=int, default=240, help="minutes before exiting 0 when still active (default: 240)")
    ap.add_argument("--extra-file", nargs="+", action="extend", default=[], help="extra file(s) whose mtime counts")
    args = ap.parse_args(argv)
    for flag, value, least in (("--silent-min", args.silent_min, 1), ("--poll-s", args.poll_s, 1), ("--max-min", args.max_min, 0)):
        if value < least:
            ap.error(f"{flag} must be at least {least} (got {value})")  # exit 2, like a bad worktree
    wt = Path(args.worktree)
    if not wt.is_dir() or (_git(wt, "rev-parse", "--is-inside-work-tree") or "").strip() != "true":
        print(f"ERROR: not a git worktree: {args.worktree}", file=sys.stderr)
        return 2
    return watch(args.worktree, args.silent_min, args.poll_s, args.max_min, args.extra_file)


if __name__ == "__main__":
    raise SystemExit(main())
