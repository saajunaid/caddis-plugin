#!/usr/bin/env python3
"""The one place where caddis calls the Orca CLI (plan caddis-autopilot, task 6.3).

Every function works without Orca: "orca not on PATH" is an answer, never an error. No child opens a console window.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_NO_WINDOW_KW = {"creationflags": _NO_WINDOW} if os.name == "nt" else {}
_ENV_OVERRIDES = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
ORCA_TIMEOUT_S = 10.0
ORCA_RM_TIMEOUT_S = 120.0
ORCA_HOOK_TIMEOUT_S = 3.0  # the session-start hook waits less
# Orca lists the worktrees of every repo, so one cache under ~/.caddis serves all repos. A cold `orca worktree
# list` took 9.5 s on the owner's server (warm: 0.66 s), so a slow call is never killed: it keeps writing its
# `orca-worktrees.<pid>.out` file, and the next session start promotes that file to the cache.
ORCA_CACHE_NAME = "orca-worktrees.json"
ORCA_CACHE_FRESH_S = 600       # a younger cache answers with no orca call
ORCA_CACHE_MAX_AGE_S = 86400   # an older cache is never used
ORCA_PARTIAL_MAX_AGE_S = 3600  # an unreadable .out file older than this is a dead call: delete it
ORCA_CLOCK_SKEW_S = 60         # a cache this far in the "future" is still used (clock resolution); more is not
ORCA_WARM_TIMEOUT_S = 30.0  # setup fills the cache once, so the first session start has an answer


def _key(path: str | os.PathLike) -> str:
    """One spelling for a path: resolved, case-folded and back-slashed on Windows (git and Orca write `E:/x`)."""
    return os.path.normcase(os.path.realpath(str(path)))


def orca_lookup(run: Callable = subprocess.run, which: Callable = shutil.which,
                timeout_s: float = ORCA_TIMEOUT_S) -> tuple[dict[str, str] | None, str]:
    """({normcase(realpath(path)): id}, "") from `orca worktree list`, or (None, why) when the list cannot be trusted.

    None (not on PATH, non-zero exit, timeout, bad JSON, `ok` false, `truncated` true) means NO worktree counts as
    Orca-managed; the caller prints the reason every run (plan decision 7).
    """
    result, why = _orca_json(["orca", "worktree", "list", "--limit", "10000", "--json"], "worktrees", run, which,
                             timeout_s)
    if result is None:
        return None, why
    ids: dict[str, str] = {}
    for wt in result["worktrees"]:
        if isinstance(wt, dict) and wt.get("path") and wt.get("id"):
            ids[_key(str(wt["path"]))] = str(wt["id"])
    return ids, ""


def _orca_json(cmd: list[str], what: str, run: Callable, which: Callable,
               timeout_s: float) -> tuple[dict | None, str]:
    """(result dict, "") from an `orca ... --json` list command whose result holds the list `what`, or (None, why)."""
    if not which("orca"):
        return None, "orca not on PATH"
    try:
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, timeout=timeout_s, check=False, **_NO_WINDOW_KW)
    except subprocess.TimeoutExpired:
        return None, f"orca took longer than {timeout_s:g} s"
    except OSError as exc:
        return None, f"orca could not start: {exc}"
    if proc.returncode != 0:
        text = (proc.stderr or proc.stdout or "").strip()
        return None, f"orca failed: {text.splitlines()[-1] if text else f'exit {proc.returncode}'}"
    try:
        data = json.loads(proc.stdout or "null")
    except ValueError:
        return None, "orca printed bad JSON"
    if not isinstance(data, dict) or not data.get("ok"):
        return None, "orca answered not ok"
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get(what), list):
        return None, "orca printed an unexpected shape"
    if result.get("truncated"):
        return None, "orca terminal list is truncated" if what == "terminals" else "orca list is truncated"
    return result, ""


def orca_terminals(run: Callable = subprocess.run, which: Callable = shutil.which,
                   timeout_s: float = ORCA_TIMEOUT_S) -> tuple[dict[str, set[str]] | None, str]:
    """({normcase(realpath(worktree path)): {terminal handle}}, "") for every live Orca terminal, or (None, why).

    None means "unknown": the caller keeps every Orca-managed worktree, because `orca worktree rm` stops them.
    """
    result, why = _orca_json(["orca", "terminal", "list", "--limit", "10000", "--json"], "terminals", run, which,
                             timeout_s)
    if result is None:
        return None, why
    out: dict[str, set[str]] = {}
    for t in result["terminals"]:
        if isinstance(t, dict) and t.get("worktreePath"):
            out.setdefault(_key(str(t["worktreePath"])), set()).add(str(t.get("handle") or ""))
    return out, ""


def orca_remove(orca_id: str, repo: Path, run: Callable = subprocess.run,
                timeout_s: float = ORCA_RM_TIMEOUT_S) -> str | None:
    """`orca worktree rm --worktree id:<id>`, run from the main checkout: None when Orca says ok, else the problem.

    No --force (a dirty worktree must stay), no --run-hooks (a repo archive hook is not ours to run), no
    --delete-branch (the caller deletes the branches with its own tip checks, which also prove a squash merge).
    """
    cmd = ["orca", "worktree", "rm", "--worktree", f"id:{orca_id}", "--json"]
    try:
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(repo),
                   stdin=subprocess.DEVNULL, timeout=timeout_s, check=False, **_NO_WINDOW_KW)
    except subprocess.TimeoutExpired:
        return f"orca worktree rm took longer than {timeout_s:g} s"
    except OSError as exc:
        return f"orca could not start: {exc}"
    if proc.returncode != 0:
        text = (proc.stderr or proc.stdout or "").strip()
        return f"orca worktree rm failed: {text.splitlines()[-1] if text else f'exit {proc.returncode}'}"
    try:
        data = json.loads(proc.stdout or "null")
    except ValueError:
        return "orca worktree rm printed bad JSON"
    if not isinstance(data, dict) or not data.get("ok"):
        err = data.get("error") if isinstance(data, dict) else None
        code = err.get("code") if isinstance(err, dict) else err
        return f"orca worktree rm answered not ok: {code or 'no error code'}"
    return None


def _start_orca(argv: list[str], out: Path, err: Path) -> subprocess.Popen:
    """The default orca seam: start `argv` with stdout to `out` and stderr to `err`, and do not wait. The caller
    waits with `proc.wait(timeout)`. On a timeout nothing kills the child: it finishes and fills `out`."""
    with open(out, "wb") as fo, open(err, "wb") as fe:
        return subprocess.Popen(argv, stdout=fo, stderr=fe, stdin=subprocess.DEVNULL,
                                env={**os.environ, **_ENV_OVERRIDES}, creationflags=_NO_WINDOW)


def _parse_orca(text: str) -> tuple[dict[str, str] | None, str]:
    """`orca worktree list --json` output -> (path key -> Orca id, "") or (None, reason)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None, "orca returned unreadable JSON"
    if not isinstance(data, dict) or data.get("ok") is not True:
        return None, "orca answered ok=false"
    result = data.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("worktrees"), list):
        return None, "orca returned unreadable JSON"
    if result.get("truncated"):
        return None, "orca list is truncated"
    mapping: dict[str, str] = {}
    for wt in result["worktrees"]:
        if isinstance(wt, dict) and wt.get("path") and wt.get("id"):
            mapping[_key(wt["path"])] = str(wt["id"])
    return mapping, ""


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _remove(*paths: Path) -> None:
    for p in paths:
        try:
            p.unlink()
        except OSError:
            pass  # gone already, or still open: a later session start removes it


def _promote_finished(cache_dir: Path, now: float) -> None:
    """Move the newest complete `orca-worktrees.<pid>.out` (from an earlier slow call) over the cache. Delete the
    complete ones it does not use, and unreadable ones older than ORCA_PARTIAL_MAX_AGE_S. A young unreadable file is
    a call that still runs: leave it."""
    complete: list[tuple[float, Path]] = []
    for out in cache_dir.glob("orca-worktrees.*.out"):
        err = out.with_suffix(".err")
        try:
            mtime = out.stat().st_mtime
        except OSError:
            continue
        text = _read_text(out)
        if text is not None and _parse_orca(text)[0] is not None:
            complete.append((mtime, out))
        elif now - mtime > ORCA_PARTIAL_MAX_AGE_S:
            _remove(out, err)
    complete.sort(reverse=True)
    cache = cache_dir / ORCA_CACHE_NAME
    for i, (mtime, out) in enumerate(complete):
        try:
            newer = i == 0 and (not cache.exists() or mtime > cache.stat().st_mtime)
            if newer:
                os.replace(out, cache)
        except OSError:
            newer = False
        if not newer:
            _remove(out)
        _remove(out.with_suffix(".err"))


def _read_orca_cache(cache_dir: Path, now: float) -> tuple[dict[str, str] | None, float]:
    """(mapping, age in seconds) from the cache, or (None, 0) when it is missing, unreadable or too old."""
    cache = cache_dir / ORCA_CACHE_NAME
    try:
        age = now - cache.stat().st_mtime
    except OSError:
        return None, 0.0
    text = _read_text(cache)
    # time.time() can lag a file's mtime by a few ms on Windows, so a just-written cache can look a little "future"
    if text is None or not -ORCA_CLOCK_SKEW_S <= age < ORCA_CACHE_MAX_AGE_S:
        return None, 0.0
    return _parse_orca(text)[0], max(age, 0.0)


def orca_worktrees(start: Callable, which: Callable, timeout_s: float = ORCA_HOOK_TIMEOUT_S,
                   cache_dir: Path | None = None, now: float | None = None) -> tuple[dict[str, str] | None, str]:
    """Every path Orca manages -> its Orca id, keyed by `_key(path)`. (None, reason) when Orca cannot answer
    completely: not on PATH, a non-zero exit, bad JSON, `ok` false, or `result.truncated` true.

    A cache younger than ORCA_CACHE_FRESH_S answers with no orca call. Otherwise orca runs, and the hook waits at
    most `timeout_s`. When orca is slower, the last cache (up to ORCA_CACHE_MAX_AGE_S old) answers; with no cache it
    is a skip. The slow call is not killed, so the next session start has a fresh cache."""
    now = time.time() if now is None else now
    cache_dir = Path.home() / ".caddis" if cache_dir is None else Path(cache_dir)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _promote_finished(cache_dir, now)
    except OSError:
        pass  # no cache this time: orca still answers below
    cached, age = _read_orca_cache(cache_dir, now)
    if cached is not None and age < ORCA_CACHE_FRESH_S:
        return cached, ""
    exe = which("orca")
    if not exe:
        return None, "orca not on PATH"
    out = cache_dir / f"orca-worktrees.{os.getpid()}.out"
    err = out.with_suffix(".err")
    try:
        proc = start([exe, "worktree", "list", "--limit", "10000", "--json"], out, err)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"orca could not start: {exc}"
    try:
        code = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if cached is not None:
            return cached, ""
        return None, f"orca took longer than {timeout_s:g} s (its answer is cached for the next session start)"
    text, err_text = _read_text(out) or "", _read_text(err) or ""
    if code != 0:
        _remove(out, err)
        last = err_text.strip() or text.strip()
        return None, last.splitlines()[-1].strip() if last else f"orca exited {code}"
    mapping, reason = _parse_orca(text)
    if mapping is None:
        _remove(out, err)
        return None, reason
    try:
        os.replace(out, cache_dir / ORCA_CACHE_NAME)
    except OSError:
        _remove(out)
    _remove(err)
    return mapping, ""


def warm_orca_cache(dry: bool, home: Path | None = None, run=None, which=shutil.which) -> str:
    """Ask orca for its worktree list once and write `~/.caddis/orca-worktrees.json`. Writes only a complete list
    (`ok` true, not truncated). Every failure is a "skipped" line, never an error: setup goes on.
    `CADDIS_NO_ORCA_WARM` skips it."""
    if os.environ.get("CADDIS_NO_ORCA_WARM"):
        return "orca cache: skipped (CADDIS_NO_ORCA_WARM set)"
    exe = which("orca")
    if not exe:
        return "orca cache: skipped (orca not on PATH)"
    root = home or Path(os.environ.get("CADDIS_HOME") or Path.home())
    dest = root / ".caddis" / ORCA_CACHE_NAME
    if dry:
        return f"orca cache: would ask orca once and write {dest}"
    argv = [exe, "worktree", "list", "--limit", "10000", "--json"]
    kw = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
          "timeout": ORCA_WARM_TIMEOUT_S, "stdin": subprocess.DEVNULL, "check": False}
    try:
        if run is not None:  # the test seam
            proc = run(argv, **kw)
        else:
            proc = subprocess.run(argv, **kw, creationflags=0x08000000 if os.name == "nt" else 0)
    except subprocess.TimeoutExpired:
        return f"orca cache: skipped (orca took longer than {ORCA_WARM_TIMEOUT_S:g} s)"
    except OSError as exc:
        return f"orca cache: skipped (orca could not start: {exc})"
    if proc.returncode != 0:
        last = (proc.stderr or proc.stdout or "").strip().splitlines()
        return f"orca cache: skipped ({last[-1].strip() if last else f'orca exited {proc.returncode}'})"
    try:
        data = json.loads(proc.stdout or "null")
    except ValueError:
        data = None
    result = data.get("result") if isinstance(data, dict) and data.get("ok") is True else None
    if not isinstance(result, dict) or not isinstance(result.get("worktrees"), list) or result.get("truncated"):
        return "orca cache: skipped (orca did not return a complete worktree list)"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
        tmp.write_text(proc.stdout, encoding="utf-8")
        os.replace(tmp, dest)
    except OSError as exc:
        _remove(dest.with_name(f"{dest.name}.{os.getpid()}.tmp"))
        return f"orca cache: skipped (could not write {dest}: {exc})"
    return f"orca cache: wrote {dest} ({len(result['worktrees'])} worktrees)"
