"""Session presence (`whoami`, `peers`), `capture-check`, and `resume-block` for handoff."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import caddis_exit
except ModuleNotFoundError as exc:
    if exc.name != "caddis_exit":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-harness" / "scripts"))
    import caddis_exit
try:
    import caddis_routing  # SESSION_DEFAULTS: the model and effort each start line names
except ModuleNotFoundError as exc:
    if exc.name != "caddis_routing":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-harness" / "scripts"))
    import caddis_routing

try:
    import caddis_run  # stable_command: text a later session reads never names a versioned plugin path
except ModuleNotFoundError as exc:
    if exc.name != "caddis_run":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import caddis_run

_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}

_STAMP = re.compile(r"-\d{4}-\d{2}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


# ---- names & agent formatting -----------------------------------------------------------------

def role_of(name: str) -> str:
    """The name without a trailing `-MMDD-HH`; a name without it is its own role."""
    return _STAMP.sub("", name)


def new_name(role: str, now: datetime) -> str:
    return f"{role}-{now:%m%d}-{now:%H}"


def _fenced(text: str, lang: str = "text") -> str:
    longest = max((len(r) for r in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def _model_flags(role: str) -> str:
    model, effort = caddis_routing.session_start(role)
    return f"--model {model} --effort {effort}"


def model_line(role: str) -> str:
    """The first line of every resume block: the model and effort the next session starts on."""
    model, effort = caddis_routing.session_start(role)
    return f"Model for next session: {model}, effort {effort}\n"


_AGY_ENV_VARS = ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_CLI_ALIAS", "AGY_SESSION_ID")
_CODEX_ENV_VARS = ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SANDBOX")
_CLAUDE_ENV_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
SUPPORTED_AGENTS = ("claude", "agy", "codex")


def detect_agent(env: dict[str, str] | None = None) -> str:
    """Detect the active agent (`claude`, `agy`, or `codex`) from environment markers."""
    source = os.environ if env is None else env
    explicit = (source.get("CADDIS_AGENT") or "").strip().lower()
    if explicit == "antigravity":
        return "agy"
    if explicit in SUPPORTED_AGENTS:
        return explicit
    if any(source.get(var) for var in _AGY_ENV_VARS):
        return "agy"
    if any(source.get(var) for var in _CODEX_ENV_VARS):
        return "codex"
    if any(source.get(var) for var in _CLAUDE_ENV_VARS):
        return "claude"
    return "claude"


def _agy_model_for_role(role: str) -> str:
    _model, effort = caddis_routing.session_start(role)
    return caddis_routing.AGY_MODEL_BY_EFFORT.get(
        effort, caddis_routing.AGY_MODEL_BY_EFFORT[caddis_routing.AGY_DEFAULT_EFFORT]
    )


def _agent_model_line(role: str, agent: str) -> str:
    if agent == "agy":
        return f"Agent: agy (model {_agy_model_for_role(role)})\n"
    if agent == "codex":
        return "Agent: codex\n"
    return model_line(role)


def _agent_start_command(role: str, name: str, prompt: str, cd: str, agent: str) -> str:
    if agent == "agy":
        return f"{cd}agy --model {_agy_model_for_role(role)} {shell_arg(prompt)}"
    if agent == "codex":
        return f"{cd}codex {shell_arg(prompt)}"
    return f"{cd}claude {_model_flags(role)} --name {name} {shell_arg(prompt)}"


# ---- session presence -------------------------------------------------------------------------

def _name_file(session_id: str, root: Path) -> Path:
    """`<artifacts>/session-state/<sid>.name`, the file `whoami` writes."""
    slug = "".join(c for c in session_id if c.isalnum() or c in "-_")[:64]
    if not slug:
        raise ValueError("empty session id")
    try:
        from claudster_config import artifact_root
        art = Path(artifact_root(str(root)))
    except Exception:
        art = root / ".caddis"
    return art / "session-state" / f"{slug}.name"


def session_name(session_id: str, root: Path) -> tuple[str, bool]:
    """The session's display name and whether `whoami` recorded it; else the first 8 characters of the id."""
    try:
        line = _name_file(session_id, root).read_text(encoding="utf-8").split("\n", 1)[0].split("\t")[0].strip()
    except (OSError, UnicodeDecodeError, ValueError):
        line = ""
    return (line, True) if line else (session_id[:8], False)


def whoami(session_id: str, name: str, root: Path) -> Path:
    """Write `<artifacts>/session-state/<sid>.name`: one tab-separated line `name  repo root  branch`."""
    out = _name_file(session_id, root)
    branch = "-"
    for cmd in (["symbolic-ref", "--short", "-q", "HEAD"], ["rev-parse", "--short", "HEAD"]):
        try:
            proc = subprocess.run(["git", "-C", str(root), *cmd], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=30, **_NO_WINDOW_KW)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            branch = proc.stdout.strip()
            break
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"{name}\t{root}\t{branch}\n", encoding="utf-8")
    return out


# ---- live peers -------------------------------------------------------------------------------

# The same rule as `inject_relay._live_peers` (the SessionStart hook cannot be imported: it runs at import).
# test_peers_apply_the_same_liveness_rule_as_the_session_start_hook runs the hook's own source to keep them equal.
PEER_FRESH_S = 1800


def _slug(session_id: str) -> str:
    return "".join(c for c in session_id if c.isalnum() or c in "-_")[:64]


def _worktree_roots(root: Path) -> list[Path]:
    """`root` plus every worktree of its repo: a session in a linked worktree writes its state there."""
    roots = [root]
    try:
        proc = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=30, **_NO_WINDOW_KW)
    except (OSError, subprocess.SubprocessError):
        return roots
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            if line.startswith("worktree "):
                path = Path(line[len("worktree "):].strip())
                if path not in roots and path.resolve() != root:
                    roots.append(path)
    return roots


def _peer_name(base: Path, sid: str) -> str:
    try:
        return (base / f"{sid}.name").read_text(encoding="utf-8").split("\n", 1)[0].split("\t")[0].strip() or "-"
    except (OSError, UnicodeDecodeError):
        return "-"


def live_peers(session_id: str, root: Path, now: float | None = None) -> list[tuple[str, str, int]]:
    """[(name, session id, seconds since its state file was written)] for the other live local sessions of this repo.

    Live: a `<sid>.md` state file written within PEER_FRESH_S, with no newer `<sid>.ended` marker. The name is `-`
    when that session never ran `whoami`."""
    now = time.time() if now is None else now
    own = _slug(session_id)
    found: dict[str, tuple[str, int]] = {}
    for wt in _worktree_roots(root):
        try:
            from claudster_config import artifact_root
            base = Path(artifact_root(str(wt))) / "session-state"
        except Exception:
            base = wt / ".caddis" / "session-state"
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for fname in names:
            sid = fname[:-3]
            if not fname.endswith(".md") or (own and sid == own):
                continue
            try:
                mtime = (base / fname).stat().st_mtime
            except OSError:
                continue
            age = int(now - mtime)
            try:
                if (base / f"{sid}.ended").stat().st_mtime >= mtime:
                    continue
            except OSError:
                pass
            if 0 <= age <= PEER_FRESH_S and (sid not in found or age < found[sid][1]):
                found[sid] = (_peer_name(base, sid), age)
    return sorted(((name, sid, age) for sid, (name, age) in found.items()), key=lambda p: p[2])


# ---- resume block & capture check -------------------------------------------------------------

class ResumeError(ValueError):
    """The relay has no usable `## Resume prompt`."""


_RESUME_SECTION = re.compile(r"^## Resume prompt[^\n]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})[^\n`]*$")


def resume_prompt(relay_text: str) -> str:
    """The text inside the first fenced block of the relay's `## Resume prompt` section, verbatim."""
    m = _RESUME_SECTION.search(relay_text)
    if not m:
        raise ResumeError("relay has no ## Resume prompt section")
    body: list[str] = []
    fence: str | None = None
    for line in m.group(1).splitlines():
        if fence is None:
            opened = _FENCE_OPEN.match(line.strip())
            if opened:
                fence = opened.group(1)
            continue
        if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
            break
        body.append(line)
    else:
        if fence is None:
            raise ResumeError("## Resume prompt section has no fenced block")
        raise ResumeError("## Resume prompt fenced block is not closed")
    prompt = "\n".join(body).strip("\n")
    if not prompt.strip():
        raise ResumeError("## Resume prompt fenced block is empty")
    if caddis_run.VERSIONED_PATH.search(prompt):
        raise ResumeError(f"## Resume prompt: {caddis_run.VERSIONED_PATH_HELP}")
    return prompt


CAPTURE_KINDS = ("decision", "root-cause", "workaround", "owner-rule")
CAPTURE_STORES = ("memory", "kb", "agents-md", "park")
_CAPTURE_LINE = re.compile(r"^capture:\s*(?:(\d+)\s+routed|none\s*->\s*(.*))$")
_ROUTED_LINE = re.compile(
    r"^- (%s): (\S.*?) -> (%s): (\S.*)$"
    % ("|".join(map(re.escape, CAPTURE_KINDS)), "|".join(map(re.escape, CAPTURE_STORES))))
_HEADING_1_2 = re.compile(r"^#{1,2} ")


def learnings_section(relay_text: str) -> list[str] | None:
    """The stripped lines after the first `## Learnings captured` heading outside a fence, up to the next `#`/`##` heading."""
    section: list[str] | None = None
    fence: str | None = None
    for raw in relay_text.splitlines():
        line = raw.strip()
        if fence is not None:
            if line.startswith(fence) and not line.strip(fence[0]):
                fence = None
            continue
        opened = _FENCE_OPEN.match(line)
        if opened:
            fence = opened.group(1)
            continue
        if section is None:
            if line == "## Learnings captured":
                section = []
            continue
        if _HEADING_1_2.match(line):
            break
        section.append(line)
    return section


def _parse_capture(relay_text: str) -> tuple[str | None, str]:
    section = learnings_section(relay_text)
    if section is None:
        return ("relay has no ## Learnings captured section (handoff Step 1: record the capture decision)", "")
    routed: list[re.Match[str]] = []
    for line in section:
        if line.startswith("- "):
            m = _ROUTED_LINE.match(line)
            if not m:
                return (
                    f'bad routed line: {line} (want "- <kind>: <text> -> <store>: <target>"; '
                    f'kinds: {", ".join(CAPTURE_KINDS)}; stores: {", ".join(CAPTURE_STORES)})',
                    "",
                )
            routed.append(m)
    captures = [m for line in section if (m := _CAPTURE_LINE.match(line))]
    if not captures:
        return ('## Learnings captured has no capture line: write "capture: <n> routed" or "capture: none -> <reason>"', "")
    if len(captures) > 1:
        return (f"## Learnings captured has {len(captures)} capture lines; keep one", "")
    cap = captures[0]
    m_count = len(routed)
    if cap.group(1) is None:
        reason = cap.group(2).strip()
        if len(reason.split()) < 3:
            return ("capture: none needs a reason of 3 or more words", "")
        if m_count > 0:
            return (f"capture: none, but {m_count} routed line(s) follow", "")
        return (None, f"none -> {reason}")
    n = int(cap.group(1))
    if n == 0:
        return ('capture: 0 routed: write "capture: none -> <reason>" instead', "")
    if n != m_count:
        return (f"capture: {n} routed, but {m_count} routed line(s) follow", "")
    counts = {s: 0 for s in CAPTURE_STORES}
    for item in routed:
        counts[item.group(3)] += 1
    parts = ", ".join(f"{s} {counts[s]}" for s in CAPTURE_STORES if counts[s])
    return (None, f"{n} routed ({parts})")


def capture_problem(relay_text: str) -> str | None:
    """The first capture-decision problem in `relay_text`, or None when valid."""
    return _parse_capture(relay_text)[0]


def capture_summary(relay_text: str) -> str:
    """One-line summary of a valid capture decision (`capture_problem(relay_text)` is None)."""
    problem, summary = _parse_capture(relay_text)
    if problem is not None:
        raise ResumeError(problem)
    return summary


def one_line(text: str) -> str:
    """The text on one line, quotes unchanged: for a chat window, where no shell reads it."""
    return " ".join(text.split())


def shell_arg(text: str) -> str:
    """One word that PowerShell and bash read the same: single quotes, no expansion in either.
    PowerShell also ends the word at a typographic single quote, so each one becomes U+02BC, a letter to both.
    Windows PowerShell 5.1 drops a `"`: a path with no space loses its pair, so the command in it still runs."""
    text = re.sub(r"['\u2018-\u201b]", "\u02bc", one_line(text))
    text = re.sub(r'"([^"]*)"', lambda m: m[1] if m[1] and not re.search(r"\s", m[1]) else f"\u201d{m[1]}\u201d", text)
    return "'" + text.replace('"', "\u201d") + "'"


ANNOUNCE_ID = "<your session id>"


def announce_text(name: str, folder: str) -> str:
    """The sentence that makes the resumed session name itself. The launcher path stays unquoted on purpose:
    `shell_arg` cannot keep a `"` around a path with a space. So a home folder with a space does not work here."""
    py = f"python {caddis_run.launcher_path().as_posix()} caddis_fleet.py"
    return (f"Then announce yourself once. Run `{py} whoami --session-id {ANNOUNCE_ID} --name {name} --root .` and "
            f"`{py} peers --session-id {ANNOUNCE_ID} --root .` (your session id is printed at session start). "
            f"Send each peer that has a name (not `-`) one SendMessage: "
            f"`{name} started in {folder}: <next action>. No reply needed.` Send nothing else, and do not answer "
            f"a reply. If the script is missing or lists no peer, skip this.")


RESUME_PROMPT_LABEL = "After /clear in this window, paste this:"
RESUME_LINE_LABEL = "In a new terminal, paste this:"


def render_resume(session: str, session_id: str, workstream: str, prompt: str, role: str, stamp: datetime,
                  announce: bool = False, folder: str = "", root: Path | None = None,
                  rename: bool = False, agent: str = "claude") -> str:
    """The last output of `/caddis:handoff`: two labelled copy blocks (same window + new terminal)."""
    repo = f"Repo: {root.as_posix()}\n" if root is not None else ""
    cd = f'cd "{root.as_posix()}"; ' if root is not None else ""
    head = f"{_agent_model_line(role, agent)}=== RESUME ===\nSession: {session} ({session_id})\nWorkstream: {workstream}\n{repo}"
    name = new_name(role, stamp) if rename else workstream
    if announce:
        prompt = f"{prompt}\n{announce_text(name, folder)}"
    full = _agent_start_command(role, name, prompt, cd, agent)
    return (f"{head}{RESUME_PROMPT_LABEL}\n{_fenced(one_line(prompt))}\n"
            f"{RESUME_LINE_LABEL}\n{_fenced(full, 'bash')}\n")


def render_coordinator_resume(session: str, session_id: str, workstream: str) -> str:
    return (f"{model_line('coordinator')}=== RESUME ===\nSession: {session} ({session_id})\nWorkstream: {workstream}\n"
            "This session is the repo's coordinator. To resume, type these three lines in this window, one at a time:\n"
            "/clear\n/rename coordinator\n/caddis:coordinate start\n"
            f"Do not paste a resume prompt; /caddis:coordinate start reads .caddis/relay/{workstream}.md "
            "and its tasks itself.\n")


# ---- CLI --------------------------------------------------------------------------------------

def _coordinator_relay_problem(root: Path, name: str) -> str | None:
    try:
        import caddis_coordinate
    except ModuleNotFoundError as exc:
        if exc.name != "caddis_coordinate":
            raise
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import caddis_coordinate
    try:
        relay = caddis_coordinate.load_config(root).get("relay")
    except (OSError, ValueError) as exc:
        return f"--coordinator needs a valid .caddis/coordinator.md with relay {name!r}: {' '.join(str(exc).split())}"
    if relay != name:
        return (f"--coordinator: --name {name!r} is not the coordinator config relay {relay!r}"
                if relay else f"--coordinator: .caddis/coordinator.md has no relay (needs relay {name!r})")
    return None


def _resume_block_cli(args: argparse.Namespace) -> int:
    try:
        import caddis_workstreams
    except ModuleNotFoundError as exc:
        if exc.name != "caddis_workstreams":
            raise
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import caddis_workstreams
    root = args.root.resolve()
    if args.coordinator:
        problem = _coordinator_relay_problem(root, args.name)
        if problem:
            sys.stderr.write(f"resume-block failed: {problem}\n")
            return caddis_exit.BLOCKED
    try:
        text, digest = caddis_workstreams.read_relay(root, args.name)
        if digest is None:
            raise ResumeError(f"relay {args.name!r} not found")
        prompt = "" if args.coordinator else resume_prompt(text)
        if not args.coordinator:
            problem = capture_problem(text)
            if problem:
                raise ResumeError(problem)
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"resume-block failed: {exc}\n")
        return caddis_exit.BLOCKED
    session, known = session_name(args.session_id, root)
    if args.coordinator:
        print(render_coordinator_resume(session, args.session_id, args.name), end="")
        return caddis_exit.CLEAN
    role = args.role or (role_of(session) if known else args.name)
    if not _SAFE_NAME.match(role):  # the role goes unquoted into the start line
        sys.stderr.write(f"resume-block failed: bad role {role!r}\n")
        return caddis_exit.BLOCKED
    agent = getattr(args, "agent", None) or detect_agent()
    print(render_resume(session, args.session_id, args.name, prompt, role, datetime.now(),
                        args.new_name, root.name, root, rename=args.new_name, agent=agent), end="")
    return caddis_exit.CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="caddis_fleet.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("whoami", help="record this session's name, repo root and branch")
    p.add_argument("--session-id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--root", default=".", type=Path)
    p = sub.add_parser("peers", help="the other live local sessions in this repo: <name> TAB <session id> TAB <age s>")
    p.add_argument("--session-id", required=True, help="this session's id (never listed)")
    p.add_argument("--root", default=".", type=Path)
    p = sub.add_parser("resume-block", help="print the session name and the relay's resume prompt (last step of handoff)")
    p.add_argument("--name", required=True, help="the relay's workstream name")
    p.add_argument("--session-id", required=True)
    p.add_argument("--root", default=".", type=Path)
    p.add_argument("--role", help="role for the new session's name and its SESSION_DEFAULTS model and effort")
    p.add_argument("--coordinator", action="store_true",
                   help="this session holds the repo's coordinator lock: print the three restart lines, no prompt")
    p.add_argument("--new-name", action="store_true",
                   help="name the new terminal <role>-<MMDD>-<HH> and add the whoami + announce sentence")
    p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None,
                   help="target agent for the start line (default: auto-detected from environment)")
    p = sub.add_parser("capture-check", help="check the relay's capture decision (## Learnings captured)")
    p.add_argument("--relay-file", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "resume-block" and args.coordinator and args.role:
        parser.error("resume-block: --role cannot go with --coordinator (the coordinator keeps its name)")
    if args.cmd == "resume-block" and args.coordinator and args.new_name:
        parser.error("resume-block: --new-name cannot go with --coordinator (the coordinator keeps its name)")

    if args.cmd == "resume-block":
        return _resume_block_cli(args)
    if args.cmd == "capture-check":
        try:
            text = args.relay_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            sys.stderr.write(f"cannot read {args.relay_file}: {exc}\n")
            return caddis_exit.NOT_RUN
        problem = capture_problem(text)
        if problem:
            print(f"CAPTURE: refused: {problem}")
            return caddis_exit.BLOCKED
        print(f"CAPTURE: {capture_summary(text)}")
        return caddis_exit.CLEAN
    if args.cmd == "peers":
        for peer_name, sid, age in live_peers(args.session_id, args.root.resolve()):
            print(f"{peer_name}\t{sid}\t{age}")
        return caddis_exit.CLEAN
    try:
        out = whoami(args.session_id, args.name, args.root.resolve())
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"whoami failed: {exc}\n")
        return caddis_exit.NOT_RUN
    print(f"[FLEET] {args.name} -> {out}")
    return caddis_exit.CLEAN


if __name__ == "__main__":
    _reconfig = getattr(sys.stdout, "reconfigure", None)
    if _reconfig:
        try:
            _reconfig(encoding="utf-8")
        except Exception:
            pass
    sys.exit(main())
