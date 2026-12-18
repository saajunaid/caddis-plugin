#!/usr/bin/env python3
"""caddis_local_sync.py: fast-forward a local checkout's default branch to origin, when that is safe.

Plan `.caddis/plans/local-checkout-sync.md`, Phase 1. bot:core merges PRs on GitHub. Nothing moved the local checkout
(`<projects root>/<repo>`) afterwards, and dev services serve from those checkouts, so they ran old code.

Usage:
    python caddis_local_sync.py sync --repo-path <path> [--dry-run] [--json] [--timeout <s>]
    python caddis_local_sync.py sweep [--root <dir>] [--dry-run] [--json] [--timeout <s>]
                                      [--no-window] [--log-file <path>] [--keep-days <n>]
    python caddis_local_sync.py --install-task [--root <dir>] [--log-file <path>] [--keep-days <n>]
                                               [--interval-min <n>] [--task-name <name>] [--dry-run] [--json]
    python caddis_local_sync.py install-task [same options as --install-task]

One line per repo:
    OK <repo>: <old>..<new>            the checkout moved (with --dry-run: "(dry run: not merged)")
    LEVEL <repo>                       already at origin/<default>
    SKIP <repo>: <reason>              nothing was changed; the reason says why
    INTERRUPTED <repo>: <reason>       the merge was killed at its limit (900 s); HEAD may have moved, look at it
    DEPS <repo>: <files> changed; sync the venv and restart its service

SAFE BY CONSTRUCTION. The only write is `git merge --ff-only <sha of origin/<default>>`, and only when HEAD is the
default branch. The tool never stashes, resets, switches, commits, cleans or deletes. It merges the sha it checked,
not the ref name, so a fetch by another process in between cannot move it further than it checked.
Before the merge it skips the repo when:
  - the checkout is busy: index.lock, MERGE_HEAD, REBASE_HEAD, CHERRY_PICK_HEAD, REVERT_HEAD, rebase-merge/ or
    rebase-apply/ exists in the git dir (a peer session or a person is in the middle of something);
  - HEAD is detached or on another branch;
  - local commits are not on origin (ahead or diverged);
  - an uncommitted, staged or untracked file is one the merge changes;
  - a file the merge adds already exists on disk. git overwrites an IGNORED file without asking, so this check is the
    only thing that keeps it.
Uncommitted changes in other files stay as they are: a fast-forward keeps them, as git always does.

DEPS. When the fast-forward changes pyproject.toml, uv.lock, requirements*.txt, package.json or package-lock.json
(at any depth), a DEPS line names them. The tool does not sync a venv or restart a service: the repo owner does.

FAIL OPEN. Every git call runs through `caddis_roadmap.run_bounded`: a timeout, in its own process group and (Windows)
job object, so a hung `git-remote-https` dies with git. GIT_TERMINAL_PROMPT=0 and GCM_INTERACTIVE=never, so no
credential prompt can block it. The child env drops GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_COMMON_DIR and
GIT_OBJECT_DIRECTORY, so a caller inside a git hook cannot point every repo at its own git dir. A timeout or an error is a SKIP line, never a crash; only a killed merge is an INTERRUPTED line. The exit code is 0 unless the
arguments are wrong (2).

--dry-run fetches origin (that moves only remote-tracking refs, as the session-start freshness hook does) and then
reports what a sync would do. It changes no branch, index or working file.

Projects root for `sweep`: --root, else CADDIS_PROJECTS_ROOT, else the parent folder of the caddis source checkout
(a linked worktree of it maps to its main checkout).
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SCRIPTS = os.path.dirname(os.path.abspath(__file__))
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from caddis_roadmap import BoundedTimeout, run_bounded  # noqa: E402

SCRIPT_PATH = Path(__file__).resolve()
GIT: list[str] = ["git"]            # tests point this at a fake git
CLAUDE: list[str] | None = None     # None -> CLAUDE_CLI_COMMAND or `claude` on PATH; [] -> disabled (tests)
ORCA: str | None = None             # passed to caddis_orca_setup.wave_freeze_status(ORCA)
CLAUDE_MARKETPLACE = "caddis"
CLAUDE_PLUGIN = "caddis@caddis"
AGY_PLUGIN = "caddis@agy"
AGY_PLUGIN_FOLDER = "caddis"
AGY_BUNDLE_FOLDER = "antigravity-plugin"
AGY_REQUIRED_FILES = ("plugin.json", "hooks.json", "guard_agy.py")
_UNSET = object()
DEFAULT_TIMEOUT_S = 60.0            # per git call
# The merge step gets a long limit: an LFS smudge or a slow post-merge hook can pass 60 s, and a kill mid-checkout
# leaves half-written files and a stale index.lock. The limit is the larger of this and --timeout.
MERGE_TIMEOUT_S = 900.0
# A junction is a reparse point of this kind (Windows). Python 3.11 has no os.path.isjunction.
_REPARSE_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
EXIT_OK, EXIT_USAGE = 0, 2
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

TASK_NAME = "caddis-local-sync-sweep"
TASK_INTERVAL_MIN = 15
DEFAULT_LOG_KEEP_DAYS = 7
TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LOG_HEADER_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\]\s")
_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)

BUSY_FILES = ("index.lock", "MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
BUSY_DIRS = ("rebase-merge", "rebase-apply")
DEPS_PATTERNS = ("pyproject.toml", "uv.lock", "requirements*.txt", "package.json", "package-lock.json")
# Background maintenance off for every call: a `gc --auto` killed with the job could leave its lock behind.
_GIT_CONFIG = ("-c", "gc.auto=0", "-c", "maintenance.auto=false")


@dataclass
class Result:
    repo: str
    path: str
    status: str                     # OK | LEVEL | SKIP | INTERRUPTED
    old: str = ""
    new: str = ""
    reason: str = ""
    deps: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass
class PluginResult:
    plugin: str = CLAUDE_PLUGIN
    status: str = "ABSENT"          # OK | SKIP | ERROR | ABSENT
    reason: str = ""
    dry_run: bool = False


@dataclass
class AgySwapResult:
    swapped: bool = False
    reason: str = ""                # swapped | stage-failed | stage-rejected | first-install | in-use | swap-failed
    staged: str = ""
    kept: str = ""
    detail: str = ""


class _GitTimeout(Exception):
    pass


def _git(cwd: Path, *args: str, timeout: float = DEFAULT_TIMEOUT_S, strip: bool = True) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of one bounded git call. Raises _GitTimeout on a timeout.

    run_bounded gives the child GIT_TERMINAL_PROMPT=0 and GCM_INTERACTIVE=never. Pass strip=False for -z output:
    a path may start or end with a space."""
    argv = [*GIT, *_GIT_CONFIG, *args]
    what = f"git {args[0]}" if args else "git"
    try:
        proc = run_bounded(argv, timeout, what, capture=True, cwd=cwd)
    except BoundedTimeout:
        raise _GitTimeout(f"{what} timed out after {timeout:g} s")
    out = proc.stdout or ""
    return proc.returncode, (out.strip() if strip else out), (proc.stderr or "").strip()


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return "no message"


def _busy_marker(git_dir: Path) -> str | None:
    """The first marker that says someone is in the middle of a git operation here, else None."""
    for name in BUSY_FILES:
        if (git_dir / name).exists():
            return name
    for name in BUSY_DIRS:
        if (git_dir / name).is_dir():
            return name
    return None


def _norm(path: str) -> str:
    path = path.replace("\\", "/")
    return path.lower() if os.name == "nt" else path


def _dirty_paths(top: Path, timeout: float) -> set[str] | None:
    """Every path `git status` reports (modified, staged, untracked, both sides of a rename). None when git fails."""
    rc, out, _ = _git(top, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all",
                      timeout=timeout, strip=False)
    if rc != 0:
        return None
    paths: set[str] = set()
    parts = out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.add(entry[3:])
        if ("R" in entry[:2] or "C" in entry[:2]) and i < len(parts):
            paths.add(parts[i])
            i += 1
    return paths


def _is_junction(path: Path) -> bool:
    try:
        return getattr(os.lstat(path), "st_reparse_tag", 0) == _REPARSE_MOUNT_POINT
    except OSError:
        return False


def _blocked_by_disk(top: Path, added: list[str]) -> list[str]:
    """Added paths the working tree is not ready for: the path itself exists, or a parent folder of it is a file or
    a link. git would delete or overwrite an IGNORED file in either case, without asking."""
    hits = []
    for p in added:
        parts = p.split("/")
        if os.path.lexists(top / p):
            hits.append(p)
            continue
        for i in range(1, len(parts)):
            anc = top.joinpath(*parts[:i])
            if os.path.lexists(anc) and (os.path.islink(anc) or _is_junction(anc) or not anc.is_dir()):
                hits.append(p)
                break
    return sorted(hits)


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def _deps(changed: list[str]) -> list[str]:
    return sorted(p for p in changed if any(fnmatch.fnmatch(p.rsplit("/", 1)[-1], pat) for pat in DEPS_PATTERNS))


def sync_repo(path: Path | str, dry_run: bool = False, timeout: float = DEFAULT_TIMEOUT_S) -> Result:
    """Sync one checkout. Never raises: any failure is a SKIP result."""
    path = Path(path)
    result = Result(repo=path.name, path=str(path), status="SKIP", dry_run=dry_run)
    try:
        return _sync(path, result, dry_run, timeout)
    except _GitTimeout as exc:
        result.status, result.reason = "SKIP", str(exc)
    except Exception as exc:  # noqa: BLE001 - fail open: one bad repo must not stop a sweep
        result.status, result.reason = "SKIP", f"internal error: {type(exc).__name__}: {exc}"
    return result


def _skip(result: Result, reason: str) -> Result:
    result.status, result.reason = "SKIP", reason
    return result


def _sync(path: Path, result: Result, dry_run: bool, timeout: float) -> Result:
    rc, top_s, _ = _git(path, "rev-parse", "--show-toplevel", timeout=timeout)
    if rc != 0 or not top_s:
        return _skip(result, "not a git repository")
    top = Path(top_s)
    if not _same_folder(top, path):
        return _skip(result, f"not the top folder of a git repository (the repository is {top})")
    rc, git_dir_s, _ = _git(top, "rev-parse", "--absolute-git-dir", timeout=timeout)
    if rc != 0 or not git_dir_s:
        return _skip(result, "cannot find the git dir")
    git_dir = Path(git_dir_s)

    marker = _busy_marker(git_dir)
    if marker:
        return _skip(result, f"checkout is busy ({marker} exists)")

    rc, remotes, _ = _git(top, "remote", timeout=timeout)
    if rc != 0 or "origin" not in remotes.split():
        return _skip(result, "no origin remote")

    rc, _, err = _git(top, "fetch", "origin", "--quiet", timeout=timeout)
    if rc != 0:
        return _skip(result, f"fetch failed: {_first_line(err)}")

    default = ""
    rc, out, _ = _git(top, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", timeout=timeout)
    if rc == 0 and out.startswith("origin/"):
        default = out.split("/", 1)[1]
    else:
        for cand in ("main", "master"):
            if _git(top, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{cand}", timeout=timeout)[0] == 0:
                default = cand
                break
    if not default:
        return _skip(result, "no default branch on origin")

    rc, branch, _ = _git(top, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=timeout)
    if rc != 0 or not branch:
        return _skip(result, "detached HEAD")
    if branch != default:
        return _skip(result, f"on branch {branch}, not {default}")

    rc, old, _ = _git(top, "rev-parse", "--verify", "HEAD", timeout=timeout)
    rc2, new, _ = _git(top, "rev-parse", "--verify", f"refs/remotes/origin/{default}^{{commit}}", timeout=timeout)
    if rc != 0 or rc2 != 0 or not old or not new:
        return _skip(result, f"cannot read HEAD or origin/{default}")
    result.old, result.new = old, new

    # Marker check again, close to the write: a peer may have started an operation during the fetch.
    marker = _busy_marker(git_dir)
    if marker:
        return _skip(result, f"checkout is busy ({marker} exists)")

    rc, counts, _ = _git(top, "rev-list", "--left-right", "--count", f"{old}...{new}", timeout=timeout)
    try:
        ahead, behind = (int(x) for x in counts.split())
    except ValueError:
        return _skip(result, "cannot count commits against origin")
    if ahead:
        extra = f", {behind} behind" if behind else ""
        return _skip(result, f"{ahead} local commit(s) not on origin/{default}{extra}; left as they are")
    if not behind:
        result.status = "LEVEL"
        return result

    rc, diff, err = _git(top, "diff", "--name-only", "--no-renames", "-z", old, new, timeout=timeout, strip=False)
    if rc != 0:
        return _skip(result, f"cannot list the changed files: {_first_line(err)}")
    changed = [p for p in diff.split("\0") if p]
    rc, added_out, err = _git(top, "diff", "--name-only", "--no-renames", "--diff-filter=A", "-z", old, new,
                              timeout=timeout, strip=False)
    if rc != 0:
        return _skip(result, f"cannot list the added files: {_first_line(err)}")
    added = [p for p in added_out.split("\0") if p]

    dirty = _dirty_paths(top, timeout)
    if dirty is None:
        return _skip(result, "git status failed")
    dirty_norm = {_norm(p) for p in dirty}
    clash = sorted(p for p in changed if _norm(p) in dirty_norm)
    if clash:
        return _skip(result, f"uncommitted change in {', '.join(clash[:5])}, which the merge changes")
    on_disk = _blocked_by_disk(top, added)
    if on_disk:
        return _skip(result, f"{', '.join(on_disk[:5])}: a file on disk is in the way of what the merge adds")

    # DEPS goes on the result only with status OK: a SKIP (or a timeout caught in sync_repo) must never say that
    # dependency files changed in the checkout.
    deps = _deps(changed)
    if dry_run:
        result.status, result.deps = "OK", deps
        return result

    marker = _busy_marker(git_dir)
    if marker:
        return _skip(result, f"checkout is busy ({marker} exists)")
    merge_timeout = max(MERGE_TIMEOUT_S, timeout)
    try:
        rc, _, err = _git(top, "merge", "--ff-only", "--quiet", new, timeout=merge_timeout)
    except _GitTimeout:
        return _interrupted(result, top, git_dir, old, deps, timeout, f"after {merge_timeout:g} s")
    if rc != 0:
        return _skip(result, f"git refused the fast-forward: {_first_line(err)}")
    rc, now, _ = _git(top, "rev-parse", "--verify", "HEAD", timeout=timeout)
    if rc != 0 or now != new:
        return _skip(result, f"HEAD is {now[:8] or 'unknown'} after the merge, expected {new[:8]}")
    result.status, result.deps = "OK", deps
    return result


def _interrupted(result: Result, top: Path, git_dir: Path, old: str, deps: list[str], timeout: float,
                 when: str) -> Result:
    """The merge was killed. It may have moved HEAD and written part of the files, and may have left index.lock.
    Not a SKIP: something may have changed, and a person must look. DEPS only when HEAD moved."""
    try:
        rc, now, _ = _git(top, "rev-parse", "--verify", "HEAD", timeout=timeout)
    except _GitTimeout:
        rc, now = 1, ""
    lock = (git_dir / "index.lock").exists()
    moved = rc == 0 and bool(now) and now != old
    head = f"HEAD moved to {now[:8]}" if moved else ("HEAD did not move" if rc == 0 and now else "HEAD unknown")
    result.status = "INTERRUPTED"
    result.reason = (f"merge interrupted {when}; {head}; index.lock " + ("left behind" if lock else "not present")
                     + "; check the checkout with git status")
    if moved:
        result.new, result.deps = now, deps
    return result


def format_lines(result: Result) -> list[str]:
    if result.status == "OK":
        line = f"OK {result.repo}: {result.old[:8]}..{result.new[:8]}"
        if result.dry_run:
            line += " (dry run: not merged)"
        lines = [line]
    elif result.status == "LEVEL":
        lines = [f"LEVEL {result.repo}"]
    elif result.status == "INTERRUPTED":
        lines = [f"INTERRUPTED {result.repo}: {result.reason}"]
    else:
        lines = [f"SKIP {result.repo}: {result.reason}"]
    if result.deps and result.status in ("OK", "INTERRUPTED"):
        lines.append(f"DEPS {result.repo}: {', '.join(result.deps)} changed; sync the venv and restart its service")
    return lines


# -- the projects root -----------------------------------------------------------------------------------------------

def _looks_like_source(path: Path) -> bool:
    return (path / "claude-harness").is_dir() and (path / ".caddis" / "parking-lot").is_dir()


def _main_checkout(path: Path) -> Path:
    """The main checkout of a linked worktree (its `.git` file names `<main>/.git/worktrees/<name>`), else `path`."""
    git_file = path / ".git"
    if not git_file.is_file():
        return path
    try:
        text = git_file.read_text(encoding="utf-8").strip()
    except OSError:
        return path
    if not text.startswith("gitdir:"):
        return path
    gitdir = Path(text.split(":", 1)[1].strip())
    if not gitdir.is_absolute():
        gitdir = (path / gitdir).resolve()
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return path


def _source_checkout() -> Path | None:
    for parent in SCRIPT_PATH.parents:
        if _looks_like_source(parent):
            return _main_checkout(parent)
    try:
        from caddis_harness_path import resolve_harness_root
        found, _how = resolve_harness_root()
    except Exception:  # noqa: BLE001 - no source checkout is a usage error below, not a crash
        found = None
    return _main_checkout(found) if found else None


def resolve_root(flag: str | None) -> Path | None:
    """--root, else CADDIS_PROJECTS_ROOT, else the parent of the caddis source checkout. None when none is known."""
    if flag:
        return Path(flag).expanduser().resolve()
    env = (os.environ.get("CADDIS_PROJECTS_ROOT") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    src = _source_checkout()
    return src.parent.resolve() if src else None


def _repos_under(root: Path) -> list[Path]:
    out = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        try:
            if child.is_dir() and (child / ".git").exists():
                out.append(child)
        except OSError:
            continue
    return out


# -- Claude Code plugin update during sweep (plan setup-simplification Phase 2.4) ------------------------------------

def _claude_command() -> list[str] | None:
    if CLAUDE is not None:
        return list(CLAUDE) if CLAUDE else None
    raw = (os.environ.get("CLAUDE_CLI_COMMAND") or "").strip()
    if raw:
        if Path(raw).is_file():
            return [raw]
        parts = [p.strip('"') for p in shlex.split(raw, posix=os.name != "nt")]
        found = shutil.which(parts[0]) if parts else None
        return [found, *parts[1:]] if found else None
    found = shutil.which("claude")
    return [found] if found else None


def _wave_freeze_reason() -> str | None:
    """Return a reason string when a wave bot is busy or the wave check cannot run; None when safe."""
    try:  # lazy import: a missing or broken caddis_orca_setup.py must never stop the repo sweep
        import caddis_orca_setup  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 - fail closed for the plugin update only
        return f"wave check unavailable ({type(exc).__name__}); plugin not updated"
    try:  # fail closed: an Orca CLI or JSON error must not crash the sweep (review of 2.6)
        return caddis_orca_setup.wave_freeze_status(ORCA)
    except Exception as exc:  # noqa: BLE001
        return f"wave check failed ({type(exc).__name__}); plugin not updated"


def update_claude_plugin(
    dry_run: bool = False,
    timeout: float = DEFAULT_TIMEOUT_S,
    *,
    wave_freeze: str | None | object = _UNSET,
) -> PluginResult:
    """Refresh the `caddis` marketplace and update `caddis@caddis` unless a wave bot has a live item (Phase 0.4).

    Never raises: a skip or non-zero exit is logged and the next sweep retries.
    """
    result = PluginResult(dry_run=dry_run)
    try:
        cmd = _claude_command()
        if cmd is None:
            result.status, result.reason = "ABSENT", "claude CLI not found"
            return result
        freeze = _wave_freeze_reason() if wave_freeze is _UNSET else wave_freeze
        if freeze is not None:
            result.status, result.reason = "SKIP", str(freeze)
            return result
        if dry_run:
            result.status, result.reason = "OK", "dry run: not updated"
            return result
        steps = (
            (["plugin", "marketplace", "update", CLAUDE_MARKETPLACE], "claude plugin marketplace update caddis"),
            (["plugin", "update", CLAUDE_PLUGIN], "claude plugin update caddis@caddis"),
        )
        for args, label in steps:
            try:
                proc = run_bounded([*cmd, *args], timeout, label, capture=True)
            except BoundedTimeout:
                result.status, result.reason = "ERROR", f"{label} timed out after {timeout:g} s"
                return result
            if proc.returncode != 0:
                detail = _first_line((proc.stderr or "") + "\n" + (proc.stdout or ""))
                result.status, result.reason = "ERROR", f"{label} failed (exit {proc.returncode}): {detail}"
                return result
        result.status = "OK"
        return result
    except Exception as exc:  # noqa: BLE001 - fail open: a plugin error must not crash the sweep
        result.status, result.reason = "ERROR", f"internal error: {type(exc).__name__}: {exc}"
        return result


# -- Local Antigravity plugin refresh during sweep (plan setup-simplification Phase 2.6) -----------------------------

def _read_manifest_version(manifest: Path) -> str | None:
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    ver = data.get("version")
    if isinstance(ver, str) and ver.strip() and ver.strip().lower() != "unknown":
        return ver.strip()
    return None


def read_claude_plugin_version(home: Path | None = None) -> str | None:
    """Read the installed `caddis@caddis` version from `~/.claude/plugins/installed_plugins.json`."""
    try:
        reg = _home_dir(home) / ".claude" / "plugins" / "installed_plugins.json"
        data = json.loads(reg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    plugins = data.get("plugins", data)
    if not isinstance(plugins, dict):
        return None
    raw = plugins.get(CLAUDE_PLUGIN)
    entries = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    dict_entries = [e for e in entries if isinstance(e, dict)]
    ordered = [e for e in dict_entries if e.get("scope") == "user"] + [
        e for e in dict_entries if e.get("scope") != "user"
    ]
    for entry in ordered:
        ver = entry.get("version")
        if isinstance(ver, str) and ver.strip() and ver.strip().lower() != "unknown":
            return ver.strip()
        install_path = entry.get("installPath")
        if isinstance(install_path, str) and install_path.strip():
            from_manifest = _read_manifest_version(Path(install_path) / ".claude-plugin" / "plugin.json")
            if from_manifest:
                return from_manifest
    return None


def agy_bundle_dir(home: Path | None = None) -> Path:
    return (
        _home_dir(home)
        / ".claude"
        / "plugins"
        / "marketplaces"
        / CLAUDE_MARKETPLACE
        / "bundles"
        / AGY_BUNDLE_FOLDER
    )


def agy_plugin_dir(home: Path | None = None) -> Path:
    return _home_dir(home) / ".gemini" / "config" / "plugins" / AGY_PLUGIN_FOLDER


def agy_stage_dir(home: Path | None = None) -> Path:
    return _home_dir(home) / ".caddis" / "agy-staged" / AGY_PLUGIN_FOLDER


def _is_whole_agy_plugin(directory: Path, required: tuple[str, ...] = AGY_REQUIRED_FILES) -> bool:
    try:
        return directory.is_dir() and all((directory / name).is_file() for name in required)
    except OSError:
        return False


def read_agy_plugin_version(home: Path | None = None, required: tuple[str, ...] = AGY_REQUIRED_FILES) -> str | None:
    """Read the installed local agy plugin version when the plugin folder is whole, else None."""
    plugin_dir = agy_plugin_dir(home)
    if not _is_whole_agy_plugin(plugin_dir, required):
        return None
    return _read_manifest_version(plugin_dir / "plugin.json")


def _rename_dir(src: Path, dst: Path) -> None:
    os.rename(src, dst)


def _unlink_readonly(func, path, _exc_info) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_path_once(path: Path) -> None:
    if not os.path.lexists(path):
        return
    if os.path.islink(path):
        os.unlink(path)
    elif _is_junction(path):
        os.rmdir(path)
    elif path.is_dir():
        shutil.rmtree(path, onerror=_unlink_readonly)
    else:
        os.unlink(path)


def _remove_tree_robust(path: Path, retries: int = 5, delay_s: float = 0.05) -> None:
    """Port of `Remove-ItemRobust` from `sync.ps1`: retry transient Windows handle locks; never raise."""
    for attempt in range(1, retries + 1):
        try:
            _remove_path_once(path)
            return
        except OSError:
            if attempt == retries:
                return
            time.sleep(delay_s * attempt)


def _stamp_ms(stamp: str) -> float:
    try:
        n = float(stamp)
    except ValueError:
        return -1.0
    if not math.isfinite(n):
        return -1.0
    return (n - 621_355_968_000_000_000) / 10_000 if n > 1e15 else n


def _next_tagged_dir(stage_dir: Path, tag: str) -> Path:
    ms = int(time.time() * 1000)
    candidate = stage_dir.parent / f"{stage_dir.name}.{tag}-{ms}"
    while os.path.lexists(candidate):
        ms += 1
        candidate = stage_dir.parent / f"{stage_dir.name}.{tag}-{ms}"
    return candidate


def _list_old_agy_backups(stage_dir: Path) -> list[Path]:
    parent = stage_dir.parent
    if not parent.is_dir():
        return []
    prefix = f"{stage_dir.name}.old-"
    try:
        return sorted(
            (d for d in parent.iterdir() if d.is_dir() and d.name.startswith(prefix)),
            key=lambda d: _stamp_ms(d.name[len(prefix):]),
            reverse=True,
        )
    except OSError:
        return []


def restore_agy_interrupted_swap(
    plugin_dir: Path,
    stage_dir: Path,
    required: tuple[str, ...] = AGY_REQUIRED_FILES,
) -> str:
    """Mirrors `recoverInterruptedSwap` in `cli/src/agents/agy.ts`.

    When `plugin_dir` is whole, sweeps leftover `<stage>.old-*` copies and returns `""`.
    When `plugin_dir` is missing or incomplete, renames the newest whole `<stage>.old-*` back into place.
    Never raises.
    """
    olds = _list_old_agy_backups(stage_dir)
    if _is_whole_agy_plugin(plugin_dir, required):
        for old in olds:
            _remove_tree_robust(old)
        return ""
    source = next((d for d in olds if _is_whole_agy_plugin(d, required)), None)
    if source is None:
        return ""
    try:
        if os.path.lexists(plugin_dir):
            _rename_dir(plugin_dir, _next_tagged_dir(stage_dir, "broken"))
        plugin_dir.parent.mkdir(parents=True, exist_ok=True)
        _rename_dir(source, plugin_dir)
        return f"restored the previous plugin from {source}"
    except OSError as exc:
        return f"could not restore the previous plugin from {source} ({type(exc).__name__}: {exc}); it is kept there"


def stage_and_swap_agy_plugin(
    bundle_dir: Path,
    plugin_dir: Path,
    stage_dir: Path,
    required: tuple[str, ...] = AGY_REQUIRED_FILES,
    *,
    _recovered_note: str = "",
) -> AgySwapResult:
    """File-only stage-and-swap (mirrors `stageAndSwap` in `cli/src/agents/agy.ts`). Never runs a child CLI and never raises."""
    recovered = _recovered_note or restore_agy_interrupted_swap(plugin_dir, stage_dir, required)

    def _note(detail: str) -> str:
        return f"{recovered}; {detail}" if recovered else detail

    if not bundle_dir.is_dir():
        return AgySwapResult(swapped=False, reason="stage-failed", detail=_note(f"source bundle missing: {bundle_dir}"))

    try:
        _remove_path_once(stage_dir)
        stage_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bundle_dir, stage_dir)
    except OSError as exc:
        return AgySwapResult(
            swapped=False,
            reason="stage-failed",
            detail=_note(f"staging failed ({type(exc).__name__}: {exc})"),
        )

    missing = [name for name in required if not (stage_dir / name).is_file()]
    if missing:
        return AgySwapResult(
            swapped=False,
            reason="stage-rejected",
            kept=str(stage_dir),
            detail=_note(f"the staged copy lacks {', '.join(missing)}; the live plugin was not touched"),
        )

    if not os.path.lexists(plugin_dir):
        return AgySwapResult(
            swapped=False,
            reason="first-install",
            staged=str(stage_dir),
            detail=_note("first install: plugin folder is not registered yet"),
        )

    old = _next_tagged_dir(stage_dir, "old")
    try:
        _rename_dir(plugin_dir, old)
    except OSError as exc:
        return AgySwapResult(
            swapped=False,
            reason="in-use",
            staged=str(stage_dir),
            detail=_note(f"could not move the live plugin aside ({type(exc).__name__}: {exc}); a session may hold it"),
        )

    try:
        _rename_dir(stage_dir, plugin_dir)
    except OSError as exc:
        why = f"the swap failed ({type(exc).__name__}: {exc})"
        staged_now = str(stage_dir) if stage_dir.exists() else ""
        try:
            _rename_dir(old, plugin_dir)
            detail = f"{why}; the old plugin is back"
        except OSError as back_exc:
            detail = (
                f"{why}; putting the old plugin back FAILED "
                f"({type(back_exc).__name__}: {back_exc}), it is kept at {old}"
            )
        return AgySwapResult(swapped=False, reason="swap-failed", staged=staged_now, detail=_note(detail))

    if not _is_whole_agy_plugin(plugin_dir, required):
        why = "the swapped plugin failed verification"
        try:
            if os.path.lexists(plugin_dir):
                _rename_dir(plugin_dir, _next_tagged_dir(stage_dir, "broken"))
            _rename_dir(old, plugin_dir)
            detail = f"{why}; the old plugin is back"
        except OSError as back_exc:
            detail = (
                f"{why}; putting the old plugin back FAILED "
                f"({type(back_exc).__name__}: {back_exc}), it is kept at {old}"
            )
        return AgySwapResult(swapped=False, reason="swap-failed", detail=_note(detail))

    _remove_tree_robust(old)
    return AgySwapResult(swapped=True, reason="swapped", staged=str(plugin_dir), detail=_note("swapped in by rename"))


def update_agy_plugin(
    *,
    after_version: str | None | object = _UNSET,
    dry_run: bool = False,
    home: Path | None = None,
    wave_freeze: str | None | object = _UNSET,
) -> PluginResult:
    """Refresh `~/.gemini/config/plugins/caddis` from the marketplace bundle when agy's version differs from the Claude plugin's.

    Skips during a live wave and in `--dry-run`. File operations only; never raises.
    """
    result = PluginResult(plugin=AGY_PLUGIN, dry_run=dry_run)
    try:
        plugin_dir = agy_plugin_dir(home)
        stage_dir = agy_stage_dir(home)
        if not os.path.lexists(plugin_dir) and not _list_old_agy_backups(stage_dir):
            result.status, result.reason = "ABSENT", "agy plugin not installed"
            return result
        freeze = _wave_freeze_reason() if wave_freeze is _UNSET else wave_freeze
        if freeze is not None:
            result.status, result.reason = "SKIP", str(freeze)
            return result
        if dry_run:
            result.status, result.reason = "OK", "dry run: not updated"
            return result

        recovered = restore_agy_interrupted_swap(plugin_dir, stage_dir)
        if recovered.startswith("could not restore"):
            result.status, result.reason = "ERROR", recovered
            return result
        if not os.path.lexists(plugin_dir):
            result.status, result.reason = "ABSENT", "agy plugin not installed"
            return result

        resolved_after = read_claude_plugin_version(home) if after_version is _UNSET else after_version
        agy_ver = read_agy_plugin_version(home)
        if resolved_after is None:
            if recovered:
                result.status, result.reason = "OK", recovered
            else:
                result.status, result.reason = "SKIP", "claude caddis@caddis version unknown"
            return result

        if agy_ver == resolved_after:
            if recovered:
                result.status, result.reason = "OK", recovered
            else:
                result.status, result.reason = "SKIP", f"already at {resolved_after}"
            return result

        # Never swap in a bundle that is not at the target version: a mismatch would swap on every sweep.
        # A bundle folder whose plugin.json has no readable version fails closed for the same reason.
        # (A missing bundle folder falls through: the swap reports "source bundle missing".)
        bundle_dir = agy_bundle_dir(home)
        if bundle_dir.is_dir():
            bundle_ver = _read_manifest_version(bundle_dir / "plugin.json")
            if bundle_ver is None:
                result.status = "SKIP"
                result.reason = f"bundle has no readable version in plugin.json, expected {resolved_after}; agy plugin not touched"
                return result
            if bundle_ver != resolved_after:
                result.status = "SKIP"
                result.reason = f"bundle at {bundle_ver}, expected {resolved_after}; agy plugin not touched"
                return result

        swap = stage_and_swap_agy_plugin(
            agy_bundle_dir(home),
            plugin_dir,
            stage_dir,
            _recovered_note=recovered,
        )
        if swap.swapped:
            new_ver = read_agy_plugin_version(home) or str(resolved_after)
            ver_note = f"{agy_ver or 'none'} -> {new_ver}"
            result.status = "OK"
            result.reason = f"{recovered}; {ver_note}" if recovered else ver_note
        elif swap.reason in ("in-use", "first-install"):
            result.status = "SKIP"
            result.reason = f"{swap.detail} (staged at {swap.staged})" if swap.staged else swap.detail
        else:
            result.status = "ERROR"
            result.reason = swap.detail
        return result
    except Exception as exc:  # noqa: BLE001 - fail open: a plugin error must not crash the sweep
        result.status, result.reason = "ERROR", f"internal error: {type(exc).__name__}: {exc}"
        return result


def format_plugin_line(plugin: PluginResult, *, include_absent: bool = False) -> str | None:
    if plugin.status == "ABSENT":
        return f"PLUGIN SKIP {plugin.plugin}: {plugin.reason}" if include_absent else None
    if plugin.status == "OK":
        if plugin.dry_run:
            return f"PLUGIN OK {plugin.plugin} (dry run: not updated)"
        return f"PLUGIN OK {plugin.plugin}: {plugin.reason}" if plugin.reason else f"PLUGIN OK {plugin.plugin}"
    if plugin.status == "SKIP":
        return f"PLUGIN SKIP {plugin.plugin}: {plugin.reason}"
    return f"PLUGIN ERROR {plugin.plugin}: {plugin.reason}"


# -- log append and 7-day retention (Phase 3) ------------------------------------------------------------------------

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _home_dir(home: Path | None = None) -> Path:
    if home is not None:
        return Path(home)
    env = (os.environ.get("CADDIS_HOME") or "").strip()
    return Path(env) if env else Path.home()


def default_log_path(home: Path | None = None) -> Path:
    """Default sweep log path: `~/.caddis/logs/local-sync.log` (honours `CADDIS_HOME`)."""
    return _home_dir(home) / ".caddis" / "logs" / "local-sync.log"


def default_launcher_path(home: Path | None = None) -> Path:
    """Stable caddis script launcher path: `~/.caddis/bin/caddis_run.py`."""
    return _home_dir(home) / ".caddis" / "bin" / "caddis_run.py"


def prune_log_lines(text: str, keep_days: int = DEFAULT_LOG_KEEP_DAYS, now: datetime | None = None) -> str:
    """Drop timestamped sweep blocks older than `keep_days` from `text`; keep blocks at or after the cutoff."""
    cutoff = (now or _utc_now()) - timedelta(days=keep_days)
    kept: list[str] = []
    keep_current = True
    for line in text.splitlines(keepends=True):
        m = _LOG_HEADER_RE.match(line)
        if m:
            try:
                ts = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                keep_current = ts >= cutoff
            except ValueError:
                keep_current = True
        if keep_current:
            kept.append(line)
    return "".join(kept)


def format_sweep_log_block(
    root: Path,
    results: list[Result],
    now: datetime | None = None,
    plugin: PluginResult | None = None,
    agy_plugin: PluginResult | None = None,
) -> str:
    """One timestamped sweep block for `~/.caddis/logs/local-sync.log`."""
    ts = (now or _utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")
    counts = {k: sum(1 for r in results if r.status == k) for k in ("OK", "LEVEL", "SKIP", "INTERRUPTED")}
    lines = [
        f"[{ts}] sweep root={root} ({len(results)} repos: {counts['OK']} OK, {counts['LEVEL']} LEVEL, "
        f"{counts['SKIP']} SKIP, {counts['INTERRUPTED']} INTERRUPTED)"
    ]
    for r in results:
        lines.extend(format_lines(r))
    for p in (plugin, agy_plugin):
        if p is not None:
            pline = format_plugin_line(p, include_absent=True)
            if pline:
                lines.append(pline)
    return "\n".join(lines) + "\n"


def append_sweep_log(
    log_path: Path,
    root: Path,
    results: list[Result],
    keep_days: int = DEFAULT_LOG_KEEP_DAYS,
    now: datetime | None = None,
    plugin: PluginResult | None = None,
    agy_plugin: PluginResult | None = None,
) -> bool:
    """Prune entries older than `keep_days` and append this sweep's output. Fail open: returns False on OSError."""
    ts_now = now or _utc_now()
    block = format_sweep_log_block(root, results, now=ts_now, plugin=plugin, agy_plugin=agy_plugin)
    try:
        if log_path.is_dir():
            return False
        log_path.parent.mkdir(parents=True, exist_ok=True)
        existing = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        pruned = prune_log_lines(existing, keep_days=keep_days, now=ts_now)
        if pruned and not pruned.endswith("\n"):
            pruned += "\n"
        payload = (pruned + block).encode("utf-8")
        fd, tmp = tempfile.mkstemp(dir=log_path.parent, prefix=".local-sync-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, log_path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(block)
        return True
    except OSError:
        return False


# -- Windows scheduled task installer (Phase 3) ----------------------------------------------------------------------

class _UnsupportedPlatformError(OSError):
    pass


@dataclass(frozen=True)
class TaskSpec:
    name: str
    execute: str
    arguments: str
    interval_minutes: int
    hidden: bool
    log_file: str
    keep_days: int
    description: str


@dataclass(frozen=True)
class TaskInstallResult:
    status: str  # INSTALLED | UPDATED | UNCHANGED | WOULD_INSTALL | WOULD_UPDATE
    spec: TaskSpec
    reason: str = ""


def resolve_no_window_python(python_exe: Path | str | None = None) -> Path:
    """Prefer `pythonw.exe` next to `python.exe` so Task Scheduler never flashes a console window."""
    exe = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    pyw = exe.with_name("pythonw.exe")
    return pyw if pyw.is_file() else exe


def build_task_spec(
    *,
    home: Path | None = None,
    root: Path | str | None = None,
    log_file: Path | str | None = None,
    keep_days: int = DEFAULT_LOG_KEEP_DAYS,
    interval_minutes: int = TASK_INTERVAL_MIN,
    task_name: str = TASK_NAME,
    python_exe: Path | str | None = None,
) -> TaskSpec:
    """Pure task definition for the periodic local-checkout-sync Windows scheduled task."""
    if not TASK_NAME_RE.fullmatch(task_name):
        raise ValueError(f"bad task name: {task_name!r}")
    if interval_minutes < 1:
        raise ValueError("--interval-min must be at least 1")
    if keep_days < 1:
        raise ValueError("--keep-days must be at least 1")

    exe = resolve_no_window_python(python_exe)
    launcher = default_launcher_path(home).as_posix()
    log_p = (Path(log_file).expanduser().resolve() if log_file else default_log_path(home)).as_posix()
    arg_parts = [
        f'"{launcher}"',
        "caddis_local_sync.py",
        "sweep",
        "--no-window",
        "--log-file",
        f'"{log_p}"',
        "--keep-days",
        str(keep_days),
    ]
    if root:
        root_s = Path(root).expanduser().resolve().as_posix()
        arg_parts.extend(["--root", f'"{root_s}"'])

    return TaskSpec(
        name=task_name,
        execute=str(exe),
        arguments=" ".join(arg_parts),
        interval_minutes=interval_minutes,
        hidden=True,
        log_file=log_p,
        keep_days=keep_days,
        description=f"caddis local checkout sync sweep, every {interval_minutes} minutes",
    )


def _ps_quote(text: str) -> str:
    # PowerShell treats ASCII ' and curly quotes U+2018..U+201B as single-quote delimiters.
    for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        text = text.replace(ch, ch + ch)
    return "'" + text + "'"


def render_query_ps(task_name: str) -> str:
    return (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        f"$t = Get-ScheduledTask -TaskName {_ps_quote(task_name)} -ErrorAction SilentlyContinue; "
        "if ($null -eq $t) { exit 0 }; "
        "$a = @($t.Actions)[0]; "
        "$tr = @($t.Triggers)[0]; "
        "[pscustomobject]@{"
        "Name = [string]$t.TaskName; "
        "Execute = if ($a) { [string]$a.Execute } else { '' }; "
        "Arguments = if ($a) { [string]$a.Arguments } else { '' }; "
        "Interval = if ($tr -and $tr.Repetition) { [string]$tr.Repetition.Interval } else { '' }; "
        "Duration = if ($tr -and $tr.Repetition) { [string]$tr.Repetition.Duration } else { '' }; "
        "Hidden = [bool]$t.Settings.Hidden; "
        "MultipleInstances = [string]$t.Settings.MultipleInstances; "
        "Description = [string]$t.Description"
        "} | ConvertTo-Json -Compress"
    )


def render_register_ps(spec: TaskSpec) -> str:
    hidden_flag = " -Hidden" if spec.hidden else ""
    return (
        f"$action = New-ScheduledTaskAction -Execute {_ps_quote(spec.execute)} -Argument {_ps_quote(spec.arguments)}; "
        f"$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date "
        f"-RepetitionInterval (New-TimeSpan -Minutes {spec.interval_minutes}); "
        f"$settings = New-ScheduledTaskSettingsSet{hidden_flag} -MultipleInstances IgnoreNew "
        f"-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; "
        f"Register-ScheduledTask -TaskName {_ps_quote(spec.name)} -Action $action -Trigger $trigger "
        f"-Settings $settings -Description {_ps_quote(spec.description)} -Force | Out-Null"
    )


def _is_windows() -> bool:
    return os.name == "nt"


def _run_powershell(script: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    if not _is_windows():
        raise _UnsupportedPlatformError("scheduled task install is supported on Windows only")
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "creationflags": _CREATE_NO_WINDOW,
    }
    try:
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"powershell scheduled-task command timed out after {timeout:g} s") from exc


def _query_windows_task(task_name: str) -> dict | None:
    proc = _run_powershell(render_query_ps(task_name))
    if proc.returncode != 0:
        raise OSError(f"Get-ScheduledTask failed: {_first_line(proc.stderr or proc.stdout)}")
    raw = (proc.stdout or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise OSError(f"Get-ScheduledTask returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise OSError("Get-ScheduledTask returned non-object JSON")
    return data


def _register_windows_task(spec: TaskSpec) -> None:
    proc = _run_powershell(render_register_ps(spec))
    if proc.returncode != 0:
        raise OSError(f"Register-ScheduledTask failed: {_first_line(proc.stderr or proc.stdout)}")


def _iso_interval_minutes(iso: str | None) -> int | None:
    if not iso:
        return None
    m = _ISO_DURATION_RE.fullmatch(str(iso).strip().upper())
    if not m or not any(m.group(k) for k in ("days", "hours", "minutes", "seconds")):
        return None
    if int(m.group("seconds") or 0) != 0:
        return None
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    total = days * 1440 + hours * 60 + minutes
    return total if total > 0 else None


def _norm_exe(path: str) -> str:
    return os.path.normcase(os.path.normpath(path.strip()))


def task_matches(existing: dict | None, spec: TaskSpec) -> bool:
    """True when the existing Windows scheduled task already matches `spec` (re-run changes nothing)."""
    if not isinstance(existing, dict):
        return False
    exe_ok = _norm_exe(str(existing.get("Execute") or "")) == _norm_exe(spec.execute)
    args_ok = str(existing.get("Arguments") or "").strip() == spec.arguments.strip()
    interval_ok = _iso_interval_minutes(existing.get("Interval")) == spec.interval_minutes
    duration_ok = not str(existing.get("Duration") or "").strip()
    hidden_ok = bool(existing.get("Hidden")) is spec.hidden
    multi_ok = str(existing.get("MultipleInstances") or "") == "IgnoreNew"
    return exe_ok and args_ok and interval_ok and duration_ok and hidden_ok and multi_ok


def install_task(
    spec: TaskSpec,
    *,
    dry_run: bool = False,
    query_fn: Callable[[str], dict | None] | None = None,
    register_fn: Callable[[TaskSpec], None] | None = None,
) -> TaskInstallResult:
    """Idempotently install or update the Windows scheduled task; changes nothing when already matching."""
    qfn = _query_windows_task if query_fn is None else query_fn
    rfn = _register_windows_task if register_fn is None else register_fn
    existing = qfn(spec.name)
    if task_matches(existing, spec):
        return TaskInstallResult(status="UNCHANGED", spec=spec, reason="already matches desired schedule and command")
    if dry_run:
        status = "WOULD_INSTALL" if existing is None else "WOULD_UPDATE"
        return TaskInstallResult(status=status, spec=spec, reason="dry run: task not modified")
    rfn(spec)
    status = "INSTALLED" if existing is None else "UPDATED"
    return TaskInstallResult(status=status, spec=spec, reason="scheduled task registered")


# -- CLI -------------------------------------------------------------------------------------------------------------

def _safe_print(text: str) -> None:
    if sys.stdout is None:
        return
    try:
        print(text, flush=True)
    except OSError:
        pass


def _safe_err(text: str) -> None:
    if sys.stderr is None:
        return
    try:
        print(text, file=sys.stderr, flush=True)
    except OSError:
        pass


def _append_error_log(log_file: str | None, message: str, keep_days: int = DEFAULT_LOG_KEEP_DAYS) -> None:
    if not log_file:
        return
    try:
        path = Path(log_file).expanduser()
        if path.is_dir():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        ts = _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] ERROR {message}\n")
    except OSError:
        pass


def _emit(
    results: list[Result],
    as_json: bool,
    quiet: bool = False,
    plugin: PluginResult | None = None,
    agy_plugin: PluginResult | None = None,
) -> None:
    if quiet:
        return
    if as_json:
        counts = {k: sum(1 for r in results if r.status == k) for k in ("OK", "LEVEL", "SKIP", "INTERRUPTED")}
        payload: dict = {"results": [asdict(r) for r in results], "counts": counts}
        if plugin is not None:
            payload["plugin"] = asdict(plugin)
        if agy_plugin is not None:
            payload["agy_plugin"] = asdict(agy_plugin)
        _safe_print(json.dumps(payload, indent=2))
        return
    for r in results:
        for line in format_lines(r):
            _safe_print(line)
    for p in (plugin, agy_plugin):
        if p is not None:
            pline = format_plugin_line(p, include_absent=False)
            if pline:
                _safe_print(pline)


def _normalize_argv(argv: list[str] | None) -> list[str]:
    raw = list(sys.argv[1:] if argv is None else argv)
    # Support both `--install-task` (plan wording) and `install-task` (subcommand style).
    if "--install-task" in raw and (not raw or raw[0] not in ("sync", "sweep", "install-task")):
        idx = raw.index("--install-task")
        raw = ["install-task", *raw[:idx], *raw[idx + 1:]]
    return raw


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dry-run", action="store_true", help="fetch and report; change no branch or file")
    common.add_argument("--json", action="store_true", help="one JSON document instead of lines")
    common.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="seconds per git call")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_sync = sub.add_parser("sync", parents=[common], help="sync one checkout")
    p_sync.add_argument("--repo-path", required=True)
    p_sweep = sub.add_parser("sweep", parents=[common], help="sync each git repo one level under the root")
    p_sweep.add_argument("--root", default=None)
    p_sweep.add_argument("--no-window", action="store_true", help="headless/scheduled-task mode: suppress stdout")
    p_sweep.add_argument("--log-file", default=None, help="append timestamped sweep output to this log file")
    p_sweep.add_argument("--keep-days", type=int, default=DEFAULT_LOG_KEEP_DAYS,
                         help=f"days of log history to keep (default {DEFAULT_LOG_KEEP_DAYS})")
    p_install = sub.add_parser("install-task", help="idempotently install the 15-min Windows scheduled task")
    p_install.add_argument("--root", default=None, help="explicit projects root to pass to sweep")
    p_install.add_argument("--log-file", default=None, help="override log path (default ~/.caddis/logs/local-sync.log)")
    p_install.add_argument("--keep-days", type=int, default=DEFAULT_LOG_KEEP_DAYS,
                           help=f"days of log history to keep (default {DEFAULT_LOG_KEEP_DAYS})")
    p_install.add_argument("--interval-min", type=int, default=TASK_INTERVAL_MIN,
                           help=f"schedule interval in minutes (default {TASK_INTERVAL_MIN})")
    p_install.add_argument("--task-name", default=TASK_NAME, help=f"scheduled task name (default {TASK_NAME})")
    p_install.add_argument("--dry-run", action="store_true", help="check and report without modifying Task Scheduler")
    p_install.add_argument("--json", action="store_true", help="one JSON document instead of lines")
    a = ap.parse_args(_normalize_argv(argv))

    if a.cmd == "install-task":
        try:
            spec = build_task_spec(
                root=a.root,
                log_file=a.log_file,
                keep_days=a.keep_days,
                interval_minutes=a.interval_min,
                task_name=a.task_name,
            )
        except ValueError as exc:
            print(f"caddis_local_sync: {exc}", file=sys.stderr)
            return EXIT_USAGE
        try:
            res = install_task(spec, dry_run=a.dry_run)
        except _UnsupportedPlatformError as exc:
            print(f"caddis_local_sync: {exc}", file=sys.stderr)
            return EXIT_USAGE
        except OSError as exc:
            print(f"caddis_local_sync: {exc}", file=sys.stderr)
            return 1
        if a.json:
            _safe_print(json.dumps({"status": res.status, "reason": res.reason, "spec": asdict(res.spec)}, indent=2))
        else:
            _safe_print(f"{res.status} {res.spec.name}: every {res.spec.interval_minutes} min -> {res.spec.log_file}")
        return EXIT_OK

    if a.timeout <= 0:
        print("caddis_local_sync: --timeout must be above 0", file=sys.stderr)
        return EXIT_USAGE
    if a.cmd == "sync":
        repo = Path(a.repo_path).expanduser()
        if not repo.is_dir():
            print(f"caddis_local_sync: --repo-path {a.repo_path} is not a folder", file=sys.stderr)
            return EXIT_USAGE
        _emit([sync_repo(repo.resolve(), dry_run=a.dry_run, timeout=a.timeout)], a.json)
        return EXIT_OK

    if a.keep_days < 1:
        msg = "caddis_local_sync: --keep-days must be at least 1"
        _safe_err(msg)
        _append_error_log(a.log_file, msg)
        return EXIT_USAGE
    root = resolve_root(a.root)
    if root is None:
        msg = "caddis_local_sync: no projects root. Pass --root or set CADDIS_PROJECTS_ROOT."
        _safe_err(msg)
        _append_error_log(a.log_file, msg, keep_days=a.keep_days)
        return EXIT_USAGE
    if not root.is_dir():
        msg = f"caddis_local_sync: projects root {root} is not a folder"
        _safe_err(msg)
        _append_error_log(a.log_file, msg, keep_days=a.keep_days)
        return EXIT_USAGE
    results = []
    for repo in _repos_under(root):
        r = sync_repo(repo, dry_run=a.dry_run, timeout=a.timeout)
        results.append(r)
        if not a.json:
            _emit([r], False, quiet=a.no_window)
    wave_freeze = _wave_freeze_reason() if _claude_command() is not None else _UNSET
    plugin = update_claude_plugin(dry_run=a.dry_run, timeout=a.timeout, wave_freeze=wave_freeze)
    after_version = read_claude_plugin_version()
    agy_plugin = update_agy_plugin(
        after_version=after_version,
        dry_run=a.dry_run,
        wave_freeze=wave_freeze,
    )
    if a.json:
        _emit(results, True, quiet=a.no_window, plugin=plugin, agy_plugin=agy_plugin)
    elif not a.no_window:
        for p in (plugin, agy_plugin):
            pline = format_plugin_line(p, include_absent=False)
            if pline:
                _safe_print(pline)
    if a.log_file:
        append_sweep_log(
            Path(a.log_file).expanduser(),
            root,
            results,
            keep_days=a.keep_days,
            plugin=plugin,
            agy_plugin=agy_plugin,
        )
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
