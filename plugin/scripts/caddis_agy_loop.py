#!/usr/bin/env python3
"""caddis_agy_loop.py: an edit-only outer loop for agy (Antigravity), for workspaces under strict Gemini Enterprise
policies (`Terminal auto-execution mode: Require review`, `Outside workspace file access: Always ask`).

Usage:
    python "<home>/.caddis/bin/caddis_run.py" caddis_agy_loop.py --prompt "<task>" --check "python -m pytest -q"
    agy-loop --prompt-file task.md --check "npm test" --model gemini-4-carbon-high      (the installed launcher)

The split: THIS harness runs every shell command (the `--check` commands and git). agy only reads and edits files
inside the workspace, in `agy --mode accept-edits -p`. Under those policies agy then needs no approval: a
`run_command` or a read outside the workspace is what asks.

One round: write `.agy-loop/git-state.txt` (git status + diff stat) and `.agy-loop/last-check.txt` (each check's
exit code, stdout and stderr, cut to a fixed size), run agy with a one-line envelope that sends it to those files,
to `.agy-loop/task.md` (the prompt) and `.agy-loop/context/` (the `--context-file` copies), then run the checks.
All pass: exit 0. Some fail: the next round, up to `--max-rounds`. Without `--check`, one round is the whole run.

Measured on agy 1.5.21 (1 Dec 2026), headless `-p`, so read before you change the guard:
  - A `run_command` call that policy would ask about is auto-denied, and agy ENDS ITS TURN with an empty response
    (exit 0, `"denied_actions": [{"action": "command"}]` in the JSON). The same holds for `read_file` outside the
    workspace. No hang, but the round is lost.
  - `--settings '{"permissions":{"deny":["command(*)"]}}'` turns the denial into a tool error that agy sees and works
    past (it went on and wrote its files). This runner always passes it: it only removes a permission, and it is
    per-session (agy never saves it), so no settings file is written or restored.
  - A workspace `.gemini/settings.json` with the same deny rule had NO effect, so this runner does not write one.
  - `allowNonWorkspaceAccess: false` in `--settings` did not change the outside-read case, so outside reads are
    prevented by the envelope and `--context-file`, and reported from `denied_actions` when they still happen.

Stall guard: a digest of the working tree (git diff, the index diff and every untracked file's content in a git
repo; path, size and mtime of every file otherwise; `.agy-loop/` and tool caches left out) is taken before round 1
and after each round. Two rounds in a row with no change while a check still fails: stop with exit 1.

Exit codes (the shared caddis scale, claude-harness/scripts/caddis_exit.py):
    0  every check passed (or agy finished, with no checks)
    1  stalled: two rounds in a row changed nothing while a check failed
    3  agy could not run, failed or timed out (`caddis_spend.py run` refusals included), or its turn ended on a
       denied permission with no response and no change while nothing else showed a failure (no checks, or
       checks that already pass)
    4  bad usage
    5  --max-rounds reached and a check still fails
`.agy-loop/` is removed after a pass (keep it with `--keep-logs`) and kept after every failure, for a look.

Standard library only. It needs no caddis repo: it works in any folder, in a git repo or not.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

EXIT_OK, EXIT_STALLED, EXIT_AGY_FAILED, EXIT_USAGE, EXIT_MAX_ROUNDS = 0, 1, 3, 4, 5

WORK_DIR = ".agy-loop"
EXCLUDE_LINE = ".agy-loop/"
CALLER = "agy-loop"
SPEND_SCRIPT = Path(__file__).resolve().with_name("caddis_spend.py")
# A per-session deny rule (measured above): a stray run_command fails as a tool error and agy keeps working.
GUARD_SETTINGS = json.dumps({"permissions": {"deny": ["command(*)"]}}, separators=(",", ":"))
STREAM_LIMIT = 12_000      # characters kept from each check's stdout and from its stderr
STATE_LIMIT = 20_000       # characters kept from git-state.txt
SUMMARY_LIMIT = 4_000      # characters of agy's summary printed per round
STALL_ROUNDS = 2
# Not hashed by the stall guard: our own folder, VCS data and caches a check run rewrites every time.
SKIP_DIRS = {WORK_DIR, ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
             "node_modules", ".venv", "venv", ".gradle", ".next", ".turbo"}
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")
_NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


@dataclass
class AgyResult:
    code: int
    stdout: str
    stderr: str


@dataclass
class CheckResult:
    command: str
    code: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _say(msg: str) -> None:
    print(f"agy-loop: {msg}", flush=True)


def _warn(msg: str) -> None:
    print(f"agy-loop: {msg}", file=sys.stderr, flush=True)


# -- arguments ----------------------------------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # the shared scale: bad usage is 4, not argparse's 2
        self.print_usage(sys.stderr)
        _warn(f"error: {message}")
        raise SystemExit(EXIT_USAGE)


def _parser() -> argparse.ArgumentParser:
    p = _Parser(prog="agy-loop", description="Edit-only agy loop: agy edits files, this harness runs the checks.")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt", help="the task for agy")
    src.add_argument("--prompt-file", type=Path, help="a file that holds the task for agy")
    p.add_argument("--check", action="append", default=[], metavar="CMD",
                   help="a shell command the harness runs in --cwd after each agy round; repeatable; all must exit 0")
    p.add_argument("--model", help="an agy model id (see `agy models`); default: agy's own default")
    p.add_argument("--cwd", type=Path, default=Path("."), help="the workspace (default: the current folder)")
    p.add_argument("--context-file", action="append", default=[], type=Path, metavar="PATH",
                   help="a file outside the workspace that agy needs; copied into .agy-loop/context/; repeatable")
    p.add_argument("--max-rounds", type=int, default=5, help="most agy rounds (default 5)")
    p.add_argument("--timeout-mins", type=int, default=30, help="time limit of one agy call (default 30)")
    p.add_argument("--check-timeout-mins", type=int, default=30, help="time limit of one check command (default 30)")
    p.add_argument("--initial-check", action=argparse.BooleanOptionalAction, default=True,
                   help="run the checks once before round 1, so agy sees the failures at once (default: on; "
                        "a pass here still runs round 1)")
    p.add_argument("--keep-logs", action="store_true", help="keep .agy-loop/ after a pass")
    p.add_argument("--no-spend-wrapper", action="store_true",
                   help="call agy directly, not through caddis_spend.py run (no spend log, no nesting guard)")
    p.add_argument("--dry-run", action="store_true", help="print what would run, change nothing, exit 0")
    return p


def _validate(p: argparse.ArgumentParser, a: argparse.Namespace) -> str:
    """The prompt text; every other bad value ends in p.error (exit 4)."""
    if a.prompt_file is not None:
        try:
            prompt = a.prompt_file.read_text(encoding="utf-8")
        except OSError as exc:
            p.error(f"cannot read --prompt-file {a.prompt_file}: {exc.strerror or exc}")
    else:
        prompt = a.prompt
    if not prompt.strip():
        p.error("the prompt is empty")
    if not a.cwd.is_dir():
        p.error(f"--cwd is not a folder: {a.cwd}")
    for name in ("max_rounds", "timeout_mins", "check_timeout_mins"):
        if getattr(a, name) < 1:
            p.error(f"--{name.replace('_', '-')} must be 1 or more")
    if any(not c.strip() for c in a.check):
        p.error("a --check command is empty")
    if a.model is not None and not _MODEL.fullmatch(a.model):
        p.error(f"--model is not a model id: {a.model!r}")
    for f in a.context_file:
        if not f.is_file():
            p.error(f"--context-file is not a file: {f}")
    return prompt


# -- the agy call -------------------------------------------------------------------------------------------------------


def envelope(round_no: int, max_rounds: int) -> str:
    """The one-line prompt agy gets. One line: an npm `.cmd` shim of agy would cut a multi-line argument."""
    return (
        f"You are in an automated edit-only loop, round {round_no} of {max_rounds}. "
        f"First read {WORK_DIR}/task.md: it is your task. Then read {WORK_DIR}/last-check.txt (the results of the "
        f"check commands that the harness runs for you), {WORK_DIR}/git-state.txt (git status and diff stat) and "
        f"every file under {WORK_DIR}/context/ if that folder exists. "
        "Rules: make every change inside this workspace with the file tools only (read, list, search, edit, write). "
        "Never call run_command or any shell or terminal tool, and never start a background task: the harness runs "
        "the checks after you stop. Never read or write a file outside this workspace. "
        f"Do not change files under {WORK_DIR}/ except {WORK_DIR}/last-summary.md. "
        f"When you are done, write a short summary of what you changed and why to {WORK_DIR}/last-summary.md, "
        "then stop."
    )


def agy_argv(agy: str, model: str | None, timeout_mins: int, envelope: str) -> list[str]:
    """`agy [--model M] --mode accept-edits --settings <deny command(*)> ... -p <envelope>`. `--model` before
    `-p` (headless-runner-probes.md). JSON output: the spend wrapper counts tokens from it, and it names denials."""
    return [agy, *(["--model", model] if model else []), "--mode", "accept-edits", "--settings", GUARD_SETTINGS,
            "--print-timeout", f"{timeout_mins}m", "--output-format", "json", "-p", envelope]


def spend_argv(agy: list[str], timeout_s: float) -> list[str]:
    """`agy` wrapped in `caddis_spend.py run`: the spend log, the headless nesting guard, the hidden desktop."""
    return [sys.executable, str(SPEND_SCRIPT), "run", "--caller", CALLER, "--timeout-s", f"{timeout_s:g}", "--", *agy]


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15,
                           **_NO_WINDOW)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _run_proc(argv: list[str] | str, cwd: Path, timeout_s: float, shell: bool = False) -> tuple[int | None, str, str]:
    """(returncode, stdout, stderr); returncode None after a timeout, once the whole process tree is killed."""
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    proc = subprocess.Popen(argv, cwd=cwd, shell=shell, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **group)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=10)
        except Exception:
            out, err = "", ""
        return None, out or "", err or ""
    except BaseException:
        _kill_tree(proc)  # Ctrl+C: agy must not outlive the loop
        raise


def run_agy(argv: list[str], cwd: Path, timeout_s: float) -> AgyResult:
    try:
        code, out, err = _run_proc(argv, cwd, timeout_s)
    except FileNotFoundError:
        return AgyResult(127, "", f"command not found: {argv[0]}\n")
    if code is None:
        return AgyResult(124, out, err + f"\nagy-loop: killed after {timeout_s:g} s\n")
    return AgyResult(code, out, err)


def _agy_document(stdout: str) -> dict | None:
    """The last JSON object agy printed (a `jetski:` note can come first), or None."""
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                doc = json.loads(line)
            except ValueError:
                continue
            if isinstance(doc, dict):
                return doc
    try:
        doc = json.loads(stdout)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def _turn_aborted(doc: dict | None) -> bool:
    """agy listed a denied action and gave no response: its turn ended on the denial (headless `-p`)."""
    doc = doc or {}
    response = doc.get("response")
    return bool(doc.get("denied_actions")) and not (response if isinstance(response, str) else "").strip()


def _report_denials(doc: dict | None) -> None:
    denied = (doc or {}).get("denied_actions") or []
    actions = sorted({str(d.get("action")) for d in denied if isinstance(d, dict)})
    if not actions:
        return
    _warn(f"agy asked for a permission that headless mode cannot give, so it was denied and agy's turn ended: "
          f"{', '.join(actions)}. If agy needs a file outside the workspace, pass it with --context-file.")


# -- the checks ---------------------------------------------------------------------------------------------------------


def run_checks(commands: list[str], cwd: Path, timeout_s: float) -> list[CheckResult]:
    results = []
    for cmd in commands:
        code, out, err = _run_proc(cmd, cwd, timeout_s, shell=True)
        if code is None:
            results.append(CheckResult(cmd, 124, out, err, timed_out=True))
        else:
            results.append(CheckResult(cmd, code, out, err))
    return results


def bound(text: str, limit: int) -> str:
    """`text` cut to about `limit` characters: the first quarter and the last three quarters stay (a test runner
    prints its summary at the end), with a note in the gap."""
    if len(text) <= limit:
        return text
    head, tail = limit // 4, limit - limit // 4
    return f"{text[:head]}\n[... {len(text) - head - tail} characters cut ...]\n{text[-tail:]}"


def format_checks(results: list[CheckResult], label: str) -> str:
    passed = sum(1 for r in results if r.code == 0)
    parts = [f"# Check results after {label}: {passed} of {len(results)} passed\n"]
    for i, r in enumerate(results, 1):
        state = "PASS" if r.code == 0 else "FAIL"
        parts.append(f"\n## Check {i} {state}: {r.command}\n")
        parts.append(f"exit code: {r.code}" + (" (timed out; process tree killed)" if r.timed_out else "") + "\n")
        for name, stream in (("stdout", r.stdout), ("stderr", r.stderr)):
            if stream.strip():
                parts.append(f"\n### {name}\n```\n{bound(stream.rstrip(), STREAM_LIMIT)}\n```\n")
    return "".join(parts)


# -- git and the workspace ------------------------------------------------------------------------------------------------


def _git(cwd: Path, *args: str, text: bool = True):
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, capture_output=True, text=text,
                          **({"encoding": "utf-8", "errors": "replace"} if text else {}), **_NO_WINDOW)


def _in_git(cwd: Path) -> bool:
    try:
        res = _git(cwd, "rev-parse", "--is-inside-work-tree")
    except OSError:
        return False
    return res.returncode == 0 and res.stdout.strip() == "true"


def ensure_git_exclude(cwd: Path) -> bool:
    """Add `.agy-loop/` to the repo's `info/exclude` once (never to a tracked .gitignore). False outside git."""
    if not _in_git(cwd):
        return False
    # `--git-path` gives the COMMON dir's info/exclude in a linked worktree; relative paths are relative to cwd.
    res = _git(cwd, "rev-parse", "--git-path", "info/exclude")
    if res.returncode != 0 or not res.stdout.strip():
        return False
    exclude = cwd / res.stdout.strip()
    try:
        current = exclude.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    if EXCLUDE_LINE in (line.strip() for line in current.splitlines()):
        return True
    exclude.parent.mkdir(parents=True, exist_ok=True)
    sep = "" if not current or current.endswith("\n") else "\n"
    with exclude.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{sep}# agy-loop work files (caddis_agy_loop.py)\n{EXCLUDE_LINE}\n")
    return True


def git_state(cwd: Path) -> str:
    if not _in_git(cwd):
        return "# Workspace state\n\nThis folder is not a git repository.\n"
    status = _git(cwd, "status", "--short", "--untracked-files=all").stdout
    stat = _git(cwd, "diff", "--stat", "HEAD").stdout or _git(cwd, "diff", "--stat").stdout
    text = (f"# Workspace state (git)\n\n## git status --short\n```\n{status.rstrip() or '(clean)'}\n```\n\n"
            f"## git diff --stat\n```\n{stat.rstrip() or '(no diff)'}\n```\n")
    return bound(text, STATE_LIMIT)


def _skip(rel_parts: tuple[str, ...]) -> bool:
    return any(part in SKIP_DIRS for part in rel_parts)


def workspace_digest(cwd: Path) -> str:
    """A hash of the working tree's state, for the stall guard. `.agy-loop/` and tool caches are left out."""
    h = hashlib.sha256()
    if _in_git(cwd):
        pathspec = ["--", ".", f":(exclude){WORK_DIR}", f":(exclude)**/{WORK_DIR}/**"]
        for args in (("diff", "--binary", "--no-ext-diff"), ("diff", "--cached", "--binary", "--no-ext-diff")):
            h.update(_git(cwd, *args, *pathspec, text=False).stdout or b"")
        names = _git(cwd, "ls-files", "--others", "--exclude-standard", "-z", *pathspec, text=False).stdout or b""
        for raw in sorted(n for n in names.split(b"\0") if n):
            rel = os.fsdecode(raw)
            if _skip(Path(rel).parts):
                continue
            h.update(raw + b"\0")
            try:
                h.update(hashlib.sha256((cwd / rel).read_bytes()).digest())
            except OSError:
                h.update(b"?")
        return h.hexdigest()
    for root, dirs, files in os.walk(cwd):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            p = Path(root) / name
            try:
                st = p.stat()
            except OSError:
                continue
            h.update(f"{p.relative_to(cwd).as_posix()}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
    return h.hexdigest()


def copy_context(files: list[Path], dest: Path) -> list[Path]:
    """Make `dest` hold exactly `files`; a second file of the same name becomes `2-<name>`, and so on.

    Files a kept run (`--keep-logs`, a failure) left in `dest` go first, so agy never reads a stale one; with no
    files `dest` is removed. Every source is read BEFORE `dest` is cleared, so a source inside `dest` itself is
    kept (no SameFileError, no self-deletion)."""
    snapshot = [(src.name, src.read_bytes()) for src in files]
    if dest.is_symlink():
        dest.unlink()
    elif dest.exists():
        shutil.rmtree(dest)  # never follows a link or junction inside (Python 3.8+)
    if not snapshot:
        return []
    dest.mkdir(parents=True)
    copied: list[Path] = []
    used: set[str] = set()
    for i, (src_name, data) in enumerate(snapshot, 1):
        name = src_name if src_name not in used else f"{i}-{src_name}"
        used.add(name)
        (dest / name).write_bytes(data)
        copied.append(dest / name)
    return copied


def _task_text(prompt: str, checks: list[str]) -> str:
    lines = ["# Task", "", prompt.strip(), ""]
    if checks:
        lines += ["# Checks", "", "After your turn the harness runs these commands in the workspace root. "
                  "Your work is done when all of them exit 0:", ""]
        lines += [f"- `{c}`" for c in checks]
        lines.append("")
    return "\n".join(lines)


def _summary(work: Path) -> str:
    try:
        return (work / "last-summary.md").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


# -- the loop -------------------------------------------------------------------------------------------------------------


def _resolve_agy() -> str:
    return shutil.which("agy") or "agy"


def main(argv: list[str] | None = None, agy=None) -> int:
    """`agy` is the agy call (argv, cwd, timeout_s) -> AgyResult; tests pass a fake. Default: run_agy."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = _parser()
    try:
        a = p.parse_args(sys.argv[1:] if argv is None else argv)
        prompt = _validate(p, a)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code in (0, None) else EXIT_USAGE
    agy = agy or run_agy
    cwd = a.cwd.resolve()
    work = cwd / WORK_DIR
    use_spend = not a.no_spend_wrapper and SPEND_SCRIPT.is_file()
    agy_timeout_s = a.timeout_mins * 60
    outer_timeout_s = agy_timeout_s + 120  # agy's own --print-timeout fires first; this is the backstop

    def command(round_no: int) -> list[str]:
        cmd = agy_argv(_resolve_agy(), a.model, a.timeout_mins, envelope(round_no, a.max_rounds))
        return spend_argv(cmd, agy_timeout_s + 60) if use_spend else cmd

    if a.dry_run:
        _say(f"workspace: {cwd}")
        _say(f"agy command (round 1): {subprocess.list2cmdline(command(1))}")
        for c in a.check:
            _say(f"check: {c}")
        for f in a.context_file:
            _say(f"context file: {f.resolve()} -> {WORK_DIR}/context/")
        _say(f"max rounds {a.max_rounds}, initial check {'on' if a.initial_check else 'off'}, "
             f"spend wrapper {'on' if use_spend else 'off'}")
        return EXIT_OK

    if not a.no_spend_wrapper and not use_spend:
        _warn(f"caddis_spend.py not found beside this script ({SPEND_SCRIPT.parent}); calling agy directly, "
              "with no spend log")
    work.mkdir(exist_ok=True)
    ensure_git_exclude(cwd)
    copy_context([f.resolve() for f in a.context_file], work / "context")
    (work / "task.md").write_text(_task_text(prompt, a.check), encoding="utf-8")
    check_timeout_s = a.check_timeout_mins * 60

    if a.check and a.initial_check:
        _say("running the checks before round 1")
        results = run_checks(a.check, cwd, check_timeout_s)
        (work / "last-check.txt").write_text(format_checks(results, "the initial check (before round 1)"),
                                             encoding="utf-8")
    else:
        note = "No check commands were given." if not a.check else "The checks have not run yet (not run yet)."
        (work / "last-check.txt").write_text(f"# Check results\n\n{note}\n", encoding="utf-8")

    before = workspace_digest(cwd)
    still = 0
    for round_no in range(1, a.max_rounds + 1):
        (work / "git-state.txt").write_text(git_state(cwd), encoding="utf-8")
        try:
            (work / "last-summary.md").unlink()
        except FileNotFoundError:
            pass
        _say(f"round {round_no} of {a.max_rounds}: agy is working")
        res = agy(command(round_no), cwd, outer_timeout_s)
        doc = _agy_document(res.stdout)
        _report_denials(doc)
        summary = _summary(work)
        if summary:
            _say(f"round {round_no} summary:\n{bound(summary, SUMMARY_LIMIT)}")
        if res.code != 0:
            tail = bound((res.stderr or res.stdout).strip(), 2000)
            _warn(f"agy exited {res.code} in round {round_no}; stopping. Logs kept in {work}\n{tail}")
            return EXIT_AGY_FAILED
        # A denial ends agy's turn with exit 0 (measured): no response and no change means the work never ran.
        aborted = _turn_aborted(doc) and workspace_digest(cwd) == before
        if not a.check:
            if aborted:
                _warn(f"round {round_no}: agy's turn ended on a denied permission with no response and no change; "
                      f"its work did not run. Logs kept in {work}")
                return EXIT_AGY_FAILED
            _say("agy finished (no checks given)")
            return _finish(work, a.keep_logs)
        results = run_checks(a.check, cwd, check_timeout_s)
        (work / "last-check.txt").write_text(format_checks(results, f"round {round_no}"), encoding="utf-8")
        failed = [r for r in results if r.code != 0]
        if not failed and aborted:
            _warn(f"round {round_no}: the checks pass, but agy's turn ended on a denied permission with no "
                  f"response and no change; its work did not run. Logs kept in {work}")
            return EXIT_AGY_FAILED
        if not failed:
            _say(f"all {len(results)} check(s) passed after round {round_no}")
            return _finish(work, a.keep_logs)
        _say(f"round {round_no}: {len(failed)} of {len(results)} check(s) failed")
        after = workspace_digest(cwd)
        still = still + 1 if after == before else 0
        before = after
        if still >= STALL_ROUNDS:
            _warn(f"stalled: {STALL_ROUNDS} rounds in a row made no change while {len(failed)} check(s) still "
                  f"fail. Stopping early. Logs kept in {work}")
            return EXIT_STALLED
    _warn(f"checks still fail after {a.max_rounds} round(s) (--max-rounds). Logs kept in {work}")
    return EXIT_MAX_ROUNDS


def _finish(work: Path, keep: bool) -> int:
    if keep:
        _say(f"logs kept in {work}")
    else:
        shutil.rmtree(work, ignore_errors=True)  # never follows a link or junction inside (Python 3.8+)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
