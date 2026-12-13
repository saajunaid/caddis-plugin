"""Fleet handoff rules: session names, acks, the roster and the restart sheet.

Plan: .caddis/plans/fleet-handoff.md (Phase 4). `/caddis:fleet-close` and `/caddis:fleet-open` only call
this script, so every fleet rule lives here and has a test.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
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

ACK_FIELDS = ("name", "role", "machine", "folder", "relay", "tasks", "mode", "owns-watchers", "worktrees")
NO_ACK = "no ack"
NO_NEW_SESSION = ("keeps-running", "nothing", NO_ACK)
# Preferred inline-table form (`fleet-close.md` names it); `_split_prompt` reads any Status/Subject table.
TASKS_HEADER = "| Old # | Status | Subject |"

_STAMP = re.compile(r"-\d{4}-\d{2}$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_ACK_LINE = re.compile(r"^\s*FLEET-ACK\s+(.*)$", re.MULTILINE)
_PAIR = re.compile(r"([a-z][a-z-]*)=(.*?)(?=\s+[a-z][a-z-]*=|\s*$)")
_SHARED_MARKER = re.compile(r"^Shared checkout:\s*yes\b", re.IGNORECASE | re.MULTILINE)
_UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
_CLOSED_TASK_STATUSES = ("completed", "done", "deleted")


class AckError(ValueError):
    """An ack that cannot be used; the message names the missing or bad field."""


@dataclass
class Ack:
    name: str
    role: str
    machine: str
    folder: str
    relay: str
    tasks: str
    mode: str
    owns_watchers: bool
    worktrees: str
    prompt: str = ""
    tasks_inline: str = ""


# ---- names ------------------------------------------------------------------------------------

def role_of(name: str) -> str:
    """The name without a trailing `-MMDD-HH`; a name without it is its own role."""
    return _STAMP.sub("", name)


def new_name(role: str, now: datetime) -> str:
    return f"{role}-{now:%m%d}-{now:%H}"


def newest(role: str, names: list[str]) -> str | None:
    """The name of `role` with the largest `MMDD-HH`; a bare `role` ranks lowest.

    Across a year end (`1231-23` vs `0101-00`) this compares wrong; accepted, the roster holds the
    true name.
    """
    pattern = re.compile(r"^" + re.escape(role) + r"-(\d{4}-\d{2})$")
    best: tuple[str, str] | None = None
    for name in names:
        name = name.strip()
        if name == role:
            key = ""
        else:
            m = pattern.match(name)
            if not m:
                continue
            key = m.group(1)
        if best is None or key > best[0]:
            best = (key, name)
    return best[1] if best else None


# ---- acks -------------------------------------------------------------------------------------

def _table_cells(line: str) -> list[str] | None:
    row = line.strip()
    if not (row.startswith("|") and row.endswith("|") and len(row) >= 2):
        return None
    return [c.strip() for c in _UNESCAPED_PIPE.split(row[1:-1])]


def _split_prompt(body: str) -> tuple[str, str]:
    """Pull an inline tasks table (remote sessions) out of the resume prompt."""
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if i > 0 and lines[i - 1].strip().startswith("|"):
            continue
        cells = _table_cells(line)
        if cells is None or all(set(c) <= {"-", ":", " "} for c in cells):
            continue
        lower = [c.lower() for c in cells]
        if "status" in lower and "subject" in lower:
            status_col = lower.index("status")
            end = i + 1
            while end < len(lines) and lines[end].strip().startswith("|"):
                end += 1
            kept = [lines[i]]
            has_open = False
            for raw in lines[i + 1:end]:
                stripped = raw.strip()
                inner = stripped[1:-1] if stripped.endswith("|") else stripped[1:]
                row_cells = [c.strip() for c in _UNESCAPED_PIPE.split(inner)]
                if all(set(c) <= {"-", ":", " "} for c in row_cells):
                    kept.append(raw)
                    continue
                status = row_cells[status_col].lower() if status_col < len(row_cells) else ""
                if status not in _CLOSED_TASK_STATUSES:
                    kept.append(raw)
                    has_open = True
            table = "\n".join(kept) if has_open else ""
            prompt = "\n".join(lines[:i] + lines[end:])
            return prompt.strip(), table
    return body.strip(), ""


def parse_ack(text: str) -> Ack:
    """Read a `FLEET-ACK` block and the resume prompt after it (all text after the fenced block)."""
    m = _ACK_LINE.search(text)
    if not m:
        raise AckError("no FLEET-ACK line")
    fields = {k: v.strip() for k, v in _PAIR.findall(m.group(1))}
    for key in ACK_FIELDS:
        if not fields.get(key):
            raise AckError(f"missing field: {key}")
    mode = fields["mode"]
    if mode not in ("new", "keeps-running", "nothing") and not re.fullmatch(r"restore-on:\S+", mode):
        raise AckError(f"bad field: mode={mode} (new, keeps-running, restore-on:<machine> or nothing)")
    watchers = fields["owns-watchers"].lower()
    if watchers not in ("yes", "no"):
        raise AckError(f"bad field: owns-watchers={fields['owns-watchers']} (yes or no)")
    if not _SAFE_NAME.match(fields["name"]):
        raise AckError(f"bad field: name={fields['name']}")
    rest = text[m.end():]
    fence = rest.find("```")
    body = rest
    if fence >= 0:  # skip the closing fence line of the FLEET-ACK block
        after = rest[fence:]
        body = after.split("\n", 1)[1] if "\n" in after else ""
    prompt, inline = _split_prompt(body)
    if caddis_run.VERSIONED_PATH.search(prompt):
        raise AckError(f"the resume prompt: {caddis_run.VERSIONED_PATH_HELP}")
    return Ack(
        name=fields["name"], role=fields["role"], machine=fields["machine"], folder=fields["folder"],
        relay=fields["relay"], tasks=fields["tasks"], mode=mode, owns_watchers=watchers == "yes",
        worktrees=fields["worktrees"], prompt=prompt, tasks_inline=inline,
    )


def no_ack(name: str) -> Ack:
    """A roster row for a session that never acked."""
    return Ack(name=name, role=role_of(name), machine="-", folder="-", relay="-", tasks="-", mode=NO_ACK,
               owns_watchers=False, worktrees="-")


# ---- order, roster, sheet ---------------------------------------------------------------------

def _norm_folder(folder: str) -> str:
    return folder.replace("\\", "/").rstrip("/").lower()


def _group(ack: Ack, coord_folder: str | None) -> int:
    """1 owns watchers; 2 coordinator's repo; 3 other repos; 4 restore-on; 5 no new session.

    A session that needs no new session is group 5 even when it owns watchers: its watchers keep running.
    """
    if ack.mode in NO_NEW_SESSION:
        return 5
    if ack.owns_watchers:
        return 1
    if ack.mode.startswith("restore-on:"):
        return 4
    if coord_folder is not None and _norm_folder(ack.folder) == coord_folder:
        return 2
    return 3


def order(acks: list[Ack], coordinator: str) -> list[Ack]:
    coord = next((a for a in acks if a.name == coordinator), None)
    coord_folder = _norm_folder(coord.folder) if coord else None
    return sorted(acks, key=lambda a: (_group(a, coord_folder), a.name != coordinator, a.name))


def _cell(value: str) -> str:
    return value.replace("|", "\\|")


def render_roster(acks: list[Ack], coordinator: str) -> str:
    lines = [
        f"# Fleet roster (coordinator {coordinator})",
        "",
        "| Role | Current name | Machine | Folder | Relay | Tasks file | Mode | Worktrees |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in order(acks, coordinator):
        cells = (a.role, a.name, a.machine, a.folder, a.relay, a.tasks, a.mode, a.worktrees)
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"


def _fenced(text: str, lang: str = "text") -> str:
    longest = max((len(r) for r in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def start_line(ack: Ack, stamp: datetime) -> str:
    """The one line the owner pastes into a new terminal (works in PowerShell and bash): go to the row's folder, start
    claude named for the role at the sheet's hour, with `/caddis:fleet-open <role>` as the first prompt.

    No permission or Remote Control flags: every start reads `defaultMode` and `remoteControlAtStartup` from the
    owner's settings (owner, 16 Oct). caddis starts no process; the owner does (`claude --bg` decided against).
    `--model` and `--effort` come from `caddis_routing.session_start` (the role's SESSION_DEFAULTS row)."""
    return (f'cd "{ack.folder}"; claude {_model_flags(ack.role)} --name {new_name(ack.role, stamp)} '
            f'"/caddis:fleet-open {ack.role}"')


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
    """Detect the active agent (`claude`, `agy`, or `codex`) from environment markers.

    Explicit `CADDIS_AGENT` wins; then active-session markers for agy, codex, and claude;
    default is `claude` when no marker is set.
    """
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


def render_sheet(acks: list[Ack], coordinator: str, stamp: datetime) -> str:
    ordered = order(acks, coordinator)
    coord = next((a for a in acks if a.name == coordinator), None)
    coord_folder = _norm_folder(coord.folder) if coord else None
    lines = [
        f"# Restart sheet (coordinator {coordinator}, {stamp:%Y-%m-%d %H:%M})",
        "",
        "| Order | Role | Start claude in | Start line |",
        "|---|---|---|---|",
    ]
    for i, a in enumerate(ordered, 1):
        where = a.folder if not a.mode.startswith("restore-on:") else f"{a.mode[len('restore-on:'):]}: {a.folder}"
        first = "no new session" if _group(a, coord_folder) == 5 else f"`{start_line(a, stamp)}`"
        lines.append(f"| {i} | {_cell(a.role)} | {_cell(where)} | {first} |")
    for i, a in enumerate(ordered, 1):
        lines += ["", f"### {i}. {a.role}", ""]
        if a.mode == NO_ACK:
            lines.append(f"No ack from {a.name}: run `/caddis:handoff` in that session by hand.")
            continue
        if _group(a, coord_folder) == 5:
            lines.append(f"Mode `{a.mode}`: no new session.")
            lines.append("")
        lines.append(_fenced(a.prompt))
        if a.tasks_inline:
            lines += ["", "Tasks (inline, remote session):", "", a.tasks_inline]
    return "\n".join(lines) + "\n"


# ---- check ------------------------------------------------------------------------------------

def _roster_rows(roster_text: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for line in roster_text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]
        if header is None:
            header = cells
            continue
        if all(set(c) <= {"-"} for c in cells):
            continue
        rows.append(dict(zip(header, cells)))
    return rows


def _sheet_prompts(sheet_text: str) -> dict[str, str]:
    """Role -> the text of the first fenced block in its `### <n>. <role>` section."""
    prompts: dict[str, str] = {}
    sections = re.split(r"^### \d+\. ", sheet_text, flags=re.MULTILINE)[1:]
    for section in sections:
        role, _, body = section.partition("\n")
        m = re.search(r"^(`{3,})[^\n]*\n(.*?)\n\1\s*$", body, re.MULTILINE | re.DOTALL)
        prompts[role.strip()] = m.group(2).strip() if m else ""
    return prompts


def _is_shared(folder: str, folder_counts: dict[str, int]) -> bool:
    """Shared when the folder's AGENTS.md says so, or two sessions that restart both work in it."""
    if folder_counts.get(_norm_folder(folder), 0) > 1:
        return True
    try:
        return bool(_SHARED_MARKER.search((Path(folder) / "AGENTS.md").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return False


def check_sheet(sheet_text: str, roster_text: str) -> list[str]:
    rows = [r for r in _roster_rows(roster_text)
            if r.get("Mode") == "new" or r.get("Mode", "").startswith("restore-on:")]
    prompts = _sheet_prompts(sheet_text)
    counts: dict[str, int] = {}
    for r in rows:
        key = _norm_folder(r.get("Folder", ""))
        counts[key] = counts.get(key, 0) + 1
    errors: list[str] = []
    for r in rows:
        role = r.get("Role", "")
        prompt = prompts.get(role, "")
        if not prompt:
            errors.append(f"{role}: no resume prompt on the sheet")
            continue
        tasks = r.get("Tasks file", "none")
        if tasks not in ("none", "-", "") and tasks not in prompt:
            errors.append(f"{role}: the resume prompt does not load {tasks}")
        if "is now" not in prompt:
            errors.append(f"{role}: the resume prompt does not greet peers with `is now`")
        if caddis_run.VERSIONED_PATH.search(prompt):
            errors.append(f"{role}: the resume prompt {caddis_run.VERSIONED_PATH_HELP}")
        if _is_shared(r.get("Folder", ""), counts) and "origin/main" not in prompt:
            errors.append(f"{role}: shared checkout, but the resume prompt does not say origin/main")
    return errors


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
    for cmd in (["symbolic-ref", "--short", "-q", "HEAD"], ["rev-parse", "--short", "HEAD"]):  # branch, else detached
        proc = subprocess.run(["git", "-C", str(root), *cmd], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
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
    """`root` plus every worktree of its repo: a session in a linked worktree writes its state there, not in the main
    checkout, so a repo-wide scan reads each one. Not a git repo (or no git): just `root`."""
    roots = [root]
    proc = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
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
    """[(name, session id, seconds since its state file was written)] for the OTHER live local sessions in this repo
    (the checkout and its worktrees), freshest first. The name is `-` when that session never ran `whoami`.

    Live: a `<sid>.md` state file written within PEER_FRESH_S, with no newer `<sid>.ended` marker (a resumed session
    rewrites its state, which is newer than the marker). A cloud or offline session writes no state here.
    """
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


# ---- resume block -----------------------------------------------------------------------------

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
            break  # the closing fence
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
    """The text on one line, with no `'` and no `"`: a `'` would end a single-quoted word in bash and a `"` is dropped
    by Windows PowerShell 5.1, so both become typographic."""
    return " ".join(text.split()).replace("'", "’").replace('"', "”")


def shell_arg(text: str) -> str:
    """One word that PowerShell and bash read the same: one line, inside single quotes (no expansion in either)."""
    return "'" + one_line(text) + "'"


ANNOUNCE_ID = "<your session id>"


def announce_text(name: str, folder: str) -> str:
    """The sentence the start line adds, so the resumed session names itself and tells its live peers once.

    A new session cannot expand `${CLAUDE_PLUGIN_ROOT}`, and an expanded path holds the plugin version, which is gone
    after an update. So the command is the stable launcher (`caddis_run.py`, never a versioned path). It holds no
    double quote (`shell_arg` turns each into a typographic one), so the launcher path is NOT quoted here: a home
    folder with a space needs the quotes, which the owner's machine does not have. A peer without a name (`-`) is
    not messaged."""
    py = f"python {caddis_run.launcher_path().as_posix()} caddis_fleet.py"
    return (f"Then announce yourself once. Run `{py} whoami --session-id {ANNOUNCE_ID} --name {name} --root .` and "
            f"`{py} peers --session-id {ANNOUNCE_ID} --root .` (your session id is printed at session start). "
            f"Send each peer that has a name (not `-`) one SendMessage: "
            f"`{name} started in {folder}: <next action>. No reply needed.` Send nothing else, and do not answer "
            f"a reply. If the script is missing or lists no peer, skip this.")


RESUME_PROMPT_LABEL = "After /clear in this window, paste this:"
RESUME_LINE_LABEL = "In a new terminal, paste this:"


def render_resume(session: str, session_id: str, workstream: str, prompt: str, role: str, stamp: datetime,
                  fleet_mode: bool = False, announce: bool = False, folder: str = "",
                  root: Path | None = None, rename: bool = False, agent: str = "claude") -> str:
    """The last output of `/caddis:handoff`. In a fleet close the restart sheet holds the only start line, so the
    block keeps the relay's own prompt and says so.

    Otherwise it ends with two labelled copy blocks. The model re-types this output in a Markdown reply, so colour
    cannot reach the owner; a label and a fence can (owner, 5 Nov). Block 1 is the prompt on one line, to paste after
    `/clear` in the same window (the default block keeps the window's name). Block 2 is the full start line, to paste
    in a new terminal, named with `workstream` by default. `rename` and `announce` restore the stamped
    `<role>-<MMDD>-<HH>` name and the whoami + announce sentence in both blocks.
    With `root`, block 2 first changes to the repo, because the relay's paths are repo-relative. `;`, as in the
    restart sheet: Windows PowerShell 5.1 has no `&&`."""
    repo = f"Repo: {root.as_posix()}\n" if root is not None else ""
    cd = f'cd "{root.as_posix()}"; ' if root is not None else ""
    head = f"{_agent_model_line(role, agent)}=== RESUME ===\nSession: {session} ({session_id})\nWorkstream: {workstream}\n{repo}"
    if fleet_mode:
        return f"{head}{_fenced(prompt)}\nStart line: from the restart sheet\n"
    name = new_name(role, stamp) if rename else workstream
    if announce:
        prompt = f"{prompt}\n{announce_text(name, folder)}"
    full = _agent_start_command(role, name, prompt, cd, agent)
    return (f"{head}{RESUME_PROMPT_LABEL}\n{_fenced(one_line(prompt))}\n"
            f"{RESUME_LINE_LABEL}\n{_fenced(full, 'bash')}\n")


def render_coordinator_resume(session: str, session_id: str, workstream: str) -> str:
    """The resume block for the repo's coordinator: three lines to type, no prompt and no start line.

    `/caddis:coordinate start` reads the coordinator's relay and tasks itself, so a pasted prompt would only race it."""
    return (f"{model_line('coordinator')}=== RESUME ===\nSession: {session} ({session_id})\nWorkstream: {workstream}\n"
            "This session is the repo's coordinator. To resume, type these three lines in this window, one at a time:\n"
            "/clear\n/rename coordinator\n/caddis:coordinate start\n"
            f"Do not paste a resume prompt; /caddis:coordinate start reads .caddis/relay/{workstream}.md "
            "and its tasks itself.\n")


# ---- CLI --------------------------------------------------------------------------------------

def _load_acks(fleet_dir: Path) -> list[Ack]:
    acks_dir = fleet_dir / "acks"
    if not acks_dir.is_dir():
        return []
    return [parse_ack(p.read_text(encoding="utf-8")) for p in sorted(acks_dir.glob("*.md"))]


def _coordinator_relay_problem(root: Path, name: str) -> str | None:
    """None when `<root>/.caddis/coordinator.md` loads and its `relay` is `name`, else one line that says why not.

    The coordinator block says `/caddis:coordinate start` reads `.caddis/relay/<name>.md` itself; start reads the
    config's `relay`, so the block is true only when the two are the same name."""
    try:
        import caddis_coordinate
    except ModuleNotFoundError as exc:
        if exc.name != "caddis_coordinate":
            raise
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import caddis_coordinate
    try:
        relay = caddis_coordinate.load_config(root).get("relay")
    except (OSError, ValueError) as exc:  # FileNotFoundError is an OSError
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
    except (ValueError, OSError) as exc:  # ResumeError is a ValueError; a bad relay name is one too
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
    print(render_resume(session, args.session_id, args.name, prompt, role, datetime.now(), args.fleet,
                        args.new_name, root.name, root, rename=args.new_name, agent=agent), end="")
    return caddis_exit.CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="caddis_fleet.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("role-of", help="the role of a session name")
    p.add_argument("name")
    p = sub.add_parser("new-name", help="<role>-<MMDD>-<HH> for now, local time")
    p.add_argument("role")
    p = sub.add_parser("newest", help="the newest name of a role")
    p.add_argument("role")
    p.add_argument("--names-file", required=True, type=Path, help="one session name per line")
    ack_p = sub.add_parser("ack", help="acks from closing sessions")
    ack_sub = ack_p.add_subparsers(dest="ack_cmd", required=True)
    p = ack_sub.add_parser("add", help="validate an ack and save it as acks/<name>.md")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--text-file", required=True, type=Path)
    p = sub.add_parser("write", help="write roster.md and restart-sheet.md, print the sheet")
    p.add_argument("--dir", required=True, type=Path)
    p.add_argument("--coordinator", required=True)
    p.add_argument("--no-ack", action="append", default=[], metavar="NAME",
                   help="a session that never acked (repeatable)")
    p = sub.add_parser("check", help="check the restart sheet against the roster")
    p.add_argument("--dir", required=True, type=Path)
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
    p.add_argument("--role", help="role for the new session's name and its SESSION_DEFAULTS model and effort, e.g. "
                   "plan-writer for plan or design work (default: the session name's role, else the relay name; "
                   "a role with no Claude row starts as the orchestrator)")
    p.add_argument("--fleet", action="store_true", help="fleet close: print no start line (the restart sheet has it)")
    p.add_argument("--coordinator", action="store_true",
                   help="this session holds the repo's coordinator lock: print the three restart lines, no prompt")
    p.add_argument("--new-name", action="store_true",
                   help="the owner asked for a new session name: name the new terminal <role>-<MMDD>-<HH> and add "
                   "the whoami + announce sentence to both blocks (default: the plain workstream name, no announce)")
    p.add_argument("--agent", choices=SUPPORTED_AGENTS, default=None,
                   help="target agent for the start line (default: auto-detected from environment)")
    p = sub.add_parser("capture-check", help="check the relay's capture decision (## Learnings captured)")
    p.add_argument("--relay-file", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "resume-block" and args.coordinator and args.role:
        parser.error("resume-block: --role cannot go with --coordinator (the coordinator keeps its name)")
    if args.cmd == "resume-block" and args.coordinator and args.new_name:
        parser.error("resume-block: --new-name cannot go with --coordinator (the coordinator keeps its name)")

    if args.cmd == "role-of":
        print(role_of(args.name))
        return caddis_exit.CLEAN
    if args.cmd == "new-name":
        print(new_name(args.role, datetime.now()))
        return caddis_exit.CLEAN
    if args.cmd == "newest":
        try:
            names = args.names_file.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            sys.stderr.write(f"cannot read {args.names_file}: {exc}\n")
            return caddis_exit.NOT_RUN
        found = newest(args.role, names)
        if found is None:
            return caddis_exit.BLOCKED
        print(found)
        return caddis_exit.CLEAN
    if args.cmd == "ack":
        try:
            text = args.text_file.read_text(encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"cannot read {args.text_file}: {exc}\n")
            return caddis_exit.NOT_RUN
        try:
            ack = parse_ack(text)
        except AckError as exc:
            print(f"[FLEET] bad ack: {exc}")
            return caddis_exit.BLOCKED
        out = args.dir / "acks" / f"{ack.name}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[FLEET] ack saved: {ack.name} ({ack.mode}) -> {out}")
        return caddis_exit.CLEAN
    if args.cmd == "write":
        try:
            acks = _load_acks(args.dir)
        except AckError as exc:
            print(f"[FLEET] bad saved ack: {exc}")
            return caddis_exit.BLOCKED
        known = {a.name for a in acks}
        acks += [no_ack(n) for n in args.no_ack if n not in known]
        if not acks:
            print(f"[FLEET] no acks in {args.dir / 'acks'}")
            return caddis_exit.NOT_RUN
        sheet = render_sheet(acks, args.coordinator, datetime.now())
        args.dir.mkdir(parents=True, exist_ok=True)
        (args.dir / "roster.md").write_text(render_roster(acks, args.coordinator), encoding="utf-8")
        (args.dir / "restart-sheet.md").write_text(sheet, encoding="utf-8")
        print(sheet, end="")
        return caddis_exit.CLEAN
    if args.cmd == "check":
        try:
            sheet = (args.dir / "restart-sheet.md").read_text(encoding="utf-8")
            roster = (args.dir / "roster.md").read_text(encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"cannot read the fleet files in {args.dir}: {exc}\n")
            return caddis_exit.NOT_RUN
        errors = check_sheet(sheet, roster)
        for error in errors:
            print(error)
        if errors:
            return caddis_exit.BLOCKED
        print("[FLEET] sheet ok")
        return caddis_exit.CLEAN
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
            print(f"{peer_name}	{sid}	{age}")
        return caddis_exit.CLEAN
    # whoami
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
