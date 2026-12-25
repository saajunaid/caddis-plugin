"""The checkpoint tier of /caddis:handoff: a cheap mid-phase handoff in two calls.

`tidy-targets --own-files <f> [--root <dir>]` (full handoff Step 4) prints the finished top-level plans, prompts
and parking-lot items in this session's own-files list, one per line, for `caddis_tidy.py --apply --only`.
`carry --to <worktree> <path>...` (Step 4 on the default branch) copies those files, with their uncommitted edits,
into the docs-PR worktree; it never changes this checkout. `release --branch <docs-pr branch> <path>...` then restores
each one here, only when the pushed branch holds its moved copy, so no edit is lost and no move stays staged here.
`verify-resume --name <ws> [--session-id <id>] [--root <dir>]` checks that a resumed session loaded every open row of
`.caddis/relay/<ws>.tasks.md` into its task store (`RESUME CHECK: ...`, exit 1 on a miss). Where `[autosave]` is on it
also compares the note with the newest live file, git and the pull requests: `NOTE CHECK: CURRENT`, `OUTDATED` with the
newer facts (exit 1) or `COULD NOT CHECK`.

PREPARE (`checkpoint --session-id <id> [--name <ws>] [--plan <path> --phase <id>]`) reads the relay hash
BEFORE the model composes the new relay, and prints the exact FINISH command. FINISH (`--relay-file` given)
checks `--kt` and `caddis_fleet.py capture-check` on the draft first, writes the relay with
`put --require-status --expected-hash`, so a peer's change made in between is never overwritten, prints
`capture: <summary>`, runs the cheap checklist rows, prints the resume block, and ends with the saved/open task count line.

Every repo path (relay, session state, plan, sub-tool `--root`) is under the git top level of the cwd, resolved once
(`git rev-parse --show-toplevel`; outside a git repo, the cwd), so a checkpoint run from a subfolder writes the relay
where the next session's inject_relay hook reads it. The notes (`.caddis/relay/`) are in the main checkout, also from a
worktree (`caddis_workstreams.shared_root`). Every sibling runs with that root as its cwd. A relative `--plan`
is relative to the root; a relative `--relay-file` is relative to the cwd.

PREPARE without `--name` uses `caddis_workstreams.py resolve`, then the one `.caddis/relay/*.md` whose frontmatter
`session_id` is this session's (as inject_relay.py matches it); with none or two, it refuses. FINISH never refuses on
a dropped open item or the size: `put --carry-dropped` appends each dropped item under `## Carried from the previous
relay` (before the size check) and `put --budget-warn` writes a relay over the 4,000-character budget; each prints
a WARNING. `--allow-dropped` still drops on purpose.

Refusals (exit 1): a headless session (`CADDIS_HEADLESS`), the coordinator's relay, a coordinator check that
cannot run or cannot be read (the safe side is to refuse), FINISH without `--idle`, a missing or invalid `--kt`,
a relay draft without a valid capture decision (`## Learnings captured`), and a failed relay write. After the
relay is written, a late error (no resume block, an exception) exits 1 with the last line `ERROR after relay write: ...`; FINISH still prints the resume block when it can. Any
other internal error exits 1 with `CHECKPOINT: internal error: ...` on stderr. In a shared checkout the checkpoint changes
no tracked file (the Tracker row and `kb-index` are skipped; card state goes in the local relay). Siblings run as subprocesses
with `sys.executable`, found in this script's dir, then `<dir>/../claude-harness/scripts` (source tree).
A missing sibling degrades open (`skipped: <script> not installed`), except the relay write, the coordinator
check and the resume block.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

try:
    import caddis_run  # stable_command: text a later session reads never names a versioned plugin path
except ModuleNotFoundError as exc:
    if exc.name != "caddis_run":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import caddis_run

BUDGET = 4000
HEADLESS_VALUES = {"1", "true", "yes", "on"}
ROWS = ("knowledge-transfer", "plan-tracker", "relay", "tasks-file", "kb-index", "violations-report",
        "usage-record", "tidy-apply", "state-prune", "prune-list", "handover-check", "own-cleanup")
CHECKPOINT_TIER_ROWS = ("violations-report", "tidy-apply", "state-prune", "prune-list", "own-cleanup")
SHARED_SKIP = "skipped: shared checkout (card state is in the relay)"
SESSION_ENV_VARS = ("CADDIS_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_CODE_SESSION_ID")
_HERE = Path(__file__).resolve().parent
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _session_id_from_env() -> str:
    """First non-blank value of `CADDIS_SESSION_ID`, `CLAUDE_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`, or ""."""
    for name in SESSION_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _sibling(name: str) -> Path | None:
    for folder in (_HERE, _HERE.parent / "claude-harness" / "scripts"):
        path = folder / name
        if path.is_file():
            return path
    return None


def _run(root: Path, script: str, *args: str) -> subprocess.CompletedProcess | None:
    """Run a sibling script in `root`; None when it is not installed. Never `python -I` (siblings import siblings)."""
    path = _sibling(script)
    if path is None:
        return None
    return subprocess.run([sys.executable, str(path), *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300, creationflags=_NO_WINDOW)


def _output(res: subprocess.CompletedProcess) -> str:
    return ((res.stdout or "") + (res.stderr or "")).strip()


def _headless() -> bool:
    return os.environ.get("CADDIS_HEADLESS", "").strip().lower() in HEADLESS_VALUES


def _git(cwd: Path, *args: str) -> str | None:
    try:
        res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def _module(name: str):
    """A sibling script as a module. Its folder goes on sys.path (claude-harness/scripts in the source tree)."""
    folder = str((_sibling(name + ".py") or _HERE).parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return importlib.import_module(name)


def _notes_root(root: Path) -> Path:
    """The main checkout, which holds the notes; `root` when caddis_workstreams.py is not installed."""
    found = _module("caddis_workstreams").shared_root(root) if _sibling("caddis_workstreams.py") else None
    return found or root


def _repo_root() -> Path:
    """The git top level of the cwd (a worktree's own folder in a worktree), else the cwd. inject_relay.py reads the
    relay at the same place, so a checkpoint from a subfolder lands where the next session looks."""
    cwd = Path.cwd()
    top = _git(cwd, "rev-parse", "--show-toplevel")
    return Path(top) if top else cwd


def _plan_path(root: Path, plan: str) -> Path:
    path = Path(plan)
    return path if path.is_absolute() else root / path


def _resolve_name(args: argparse.Namespace) -> str | None:
    if args.name:
        return args.name
    root = args.root
    live = _module("session_state").live_files(root).values() if not args.plan and _sibling("session_state.py") else ()
    plan = args.plan or next((e.get("plan") for e in live if args.session_id and e.get("session_id") == args.session_id), None)
    extra = ["--plan", Path(plan).stem] if plan else []
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if not extra and branch and branch != "HEAD":
        # On the default branch there is no workstream name: without --default-branch the resolver names it `branch.main`.
        head = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") or ""
        extra = ["--branch", branch, "--default-branch", head.split("/", 1)[-1] if head else "main"]
    res = _run(root, "caddis_workstreams.py", "resolve", *extra)
    name = res.stdout.strip() if res is not None and res.returncode == 0 else ""
    return name or _session_relay(root, args.session_id)


def _session_relay(root: Path, session_id: str) -> str | None:
    """The name of the one relay whose frontmatter `session_id` is this session's (inject_relay.py matches the
    same field); None for no match or two."""
    if _sibling("caddis_frontmatter.py") is None or not session_id:
        return None
    parse = _module("caddis_frontmatter").parse
    found = []
    for path in sorted((_notes_root(root) / ".caddis" / "relay").glob("*.md")):
        try:
            meta = parse(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(meta.get("session_id") or "") == session_id:
            found.append(path.stem)
    return found[0] if len(found) == 1 else None


_NO_COORDINATOR = "no coordinator config"


def _coordinator_relay(root: Path) -> tuple[bool, str | None]:
    """(known, relay). known is False when the check cannot run or its answer cannot be read."""
    res = _run(root, "caddis_coordinate.py", "config", "show", "--path", str(root), "--json")
    if res is None:
        return False, "caddis_coordinate.py not installed"
    if res.returncode != 0:
        out = _output(res)
        if _NO_COORDINATOR in out:
            return True, None
        return False, out[:200] or f"exit {res.returncode}"
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return False, "config show did not print JSON"
    if not isinstance(data, dict):
        return False, "config show did not print a JSON object"
    relay = data.get("relay")
    return True, relay if isinstance(relay, str) else None


def _own_files(root: Path, session_id: str) -> list[str]:
    """The `## Files changed this session` list of the session state file (handoff Step 0, point 1)."""
    path = root / ".caddis" / "session-state" / f"{session_id}.md"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []
    out, inside = [], False
    for line in lines:
        if line.startswith("## "):
            inside = line.strip() == "## Files changed this session"
        elif inside and line.strip().startswith("- "):
            out.append(line.strip())
    return out


def _shared(root: Path, session_id: str) -> str:
    """`no`, `yes <reason>`, or `unknown (<why>)`. FINISH treats anything but `no` as shared."""
    fd, tmp = tempfile.mkstemp(prefix="caddis-own-files-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(_own_files(root, session_id)) + "\n")
        res = _run(root, "caddis_checkout_guard.py", "shared", "--root", str(root), "--own-files", tmp)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if res is None:
        return "unknown (caddis_checkout_guard.py not installed)"
    for line in res.stdout.splitlines():
        if line.startswith("SHARED: "):
            return line[len("SHARED: "):].strip()
    return "unknown (" + (_output(res)[:200] or "no answer") + ")"


FORMAT_HELP = ("the relay file needs frontmatter (type: relay, workstream, branch, plan, session_id, generated.at), "
               "a `## Next step` section, a `## Resume prompt` section with one fenced block, and a last line that is "
               "exactly one of: STATUS: CONTINUE | STATUS: OWNER-GATE <P>-OG<n> (a gate id such as P2-OG1) | "
               "STATUS: BLOCKED <owner> | STATUS: FAILED <reason>")
# The capture-check format (caddis_fleet.py CAPTURE_KINDS and CAPTURE_STORES), said before the draft is written.
CAPTURE_HELP = ("the relay's `## Learnings captured` section holds ONE capture line: `capture: <n> routed` followed by n "
                "lines `- <kind>: <one line> -> <store>: <target>`, or `capture: none -> <reason>` (3+ words). "
                "Kinds: decision, root-cause, workaround, owner-rule. Stores: memory, kb, agents-md, park. "
                "Every `- ` line in that section must be a routed line")


def _parse_tasks_count(text: str) -> dict | None:
    """Parse the last `[TASKS-COUNT] key=value ...` line in `text`, or None when absent or invalid."""
    line = ""
    for raw in text.splitlines():
        if raw.startswith("[TASKS-COUNT] "):
            line = raw[len("[TASKS-COUNT] "):].strip()
    if not line:
        return None
    kv: dict[str, str] = {}
    for token in line.split():
        key, sep, val = token.partition("=")
        if sep and key:
            kv[key] = val
    try:
        saved = int(kv["saved"])
        carried = int(kv.get("carried", "0"))
        raw_open = kv["store_open"]
        store_open = None if raw_open == "-" else int(raw_open)
    except (KeyError, ValueError):
        return None
    return {
        "saved": saved,
        "store_open": store_open,
        "carried": carried,
        "source": kv.get("source", ""),
    }


def _tasks_file(root: Path, session_id: str, name: str, warned: list | None = None,
                counts: dict | None = None) -> tuple[str, str]:
    """Run `session_state.py tasks-file`; return (row status, tasks line text). Its `CHECKPOINT WARNING` lines
    (open rows kept because this session's task list lacks them, an empty task store) are printed here, so the
    checkpoint never hides a shrinking task list."""
    res = _run(root, "session_state.py", "tasks-file", "--session-id", session_id, "--relay", name,
               "--root", str(root))
    if res is None:
        status = "skipped: session_state.py not installed"
    elif res.returncode != 0:
        status = "failed: " + (_output(res)[:200] or f"exit {res.returncode}")
    else:
        # tasks-file always exits 0 so a handoff never blocks on it. A `[TASKS] skipped` line means the tasks
        # were NOT saved: report it, or the next session reloads an older list.
        # `[TASKS-FILE] skipped: <error>` is its catch-all for an unexpected error.
        skipped = next((ln for ln in ((res.stdout or "") + "\n" + (res.stderr or "")).splitlines()
                        if ln.startswith(("[TASKS] skipped", "[TASKS-FILE] skipped"))
                        or (ln.startswith("[TASKS] no session-state file") and "nothing saved" in ln)), "")
        # Split on the line prefix, not on the word anywhere: a `no session-state file at <path>; nothing saved`
        # line has no "skipped" prefix, and its path may hold that word. Its whole text is the reason.
        prefix = next((p for p in ("[TASKS] skipped", "[TASKS-FILE] skipped") if skipped.startswith(p)), "")
        rest = skipped[len(prefix):] if prefix else skipped[len("[TASKS]"):]
        reason = rest.lstrip(": ").strip()[:200]
        status = ("skipped: " + reason if reason else "skipped") if skipped else "done"
        warnings = [ln for ln in (res.stdout or "").splitlines() if ln.startswith("CHECKPOINT WARNING")]
        for line in warnings:
            print(line)
        if warned is not None:
            warned.extend(warnings)
        if counts is not None and not skipped:
            parsed = _parse_tasks_count(res.stdout or "")
            if parsed is not None:
                counts.update(parsed)
        if warnings and status == "done":
            status = "done (open rows carried or task store empty: see CHECKPOINT WARNING)"
    rel = f".caddis/relay/{name}.tasks.md"  # printed repo-relative, but in a worktree with the main checkout before it
    notes = _notes_root(root)
    if any((place / rel).is_file() for place in (notes, root)):
        rel = (notes / rel).as_posix() if notes.resolve() != root.resolve() and (notes / rel).is_file() else rel
        cmd = f'{caddis_run.stable_command("caddis_handoff.py")} verify-resume --name {name}'
        sentence = f"Load every open row of {rel} with TaskCreate (subject unchanged), then run: {cmd}"
        return status, f"{rel} (put this line in the resume prompt: {sentence})"
    return status, "none"


def _refusals(root: Path, name: str) -> int | None:
    if _headless():
        print("CHECKPOINT: refused headless: return BLOCKED with your state")
        return 1
    known, relay = _coordinator_relay(root)
    if not known:
        print(f"CHECKPOINT: cannot tell if {name} is the coordinator relay ({relay}): run /caddis:handoff")
        return 1
    if name == relay:
        print("CHECKPOINT: coordinator: run /caddis:handoff")
        return 1
    return None


def prepare(args: argparse.Namespace) -> int:
    if _headless():
        print("CHECKPOINT: refused headless: return BLOCKED with your state")
        return 1
    name = _resolve_name(args)
    if not name:
        print("CHECKPOINT: no workstream name: pass --name <ws>")
        return 1
    root = args.root
    refused = _refusals(root, name)
    if refused is not None:
        return refused
    hashed = _run(root, "caddis_workstreams.py", "hash", name, "--root", str(root))
    if hashed is None or hashed.returncode != 0:
        why = "caddis_workstreams.py not installed" if hashed is None else _output(hashed)[:200]
        print(f"CHECKPOINT: cannot read the relay hash: {why}")
        return 1
    digest = hashed.stdout.strip() or "none"
    shared = _shared(root, args.session_id)
    _status, tasks = _tasks_file(root, args.session_id, name)
    plan = f" --plan {args.plan} --phase {args.phase}" if args.plan and args.phase else ""
    print(f"workstream: {name}")
    print(f"relay: .caddis/relay/{name}.md")
    print(f"hash: {digest}")
    print(f"shared: {shared}")
    print(f"tasks: {tasks}")
    print(f"budget: {BUDGET}")
    print("format: " + FORMAT_HELP)
    print("learnings: " + CAPTURE_HELP)
    print(f'next: python "{Path(__file__).resolve()}" checkpoint --session-id {args.session_id} --name {name} '
          f"--relay-file <tmp> --expected-hash {digest} --kt <done|skipped:reason> --idle{plan}")
    return 0


def _tracker_row(root: Path, plan: str | None, phase: str | None, shared: str) -> str:
    if shared != "no":
        return SHARED_SKIP
    if not plan or not phase:
        return "skipped: no --plan and --phase"
    try:
        lines = _plan_path(root, plan).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as exc:
        return f"failed: cannot read {plan}: {exc}"
    pattern = re.compile(rf"^(phase\s+)?{re.escape(phase)}(\s|$)", re.IGNORECASE)
    inside = False
    for line in lines:
        if line.startswith("## "):
            inside = line.strip().lower().startswith("## tracker")
        elif inside and line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and pattern.match(cells[0]):
                if "in progress" in line.lower():
                    return "done"
                return f"failed: the Tracker row for phase {phase} does not say in progress"
    return f"failed: no Tracker row for phase {phase} in {plan}"


def _kt_row(kt: str | None) -> str:
    if kt == "done":
        return "done"
    if kt and kt.startswith("skipped:"):
        reason = kt[len("skipped:"):].strip()
        if reason:
            return f"skipped: {reason}"
    return "failed: --kt must be done or skipped:<reason>"


def _capture_check(root: Path, relay_file: str) -> tuple[bool, str]:
    res = _run(root, "caddis_fleet.py", "capture-check", "--relay-file", os.path.abspath(relay_file))
    if res is None:
        return True, "capture: skipped: caddis_fleet.py not installed"
    if res.returncode == 0:
        return True, "capture: " + (res.stdout or "").strip().removeprefix("CAPTURE: ")
    if res.returncode == 1:
        print(_output(res))
        return False, ("CHECKPOINT: no capture decision: fix ## Learnings captured in the relay file "
                       "(handoff Step 1), then run the same finish again; the relay was not written")
    why = _output(res)[:200] or f"exit {res.returncode}"
    return False, f"CHECKPOINT: capture check failed: {why}; the relay was not written"


def _checklist(rows: dict[str, str]) -> None:
    print("=== CHECKPOINT CHECKLIST ===")
    for i, name in enumerate(ROWS, start=1):
        print(f"{i:>2} {name:<18} {rows.get(name, 'skipped: not run')}")


def finish(args: argparse.Namespace) -> int:
    if _headless():
        print("CHECKPOINT: refused headless: return BLOCKED with your state")
        return 1
    if not args.idle:
        print("CHECKPOINT: wait until no agent or background command runs")
        return 1
    if not args.name or not args.expected_hash:
        print("CHECKPOINT: finish needs --name and --expected-hash (run prepare first)")
        return 1
    root = args.root
    refused = _refusals(root, args.name)
    if refused is not None:
        return refused
    name, rows = args.name, {}
    try:
        rows["knowledge-transfer"] = _kt_row(args.kt)
        if rows["knowledge-transfer"].startswith("failed"):
            print("CHECKPOINT: --kt must be done or skipped:<reason>; the relay was not written")
            return 1
        ok, capture = _capture_check(root, args.relay_file)
        if not ok:
            print(capture)
            return 1
        shared = _shared(root, args.session_id)
        rows["plan-tracker"] = _tracker_row(root, args.plan, args.phase, shared)

        # `put` accepts `none` (lower case) or a lower-case SHA-256 hex digest.
        expected = args.expected_hash.strip().lower()
        # The sibling runs in the root: a relative --relay-file is made absolute against the caller's cwd first.
        # `=` form: a reason that starts with `-` must not read as an option.
        dropped = [] if args.allow_dropped is None else [f"--allow-dropped={args.allow_dropped}"]
        # The checkpoint never refuses on a dropped item or the size: put carries and warns instead.
        put = _run(root, "caddis_workstreams.py", "put", name, os.path.abspath(args.relay_file), "--require-status",
                   "--carry-dropped", "--budget-warn", "--expected-hash", expected, "--session-id", args.session_id,
                   "--root", str(root), *dropped)
    except Exception as exc:  # no traceback: the next step must be a clear line, and nothing was written
        print(f"CHECKPOINT: error before the relay write: {type(exc).__name__}: {exc}; the relay was not written")
        return 1
    if put is None or put.returncode != 0:
        print(_output(put) if put is not None else "caddis_workstreams.py not installed")
        print("CHECKPOINT: row 3 relay failed: the relay was not written; nothing after it ran")
        return 1
    print(f"relay written: .caddis/relay/{name}.md")
    if (put.stderr or "").strip():
        print(put.stderr.strip())  # `dropped on purpose (<reason>):` lines and any WARNING, so the owner sees them
    print(capture)
    state = {"resume": False}
    try:
        return _after_put(args, name, rows, state, shared)
    except Exception as exc:  # the relay is written: never exit 0 without the resume text
        if not state["resume"]:
            try:
                _resume_block(root, name, args.session_id, state, getattr(args, "new_name", False))
            except Exception:
                pass
        _late_error(f"{type(exc).__name__}: {exc}")
        return 1


def _late_error(reason: str) -> None:
    print(f"ERROR after relay write: {reason}; the relay IS written, resume with the printed relay path")


def _resume_block(root: Path, name: str, session_id: str, state: dict, new_name: bool = False) -> str | None:
    """Print the resume block; return None when printed, else the reason it could not be built."""
    block = _run(root, "caddis_fleet.py", "resume-block", "--name", name, "--session-id", session_id,
                 "--root", str(root), *(["--new-name"] if new_name else []))
    if block is None:
        return "caddis_fleet.py not installed, no resume block"
    sys.stdout.write(block.stdout)
    if block.returncode != 0:
        sys.stdout.write(block.stderr)
        return "resume-block failed: " + ((block.stderr or "").strip()[:200] or f"exit {block.returncode}")
    state["resume"] = "=== RESUME ===" in block.stdout
    return None


def _kb_index_row(root: Path, shared: str) -> str:
    if shared != "no":
        return "skipped: shared checkout (reindex in the docs-PR worktree)"
    dirty = _git(root, "status", "--porcelain", "--", ".caddis/kb")
    if dirty is None:
        return "skipped: git status failed"
    if not dirty:
        return "skipped: no KB note changed"
    res = _run(root, "check_doc_coverage.py", "--reindex")
    if res is None:
        return "skipped: check_doc_coverage.py not installed"
    if res.returncode != 0:
        return "failed: " + (_output(res)[:200] or f"exit {res.returncode}")
    return "done"


def _tasks_count_line(counts: dict | None) -> str:
    """The final checkpoint line showing saved vs store-open task counts."""
    if not counts or "saved" not in counts:
        return "tasks: unknown (session_state.py printed no count)"
    saved = counts["saved"]
    store_open = counts.get("store_open")
    carried = counts.get("carried", 0)
    if store_open is None:
        return f"tasks: {saved} saved (no task store on this harness)"
    if saved != store_open or carried:
        return f"CHECKPOINT WARNING: tasks: {saved}/{store_open} ({carried} carried) - check before /clear"
    return f"tasks: {saved}/{store_open}"


def _after_put(args: argparse.Namespace, name: str, rows: dict[str, str], state: dict, shared: str) -> int:
    root = args.root
    rows["relay"] = "done"
    index = _run(root, "caddis_workstreams.py", "render-index", "--session-id", args.session_id, "--root", str(root))
    if index is not None and index.returncode != 0:
        rows["relay"] = "done (render-index failed: " + _output(index)[:160] + ")"

    task_warnings: list[str] = []
    task_counts: dict = {}
    rows["tasks-file"], _tasks = _tasks_file(root, args.session_id, name, task_warnings, task_counts)

    gate = _run(root, "caddis_gate.py", "handover-check", "--doc", str(_notes_root(root) / ".caddis" / "relay" / f"{name}.md"),
                "--repo-root", str(root))  # no --max-chars: put already warned on the size budget
    if gate is None:
        rows["handover-check"] = "skipped: caddis_gate.py not installed"
    elif gate.returncode != 0:
        rows["handover-check"] = "failed: " + (_output(gate)[:200] or f"exit {gate.returncode}")
        print(_output(gate))
        _checklist(rows)
        print(f"CHECKPOINT: handover-check failed: fix .caddis/relay/{name}.md, then run "
              "the hash and the finish again")
        return 1
    else:
        rows["handover-check"] = "done"

    usage = _run(root, "session_state.py", "usage", "--session-id", args.session_id, "--root", str(root))
    if usage is None:
        rows["usage-record"] = "skipped: session_state.py not installed"
    elif usage.returncode != 0:
        rows["usage-record"] = "failed: " + (_output(usage)[:200] or f"exit {usage.returncode}")
    else:
        rows["usage-record"] = "done"
    rows["kb-index"] = _kb_index_row(root, shared)
    for row in CHECKPOINT_TIER_ROWS:
        rows[row] = "skipped: checkpoint tier"

    if args.plan and _git(root, "status", "--porcelain", "--", str(_plan_path(root, args.plan))):
        print("plan file modified, not committed")
    _checklist(rows)
    failed = _resume_block(root, name, args.session_id, state, getattr(args, "new_name", False))
    print(_tasks_count_line(task_counts))  # last, so the long output above cannot hide it
    if failed is not None:
        _late_error(failed)
        return 1
    return 0


_TIDY_KINDS = ("plans", "prompts", "parking-lot")


def _caddis_rel(raw: str) -> str | None:
    """`.caddis/<kind>/<file>.md` for an own-files line that names a top-level plan, prompt or parking-lot
    file, whichever checkout it was edited in (this one, or the Step 0 worktree); else None."""
    item = raw.strip()
    if item.startswith("- "):
        item = item[2:].strip()
    if len(item) >= 2 and item.startswith("`") and item.endswith("`"):
        item = item[1:-1]
    norm = "/" + item.replace("\\", "/").lstrip("/")
    at = norm.rfind("/.caddis/")
    if at < 0:
        return None
    parts = norm[at + 1:].split("/")
    if len(parts) != 3 or parts[1] not in _TIDY_KINDS or not parts[2].lower().endswith(".md"):
        return None
    return "/".join(parts)


def tidy_targets(root: Path, own_files: Path, movable: bool = False) -> int:
    """Print the finished top-level artifacts in this session's own-files list, one repo-relative path per
    line: what `caddis_tidy.py --apply --only` should get at handoff Step 4. Another session's finished item
    is never printed, so a handoff cannot sweep it (2026-11-07). Nothing printed means none.

    By default a colliding item and a plan held for open Tracker rows are printed too: the `--only` run reports
    them (exit 1 / exit 2). `movable` prints only what tidy would move now: Step 4 carries just those into the
    docs-PR worktree, so a held or colliding item is never taken out of this checkout."""
    root = Path(root).resolve()
    try:
        lines = own_files.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    own = {rel for rel in map(_caddis_rel, lines) if rel}
    if not own:
        return 0
    caddis_tidy = _tidy_module()
    report = caddis_tidy.tidy(root, apply=False)
    finished = list(report.would_move)  # would_move never holds a collision
    if not movable:
        finished += [*report.collisions, *(path for path, _ in report.open_rows_held)]
    for rel in sorted({path.relative_to(root).as_posix() for path in finished} & own):
        print(rel)
    return 0


def _tidy_module():
    if str(_HERE) not in sys.path:
        sys.path.insert(0, str(_HERE))
    import caddis_tidy  # ships beside this file

    return caddis_tidy


def _tracked(root: Path, rel: str) -> bool | None:
    try:
        res = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", "--", rel],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    if res.returncode == 0:
        return True
    return False if "did not match" in (res.stderr or "") else None


def _artifact_paths(root: Path, paths: list[str], verb: str) -> list[str] | None:
    """The deduplicated repo-relative artifact paths, or None (after a refusal line) when one is not a real
    top-level file of `.caddis/{plans,prompts,parking-lot}/` in `root` (a symlink is refused too)."""
    out: list[str] = []
    for raw in paths:
        rel = raw.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        src = root / rel
        if _caddis_rel(rel) != rel or src.is_symlink() or src.resolve() != src:
            print(f"{verb}: refused: {raw} is not a top-level file in .caddis/plans/, .caddis/prompts/ or "
                  ".caddis/parking-lot/; nothing was changed")
            return None
        if rel not in out:
            out.append(rel)
    return out


def carry(root: Path, to: Path, paths: list[str]) -> int:
    """Copy this session's own artifacts, with their uncommitted edits, from this checkout into the Step 4
    docs-PR worktree, at the same relative paths (2026-11-08). The worktree comes from origin/<default>, so
    without this the session's local status flips are not in it. COPIES ONLY: this checkout is never changed
    (`release` restores it later, once the docs PR branch holds the moves).

    All files are copied and checked byte-equal first. If any copy fails, every file this run wrote in the
    worktree is put back as it was (deleted when it was new) and the exit is 1. Prints `CARRIED: <path>`."""
    root, to = Path(root).resolve(), Path(to).resolve()
    if root == to:
        print("CARRY: refused: --to is this checkout")
        return 1
    if not to.is_dir():
        print(f"CARRY: refused: no worktree at {to}")
        return 1
    rels = _artifact_paths(root, paths, "CARRY")
    if rels is None:
        return 1
    for rel in rels:
        if not (root / rel).is_file():
            print(f"CARRY: refused: {rel} does not exist in this checkout; nothing was changed")
            return 1
    written: list[tuple[Path, bytes | None]] = []  # (worktree file, its bytes before this run; None = new)
    try:
        for rel in rels:
            data = (root / rel).read_bytes()
            dst = to / rel
            before = dst.read_bytes() if dst.is_file() else None
            dst.parent.mkdir(parents=True, exist_ok=True)
            written.append((dst, before))
            dst.write_bytes(data)
            if dst.read_bytes() != data:
                raise OSError(f"the copy of {rel} differs from this checkout")
    except OSError as exc:
        print(f"CARRY: failed: {exc}; the worktree is put back, this checkout was not changed")
        for dst, before in reversed(written):
            try:
                if before is None:
                    dst.unlink(missing_ok=True)
                else:
                    dst.write_bytes(before)
            except OSError as undo:
                print(f"CARRY: could not put back {dst}: {undo}")
        return 1
    for rel in rels:
        print(f"CARRIED: {rel}")
    return 0


def _blob_id(root: Path, rel: str, data: bytes) -> str | None:
    """The blob id git would store for `data` at `rel` (its clean filters, such as CRLF to LF, applied)."""
    try:
        res = subprocess.run(["git", "-C", str(root), "hash-object", "--stdin", f"--path={rel}"], input=data,
                             capture_output=True)
    except OSError:
        return None
    return res.stdout.decode("ascii", "replace").strip() if res.returncode == 0 else None


def release(root: Path, branch: str, paths: list[str]) -> int:
    """After the Step 4 docs PR is open, restore each carried artifact in this checkout, but only when the
    pushed branch holds it, moved: `origin/<branch>:.caddis/<kind>/done/<file>` must be the same blob as this
    checkout's file (as git would store it), or as that file with the `status: done` that tidy writes into a
    plan whose Tracker is complete. Then a tracked file is restored (`git checkout -- <path>`) and an untracked
    one deleted. Anything else is left as it is with `kept: <path> (<reason>)`. Exit 0 when all were released."""
    root = Path(root).resolve()
    rels = _artifact_paths(root, paths, "RELEASE")
    if rels is None:
        return 1
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch) or branch.startswith("-"):
        print(f"RELEASE: refused: {branch!r} is not a branch name")
        return 1
    fetched = _git(root, "fetch", "--quiet", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
    if fetched is None:
        for rel in rels:
            print(f"kept: {rel} (cannot fetch origin/{branch})")
        return 1
    caddis_tidy = _tidy_module()
    kept = 0
    for rel in rels:
        kind, name = rel.split("/")[1], rel.split("/")[2]
        done_rel = f".caddis/{kind}/done/{name}"
        src = root / rel
        reason = None
        remote = _git(root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}:{done_rel}")
        tracked = _tracked(root, rel)
        try:
            data = src.read_bytes() if src.is_file() else None
        except OSError as exc:
            data, reason = None, f"cannot read it: {exc}"
        if reason is None and data is None:
            reason = "it is no longer in this checkout"
        elif reason is None and not remote:
            reason = f"origin/{branch} has no {done_rel}"
        elif reason is None and tracked is None:
            reason = "git cannot say whether it is tracked"
        elif reason is None and tracked and _git(root, "diff", "--cached", "--name-only", "--", rel):
            reason = "it has a staged change"
        if reason is None:
            candidates = {_blob_id(root, rel, data)}
            text = data.decode("utf-8", "replace")
            flipped = caddis_tidy._set_header(text, {"status": "done"}) if kind == "plans" else None
            if flipped is not None:
                candidates.add(_blob_id(root, rel, flipped.encode("utf-8")))
            if remote not in candidates:
                reason = f"it differs from {done_rel} on origin/{branch}"
        if reason is None:
            try:
                if tracked:
                    res = subprocess.run(["git", "-C", str(root), "checkout", "--", rel], capture_output=True,
                                         text=True, encoding="utf-8", errors="replace")
                    if res.returncode != 0:
                        reason = "git could not restore it: " + (res.stderr or "").strip()[:160]
                else:
                    src.unlink()
            except OSError as exc:
                reason = f"could not restore it: {exc}"
        if reason is None:
            print(f"released: {rel}")
        else:
            kept += 1
            print(f"kept: {rel} ({reason})")
    return 1 if kept else 0


def _pull_requests(root: Path) -> list[dict] | None:
    """The newest 50 pull requests, [] without a remote, None when gh cannot tell."""
    if not _git(root, "remote"):
        return []
    try:
        res = subprocess.run(["gh", "pr", "list", "--state", "all", "--limit", "50", "--json",
                              "number,state,title,headRefName,createdAt,closedAt"], cwd=root, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=_NO_WINDOW)
        rows = json.loads(res.stdout) if res.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return rows if isinstance(rows, list) else None


NOTE_GRACE = timedelta(minutes=5)  # the turn that wrote the note ends, and saves its live file, a little later


def note_check(root: Path, name: str, session_id: str) -> tuple[str, list[str]]:
    """Is the note `<name>.md` older than what happened since? (CURRENT | OUTDATED | COULD NOT CHECK, the facts)."""
    try:
        workstreams, state = _module("caddis_workstreams"), _module("session_state")
        text = workstreams.read_relay(root, name)[0]
        meta = workstreams.parse(text)
        written = _utc(meta["generated"]["at"])
        main = workstreams.checkout_facts(root)["default_branch"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "COULD NOT CHECK", [f"the note .caddis/relay/{name}.md ({type(exc).__name__})"]
    branch, plan = str(meta.get("branch") or main), Path(str(meta.get("plan") or name)).name.removesuffix(".md")
    newer = []
    live = [e for e in state.live_files(root).values() if e.get("updated_at")]
    # agy gives its shell no session id: this session is then the newest one of its process.
    pid = None if session_id else _module("caddis_heartbeat").agent_pid("agy")
    mine = max((e for e in live if pid and e.get("pid") == pid), key=lambda e: e["updated_at"], default={})
    saved = [e for e in live if {name, plan} & {e.get("work"), e.get("plan")} and (e.get("phase") or not e.get("headless"))
             and e.get("session_id") != (session_id or mine.get("session_id"))]
    last = max(saved, key=lambda e: e["updated_at"], default=None)
    if last and _utc(last["updated_at"]) > written + NOTE_GRACE:
        tasks = "; ".join(str(t.get("subject")) for t in last.get("open_tasks") or []) or "none"
        newer.append(f"session {last['session_id']} saved its state at {last['updated_at']}: branch {last.get('branch')}, "
                     f"head {str(last.get('head'))[:9]}, goal: {last.get('goal')}, open tasks: {tasks}")
    # On the default branch the commits of others are no news: only a change of the plan is.
    looks = [[f"origin/{main}", "--", f".caddis/plans/{plan}.md"]]
    if branch != main:
        looks += [[f"refs/heads/{branch}", "--"], [f"refs/remotes/origin/{branch}", "--"]]
    for look in looks:
        log = _git(root, "log", "-5", f"--since={(written + timedelta(seconds=1)).isoformat()}", "--format=commit %h %s", *look)
        newer += [line for line in (log or "").splitlines() if line not in newer]
    pulls = _pull_requests(root)
    for pr in pulls or []:
        changed = pr.get("closedAt") or pr["createdAt"]
        named = re.search(rf"(?<![\w./-])#{pr['number']}\b", text) or (branch != main and pr["headRefName"] == branch)
        if named and _utc(changed) > written:
            newer.append(f"PR #{pr['number']} is {pr['state']} since {changed}: {pr['title']}")
    if newer:
        return "OUTDATED", newer
    return ("COULD NOT CHECK", ["the pull requests (gh gave no answer)"]) if pulls is None else ("CURRENT", [])


def _utc(value: str) -> datetime:
    when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def verify_resume(root: Path, name: str, session_id: str | None = None) -> int:
    """The row check, and the note check where `[autosave]` is on. Exit 1 when one of them says stop."""
    outdated = False
    if _sibling("session_state.py") and _module("session_state").autosave_on(root):
        result, facts = note_check(root, name, (session_id or "").strip() or _session_id_from_env())
        outdated = result == "OUTDATED"
        print(f"NOTE CHECK: {result}")
        for fact in facts:
            print(f"NOTE CHECK:   {fact}")
        if outdated:
            print("NOTE CHECK: stop. Tell the owner these facts, correct the note (checkpoint), then continue.")
    return _rows_check(root, name, session_id) or int(outdated)


def _rows_check(root: Path, name: str, session_id: str | None) -> int:
    """Check that this session loaded every open row of `<name>.tasks.md` via `session_state.py resume-check`."""
    if _sibling("session_state.py") is None:
        print("RESUME CHECK: skipped: session_state.py not installed")
        return 0
    sid = (session_id or "").strip() or _session_id_from_env()
    if not sid:
        print("RESUME CHECK: skipped: no session id (pass --session-id)")
        return 0
    root = Path(root).resolve()
    res = _run(root, "session_state.py", "resume-check", "--session-id", sid, "--relay", name, "--root", str(root))
    if res is None:
        print("RESUME CHECK: skipped: session_state.py not installed")
        return 0
    if res.stdout:
        sys.stdout.write(res.stdout)
    if res.stderr:
        sys.stderr.write(res.stderr)
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tidy-targets", help="print this session's finished top-level artifacts (handoff Step 4)")
    t.add_argument("--own-files", required=True, type=Path,
                   help="the Step 0 temp file: this session's `## Files changed this session` lines")
    t.add_argument("--root", type=Path, help="the checkout tidy runs in (default: the git top level of the cwd)")
    p = sub.add_parser("checkpoint", help="prepare (no --relay-file) or finish (--relay-file) a checkpoint")
    p.add_argument("--session-id", required=True)
    p.add_argument("--name", help="workstream name (default: caddis_workstreams.py resolve, then the one relay "
                                  "whose frontmatter session_id is --session-id)")
    p.add_argument("--plan")
    p.add_argument("--phase")
    p.add_argument("--relay-file", help="FINISH: the new relay text, written by the Write tool")
    p.add_argument("--expected-hash", help="FINISH: the hash PREPARE printed")
    p.add_argument("--kt", help="FINISH: done | skipped:<reason>")
    p.add_argument("--new-name", action="store_true",
                   help="FINISH: the owner asked for a new session name; passed to resume-block")
    p.add_argument("--idle", action="store_true", help="FINISH: no agent or background command runs")
    p.add_argument("--allow-dropped", metavar="REASON",
                   help="FINISH: drop open items of the stored relay on purpose instead of carrying them; REASON "
                        "says why (passed to caddis_workstreams.py put, which prints it with the dropped lines)")
    t.add_argument("--movable", action="store_true",
                   help="print only what tidy would move now (no held plan, no collision): the set to carry")
    c = sub.add_parser("carry", help="copy own artifacts with their edits into the Step 4 docs-PR worktree")
    c.add_argument("--to", required=True, type=Path, help="the WORKTREE: path that caddis_docs_pr.py start printed")
    c.add_argument("--root", type=Path, help="this checkout (default: the git top level of the cwd)")
    c.add_argument("paths", nargs="+", help="repo-relative paths that tidy-targets --movable printed")
    r = sub.add_parser("release", help="restore carried artifacts here once origin/<branch> holds their moves")
    r.add_argument("--branch", required=True, help="the docs-PR branch that caddis_docs_pr.py finish pushed")
    r.add_argument("--root", type=Path, help="this checkout (default: the git top level of the cwd)")
    r.add_argument("paths", nargs="+", help="the paths given to carry")
    v = sub.add_parser("verify-resume", help="check that this session loaded every open row of <name>.tasks.md")
    v.add_argument("--name", required=True, help="the workstream relay name")
    v.add_argument("--session-id", help="default: CADDIS_SESSION_ID, CLAUDE_SESSION_ID or CLAUDE_CODE_SESSION_ID")
    v.add_argument("--root", type=Path, help="this checkout (default: the git top level of the cwd)")
    args = parser.parse_args(argv)
    if args.cmd == "tidy-targets":
        return tidy_targets(args.root or _repo_root(), args.own_files, movable=args.movable)
    if args.cmd == "carry":
        return carry(args.root or _repo_root(), args.to, args.paths)
    if args.cmd == "release":
        return release(args.root or _repo_root(), args.branch, args.paths)
    if args.cmd == "verify-resume":
        return verify_resume(args.root or _repo_root(), args.name, args.session_id)
    try:
        args.root = _repo_root()  # once: every path and every sibling call uses it
        return finish(args) if args.relay_file else prepare(args)
    except Exception as exc:  # documented: an internal error exits 1, with no RESUME block
        print(f"CHECKPOINT: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
