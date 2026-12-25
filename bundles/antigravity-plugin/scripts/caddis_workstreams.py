"""Local, independent workstream relays with compare-and-swap writes."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

try:
    from caddis_file_lock import atomic_write, locked_path
    from caddis_frontmatter import parse, split_document
except ModuleNotFoundError as exc:
    if exc.name not in {"caddis_file_lock", "caddis_frontmatter"}:
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-harness" / "scripts"))
    from caddis_file_lock import atomic_write, locked_path
    from caddis_frontmatter import parse, split_document


_NAME = re.compile(r"(?:[a-z0-9][a-z0-9_-]{0,99}|branch(?:\.[a-z0-9_-]+)+(?:\+[0-9a-f]{12})?)\Z")
_CLEAN_BRANCH = re.compile(r"[a-z0-9_-]+(?:/[a-z0-9_-]+)*\Z")
_PLAIN_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}\Z")
_BAD_REF = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")
_NEXT = re.compile(r"^## Next step[^\n]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_MAX_INDEX = 800
_INDEX_MARKER = "<!-- caddis-workstream-index-v1 -->\n"
# `generated.by` of a relay that migrate-legacy writes.
_MIGRATED_BY = "caddis_workstreams.py migrate-legacy"
# The relay size budget in scripts/caddis_budget.py (`.caddis/relay/*.md`, chars).
_RELAY_BUDGET_CHARS = 4000


@dataclass(frozen=True)
class WriteResult:
    status: str
    content_hash: str | None
    diff: str = ""


def _name(value: str) -> str:
    if (not isinstance(value, str) or not _NAME.fullmatch(value)
            or value.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}):
        raise ValueError("workstream name must be a safe flat name")
    return value


def is_plain_name(value: object) -> bool:
    """True for a plain workstream name as typed (no lower-casing, no `branch.` namespace), e.g. `coordinator`."""
    try:
        _name(value)  # type: ignore[arg-type]
    except ValueError:
        return False
    return bool(_PLAIN_NAME.fullmatch(value))  # type: ignore[arg-type]


def _plain_name(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("plan or suggestion must be text")
    name = _name(value.lower())
    if not _PLAIN_NAME.fullmatch(name):
        raise ValueError("plan or suggestion may not use the branch namespace")
    return name


def _artifact(root: Path) -> Path:
    project = Path(root).resolve()
    artifact = Path(root) / ".caddis"
    # Only an existing .caddis can point elsewhere; resolving one that does not exist yet raced a concurrent writer
    # creating it (see caddis_todo._path, 20 Oct 2026).
    if artifact.is_symlink() or (artifact.exists() and not artifact.resolve().is_relative_to(project)):
        raise ValueError("artifact root escapes project")
    return artifact


def _git_dirs(path: Path | str) -> tuple[Path, Path, Path] | None:
    """(checkout, its git dir, the git common dir) for `path`, read from the files, so a hook starts no process."""
    start = Path(path).resolve()
    for folder in (start, *start.parents):
        dot = folder / ".git"
        if dot.is_dir():
            return folder, dot, dot
        if dot.is_file():  # a linked worktree or a submodule: "gitdir: <path>"; only a worktree has `commondir`
            git_dir = (folder / _read(dot).partition("gitdir:")[2].strip()).resolve()
            return folder, git_dir, (git_dir / (_read(git_dir / "commondir") or ".")).resolve()
    return None


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def shared_root(path: Path | str) -> Path | None:
    """The main checkout of the repo that holds `path`, also from a worktree: the parent of the git common dir.
    Notes and live files are read and written there. None outside a repo."""
    dirs = _git_dirs(path)
    return None if dirs is None else dirs[2].parent if dirs[2].name == ".git" else dirs[0]


def checkout_facts(path: Path | str) -> dict:
    """The checkout that holds `path`: worktree, branch (None when detached), head and default_branch."""
    checkout, git_dir, common = _git_dirs(path) or (Path(path), Path(path), Path(path))
    head = _read(git_dir / "HEAD")
    ref = head.partition("ref: ")[2]
    if ref:
        packed = (line.split()[0] for line in _read(common / "packed-refs").splitlines() if line.endswith(" " + ref))
        head = _read(common / ref) or next(packed, "")
    default = _read(common / "refs" / "remotes" / "origin" / "HEAD").partition("refs/remotes/origin/")[2]
    return {"worktree": str(checkout), "branch": ref.removeprefix("refs/heads/") or None, "head": head or None,
            "default_branch": default or "main"}


def _notes(root: Path) -> Path:
    """The `.caddis` folder that holds the relays: the one of the main checkout."""
    return _artifact(shared_root(root) or Path(root))


def _branch(value: str) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 100 or value.startswith("-"):
        raise ValueError("invalid branch name")
    if (_BAD_REF.search(value) or value == "@" or "@{" in value or ".." in value
            or "//" in value or value.startswith("/") or value.endswith(("/", "."))
            or any(part.startswith(".") or part.endswith((".", ".lock")) for part in value.split("/"))):
        raise ValueError("invalid Git branch name")
    return value


def resolve_workstream(
    plan_slug: str | None, branch: str | None, default_branch: str | None,
    suggested_name: str | None,
) -> str | None:
    """Select the explicit plan, branch, or accepted suggestion, in that order.

    Branch names stay readable for ``/catchup <name>``: ``feat/x`` becomes
    ``branch.feat.x``. A branch with any other character (upper case, dots) is
    slugged and gets ``+`` and 12 hex digits of its SHA-256. A slugged name never
    equals a clean one (clean names contain no ``+``); two slugged names collide
    only if their 48-bit digests do. A branch can never collide
    with a plan/suggested name because those cannot contain the reserved ``.``.
    """
    if plan_slug:
        return _plain_name(plan_slug)
    if branch:
        _branch(branch)
        if default_branch is not None:
            _branch(default_branch)
        if branch != default_branch:
            return _branch_name(branch)
    return _plain_name(suggested_name) if suggested_name else None


def _branch_name(branch: str) -> str:
    if _CLEAN_BRANCH.fullmatch(branch):
        return _name("branch." + branch.replace("/", "."))
    parts = (re.sub(r"[^a-z0-9_-]+", "-", part.lower()).strip("-") or "x" for part in branch.split("/"))
    digest = hashlib.sha256(branch.encode("utf-8")).hexdigest()[:12]
    return _name("branch." + ".".join(parts) + "+" + digest)


def _path(root: Path, name: str) -> tuple[Path, Path]:
    artifact = _notes(root)
    return artifact, artifact / "relay" / (_name(name) + ".md")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_relay(root: Path, name: str) -> tuple[str, str | None]:
    artifact, path = _path(root, name)
    # Only a relay that EXISTS can point elsewhere; resolving one that does not exist yet raced a concurrent writer
    # creating its folder (see caddis_todo._path, #103).
    if path.is_symlink() or (path.exists() and not path.resolve().is_relative_to(artifact.resolve())):
        raise ValueError("relay path escapes artifact root")
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return "", None
    return text, _hash(text)


def _validate_relay(name: str, text: str) -> None:
    if not isinstance(text, str) or not text.startswith("---\n"):
        raise ValueError("relay requires frontmatter")
    if split_document(text)[1] == text:  # no closing "---" line
        raise ValueError("relay requires complete frontmatter")
    metadata = parse(text)
    if metadata.get("type") != "relay" or metadata.get("workstream") != name:
        raise ValueError("relay type/workstream mismatch")
    for field in ("branch", "session_id"):
        if not isinstance(metadata.get(field), str) or not metadata[field]:
            raise ValueError(f"relay requires {field}")
    # A branch-only workstream has no plan: the key must exist, but may be empty or "none".
    # The shared reader turns an empty "plan:" into {}.
    plan = metadata.get("plan")
    if not (isinstance(plan, str) or plan == {}):
        raise ValueError("relay requires plan (empty when no plan)")
    generated = metadata.get("generated")
    if not isinstance(generated, dict) or not isinstance(generated.get("at"), str) or not generated["at"]:
        raise ValueError("relay requires generated.at")
    try:
        datetime.fromisoformat(generated["at"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("relay requires ISO generated.at") from exc


def find_note(root: Path | str, session_id: str = "") -> tuple[str, str | None]:
    """(path, workstream) of the note that a new session in `root` reads: the one of this session id, else the only
    one of a branch that is not a default branch, else the index with None (its path may not exist)."""
    root, folder = Path(root), _notes(Path(root))
    notes = []
    for path in sorted((folder / "relay").glob("*.md")):
        try:
            notes.append((str(path), path.stem, parse(path.read_text(encoding="utf-8", errors="ignore"))))
        except (OSError, ValueError):
            continue
    for path, stem, meta in notes:
        if session_id and str(meta.get("session_id") or "") == session_id:
            return path, meta.get("workstream") or stem
    branch, legacy = checkout_facts(root)["branch"], []
    if branch not in ("main", "master", "trunk", "develop", None):
        slug = re.sub(r"[^\w.-]", "-", branch)
        found = [(path, meta.get("workstream") or stem) for path, stem, meta in notes
                 if {branch, slug} & {str(meta.get("branch")), str(meta.get("workstream")), stem}]
        if len(found) == 1:
            return found[0]
        legacy = [root / ".claude" / "relay" / f"{slug}.md"]
    index = folder / "relay.md"  # then the places from before the workstream notes
    return str(next((p for p in (index, *legacy, root / "relay.md") if p.is_file()), index)), None


def write_relay(root: Path, name: str, text: str, expected_hash: str | None) -> WriteResult:
    """Return an explicit blocked result on conflict; never overwrite that file."""
    artifact, path = _path(root, name)
    _validate_relay(name, text)
    if expected_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise ValueError("expected_hash must be a SHA-256 hex digest or None")
    with locked_path(path, root=artifact):
        try:
            current, actual_hash = read_relay(root, name)
        except (UnicodeDecodeError, IsADirectoryError, PermissionError):
            # Unreadable existing relay: never overwrite what we cannot show the caller.
            return WriteResult("blocked", None, "Existing relay is unreadable; it was left untouched.")
        if actual_hash != expected_hash:
            diff = "".join(difflib.unified_diff(
                current.splitlines(keepends=True), text.splitlines(keepends=True),
                fromfile="current relay", tofile="caller relay",
            ))
            if not diff:
                diff = "Content is identical, but the expected version does not match."
            return WriteResult("blocked", actual_hash, diff)
        atomic_write(path, text, root=artifact)
        return WriteResult("written", _hash(text))


def _free_backup(path: Path) -> Path:
    """``path`` if unused, else the first free ``<stem>.<n><suffix>``: a backup never overwrites one."""
    if not os.path.lexists(path):
        return path
    for n in range(1, 1000):
        candidate = path.with_name(f"{path.stem}.{n}{path.suffix}")
        if not os.path.lexists(candidate):
            return candidate
    raise ValueError(f"too many backups next to {path.name}")


def _over_budget(name: str, text: str) -> str | None:
    """The refusal message when ``text`` is over the relay size budget; None when it fits.

    ``.caddis/relay/`` is git-ignored, so git keeps no history of an old relay: the message says to back up first."""
    if len(text) <= _RELAY_BUDGET_CHARS:
        return None
    return (f"relay rejected: {len(text)} chars is over the {_RELAY_BUDGET_CHARS}-char relay budget. "
            f"Rewrite it to the current state only. Back up the old text first (copy .caddis/relay/{name}.md to "
            f".caddis/relay/{name}.md.bak): .caddis/relay/ is git-ignored, so git keeps no history.")


# ── an open item must not vanish from a rewritten relay ──────────────────────────────────────────
# A relay is rewritten from scratch at every handoff, and git keeps no history of it. Across 14
# rewrites of one relay, 15 owner-wait items vanished with no sign they were done, parked or moved
# (2 Dec 2026). `put` now compares the stored relay with the new one.

_SECTION = re.compile(r"^## ([^\n]*)\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
# What names an item without ambiguity: a PR or issue number, an Orca bot or a .caddis path. A backticked
# word is NOT an anchor: `pytest` or `session` also appears in unrelated lines.
_ANCHOR = re.compile(r"#\d+\b|\bbot:[a-z][\w-]*|\.caddis/[\w./-]+", re.IGNORECASE)
# Words split on - and _ so a parking-lot slug (`kit-b-clamp-text`) shares words with the item it holds.
_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset("that this with from have been will into still needs need then than also when what "
                  "which there their they them your must should would could about after before "
                  "the and for are not but you its was has had can may our out via per "
                  "owner decision wait waiting open".split())
_NO_ITEM = frozenset({"none", "n/a", "na", "nil", "no", "nothing", "-"})
# A line that opens with a short "nothing here" sentence: `None for this workstream.`, `(none)`, `Nothing blocking.`,
# `No open questions.`. Only that sentence is dropped; text after it is judged as an item, so `None open. On resume,
# ask the owner whether ...` still counts. The sentence is strict on purpose: a marker word, at most one short
# qualifier (`open`, `here`, `for <up to 4 words>`, ...), then `.`, `;`, `!`, `?`, `)` or the line end. So `None of
# the UAT smoke tests pass yet.`, `No blockers except the sign-off`, `None for now, but ...` and `No open-source
# license yet` stay items. A bare `No` is not a marker: `No owner reply on S2 yet` is a real item.
_NONE_SENTENCE = re.compile(
    r"^\(?\s*(?:none|nothing|n/a|nil|no\s+(?:open\s+)?(?:items?|questions?|blockers?|issues?|prs?))"
    r"(?:\s+(?:open|here|yet|now|left|blocking|pending|so\s+far|(?:for|in)\s+[\w/-]+(?:\.[\w/-]+)*(?:\s+[\w/-]+(?:\.[\w/-]+)*){0,3}))?"
    r"\s*(?:[.;!?]\s*\)?|\)|$)(?=\s|$)\s*",
    re.IGNORECASE)


def _drop_none_sentence(line: str) -> str:
    """``line`` without a leading "nothing here" sentence (see `_NONE_SENTENCE`). A sentence that names a PR,
    a path or a bot is kept whole: `Nothing new; PR #12 waits for bot:core` is an item."""
    match = _NONE_SENTENCE.match(line)
    if not match or _ANCHOR.search(match.group(0)):
        return line
    return line[match.end():].strip()


_SAME_WORDS = 2  # at least this many content words (all of them, for a shorter item); else half of them


def _open_items(text: str) -> list[str]:
    """The open lines of a relay: every Open questions line, and each Next step line that names
    something that must not be lost (a PR, a path or a bot). A plain next step is normally finished
    and replaced, so it is not counted."""
    items: list[str] = []
    for heading, body in _SECTION.findall(text):
        heading = heading.strip().lower()
        if heading.startswith(("open questions", "carried from")):  # a carried item stays open
            anchored_only = False
        elif heading.startswith("next"):  # `## Next`, `## Next steps`, `## Next step (exact)` (9 Dec 2026 RCA)
            anchored_only = True
        else:
            continue
        in_fence = False
        for raw in body.splitlines():
            line = raw.strip()
            if line.startswith("```"):
                in_fence = not in_fence
                continue
            line = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line).strip()
            if not in_fence:
                line = _drop_none_sentence(line)
            if in_fence or not line or line.strip(" .*_`").lower() in _NO_ITEM or line.startswith(("<", ">")):
                continue
            if anchored_only and not _ANCHOR.search(line):
                continue
            items.append(line)
    return items


def has_next_heading(text: str) -> bool:
    """True when the relay has a `## Next...` heading (any case), the section the dropped-item check reads."""
    return any(heading.strip().lower().startswith("next") for heading, _body in _SECTION.findall(text))


def _anchor_regex(anchor: str) -> str:
    """A pattern that finds ``anchor`` as a whole token. Its edges mirror what `_ANCHOR` extracts, so an item
    always accounts for itself: `serve-sight#65` and `./.caddis/plans/x.md` match, `#65` is not `#650`,
    `bot:core` is not `bot:core-2`, and `.caddis/plans/x` is not `.caddis/plans/x/y`."""
    if anchor.startswith("#"):
        return re.escape(anchor) + r"(?!\w)"
    if anchor.startswith("bot:"):
        return r"(?<!\w)" + re.escape(anchor) + r"(?![\w-])"
    return r"(?<!\w)" + re.escape(anchor) + r"(?![\w/-]|\.\w)"


def _item_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def vanished_items(old: str, new: str) -> list[str]:
    """Open items of the ``old`` relay that the ``new`` relay no longer names.

    An item is kept when every anchor it carries appears anywhere in ``new`` (a Done line, a parked
    slug or a moved-to path all name it), or, with no anchor, when one line of ``new`` repeats half
    of its content words (at least two, or all of them for a shorter item). A reworded item therefore
    passes; a silently deleted one does not."""
    body = split_document(new)[1]  # the frontmatter names `session_id`, `plan` and so on: not evidence
    new_lower = body.lower()
    new_word_sets = [_item_words(line) for line in body.splitlines()]
    gone: list[str] = []
    for item in _open_items(old):
        anchors = {a.lower().rstrip(".,;:") for a in _ANCHOR.findall(item)}
        if anchors:
            # Token boundaries: a dropped `#65` is not named by `#650`, `bot:core` not by `bot:core-2`.
            if all(re.search(_anchor_regex(a), new_lower) for a in anchors):
                continue
        else:
            words = _item_words(item)
            if not words:
                if item.lower() in new_lower:
                    continue
            elif any(len(words & w) >= min(len(words), max(_SAME_WORDS, -(-len(words) // 2)))
                     for w in new_word_sets):
                continue
        gone.append(item)
    return gone


def _vanished_refusal(items: list[str]) -> str:
    shown = "\n".join(f"  - {_single_line(i, 140)}" for i in items[:8])
    more = f"\n  ... and {len(items) - 8} more" if len(items) > 8 else ""
    return (f"relay rejected: {len(items)} open item(s) of the stored relay are gone from the new one:\n"
            f"{shown}{more}\n"
            "For each one: if it is finished, name it in ## Done; if it must outlive this handoff, file it "
            "with /caddis:park and name the slug in ## Open questions / blockers; if it moved, say where. "
            "To drop it on purpose, run `put` again with --allow-dropped \"<reason>\" (the reason is printed "
            "with the dropped lines).")


_CARRIED_HEADING = "## Carried from the previous relay"


def _carry_items(text: str, items: list[str]) -> str:
    """``text`` with ``items`` (one line each, unchanged) under `_CARRIED_HEADING`, before a last STATUS line,
    which must stay last."""
    lines = text.rstrip().split("\n")  # rstrip(): a trailing blank or whitespace-only line must not hide STATUS
    tail = []
    if lines and lines[-1].strip().startswith("STATUS:"):
        tail = ["", lines.pop()]
        while lines and not lines[-1].strip():
            lines.pop()
    return "\n".join([*lines, "", _CARRIED_HEADING, *(f"- {item}" for item in items), *tail]) + "\n"


def _pointer_body(name: str, backup: str) -> str:
    """A short relay body for a migrated relay that is over the budget: the full text stays in ``backup``."""
    return (f"# Relay — {name}\n\n## Current workstream\n"
            f"Migrated from the old relay. It was over the {_RELAY_BUDGET_CHARS}-char relay budget, "
            "so only this pointer is kept here.\n\n"
            f"## Next step (exact)\nRead `.caddis/{backup}` (the full old relay), then rewrite this relay to the "
            "current state only.\n\n"
            f"## Read first on resume\n- `.caddis/{backup}` — the full old relay text\n")


def _header_text(meta: dict) -> str:
    """Relay header lines in the shape caddis_frontmatter.parse reads back: scalars, one nested
    map or one list per key. Every value is folded to one line, so no value can add a field."""
    def flat(value: object) -> str:
        return " ".join(str(value).split())

    lines = []
    for key, value in meta.items():
        if isinstance(value, dict):
            lines.append(f"{key}:")
            lines.extend(f"  {sub}: {flat(val)}" for sub, val in value.items())
        elif isinstance(value, list):
            lines.append(f"{key}:")
            lines.extend(f"  - {flat(item)}" for item in value)
        else:
            lines.append(f"{key}: {flat(value)}")
    return "\n".join(lines) + "\n"


def _single_line(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[:limit - 1].rstrip() + "…"


def _next_step(text: str) -> str:
    match = _NEXT.search(text)
    if not match:
        return "next step unrecorded"
    return _single_line(match.group(1), 120) or "next step unrecorded"


_RECOMMENDATION = re.compile(r"^\s*(?:[-*]\s*)?recommendation:\s*(approve|hold)\b", re.IGNORECASE)
_REC_DETAIL = re.compile(r"^\s*(?:[-*]\s*)?(reason|evidence):\s*(.+)$", re.IGNORECASE)


def _recommendation(text: str) -> dict | None:
    """The asking session's recommendation for an owner gate (hub spec D16): a `recommendation: approve|hold` line,
    then the first `reason:` and `evidence:` lines after it. None when the relay has no recommendation line."""
    lines = split_document(text)[1].splitlines()
    for index, line in enumerate(lines):
        match = _RECOMMENDATION.match(line)
        if not match:
            continue
        found = {"decision": match.group(1).lower(), "reason": None, "evidence": None}
        for rest in lines[index + 1:]:
            if _RECOMMENDATION.match(rest):
                break
            detail = _REC_DETAIL.match(rest)
            if detail and found[detail.group(1).lower()] is None:
                found[detail.group(1).lower()] = _single_line(detail.group(2), 300)
        return found
    return None


def _age(when: datetime, now: datetime) -> str:
    seconds = max(0, int((now - when).total_seconds()))
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _relays(directory: Path) -> list[tuple[str, dict, str]]:
    out: list[tuple[str, dict, str]] = []
    for path in sorted(directory.glob("*.md")) if directory.is_dir() else ():
        if path.is_symlink():
            continue
        try:
            name = _name(path.stem)
            if not path.resolve().is_relative_to(directory.resolve()):
                continue
            content = path.read_bytes().decode("utf-8")
            meta = parse(content)
            if meta.get("type") != "relay" or meta.get("workstream") != name:
                continue
            generated = meta.get("generated")
            datetime.fromisoformat(generated["at"].replace("Z", "+00:00"))
            out.append((name, meta, content))
        except (ValueError, KeyError, TypeError, AttributeError, OSError, UnicodeError):
            continue
    return out


JSON_SCHEMA = 1  # the `schema` key of every --json output (hub rule R13)


def _relay_dir(root: Path) -> Path:
    artifact = _notes(root)
    directory = artifact / "relay"
    if directory.exists() and not directory.resolve().is_relative_to(artifact.resolve()):
        raise ValueError("relay directory escapes artifact root")
    return directory


def relays_json(root: Path, now: datetime | None = None) -> dict:
    """Return every valid relay as JSON data. A bad status line gives status INVALID."""
    now = now or datetime.now(timezone.utc)
    rows = []
    for name, meta, content in _relays(_relay_dir(root)):
        when = datetime.fromisoformat(meta["generated"]["at"].replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        when = when.astimezone(timezone.utc)
        try:
            status, status_arg = parse_status(content)
        except ValueError as exc:
            status, status_arg = "INVALID", str(exc)
        step = _next_step(content)
        rows.append({
            "name": name,
            "branch": meta.get("branch"),
            "plan": meta.get("plan"),
            "session_id": meta.get("session_id"),
            "updated_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "age_min": max(0, int((now - when).total_seconds()) // 60),
            "status": status,
            "status_arg": status_arg,
            "next_step": None if step == "next step unrecorded" else step,
            "recommendation": _recommendation(content),
        })
    return {"schema": JSON_SCHEMA, "relays": sorted(rows, key=lambda r: r["name"])}


def _item_matches(item: str, next_text: str) -> bool:
    needle = item.strip()
    if not needle:
        return False
    lower_next = next_text.lower()
    if needle.lower() in lower_next:
        return True
    m = re.fullmatch(r"(.+)#(\d+)", needle)
    if m:
        plan_slug = m.group(1).strip().lower()
        phase_num = m.group(2)
        if plan_slug and plan_slug in lower_next and re.search(rf"\bphase\s+{re.escape(phase_num)}\b", next_text, re.IGNORECASE):
            return True
    return False


def render_index(root: Path, session_id: str | None, branch: str | None) -> str:
    """Write and return the bounded startup index from current local files."""
    artifact = _notes(root)
    index = artifact / "relay.md"
    now = datetime.now(timezone.utc)
    if index.is_symlink():  # locked_path refuses this too; stated here so the rule is local
        raise ValueError("refusing symlinked relay index")
    with locked_path(index, root=artifact):
        if index.exists() and not index.read_text(encoding="utf-8-sig").startswith(_INDEX_MARKER):
            raise ValueError("legacy relay.md must be migrated before index generation")
        rows: list[tuple[float, str]] = []
        claimed_sessions: set[str] = set()
        directory = artifact / "relay"
        if directory.exists() and not directory.resolve().is_relative_to(artifact.resolve()):
            raise ValueError("relay directory escapes artifact root")
        for name, meta, content in _relays(directory):
            generated = meta["generated"]
            at = datetime.fromisoformat(generated["at"].replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            claimed_sessions.add(str(meta.get("session_id", "")))
            label = _single_line(name, 80)
            branch_label = _single_line(str(meta.get("branch", "?")), 50)
            rows.append((at.timestamp(), f"- {label} ({branch_label}, {_age(at, now)}): {_next_step(content)}"))
        unnamed: list[tuple[datetime, str, str, str]] = []
        states = artifact / "session-state"
        if states.exists() and not states.resolve().is_relative_to(artifact.resolve()):
            raise ValueError("session-state directory escapes artifact root")
        for path in states.glob("*.md") if states.is_dir() else ():
            if path.is_symlink() or path.stem in claimed_sessions:
                continue
            try:
                modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                if (now - modified).total_seconds() > 7 * 86400:
                    continue
                content = path.read_text(encoding="utf-8")
                request = re.search(r"^## Last thing you asked\s*\n\s*>\s*(.+)$", content, re.MULTILINE)
                state_branch = re.search(r"\*\*Branch:\*\*[ \t]*([^·\n]+)", content)
                label = _single_line(path.stem, 60)
                # A system notice (e.g. "<task-notification>") is not something the user asked.
                asked = request.group(1).strip() if request else ""
                note = _single_line(asked, 80) if asked and not asked.startswith("<") else "recent session"
                branch_label = _single_line(state_branch.group(1), 40) if state_branch else "unknown branch"
                if session_id and path.stem == session_id:
                    rows.append((modified.timestamp(), f"- this session, no relay yet ({branch_label}): {note}"))
                else:
                    unnamed.append((modified, label, branch_label, note))
            except (OSError, UnicodeError):
                continue
        if unnamed:
            # One line for every other session without a relay: a forked, peer or never-handed-off
            # session is repeated text at every session start and buries the real workstreams.
            unnamed.sort(key=lambda item: (-item[0].timestamp(), item[1]))
            newest, label, _branch_label, note = unnamed[0]
            count = len(unnamed)
            noun = "session" if count == 1 else "sessions"
            rows.append((newest.timestamp(),
                         f"- {count} other {noun} without a relay (newest {label}, {_age(newest, now)}): "
                         f"{note}; see .caddis/session-state/"))
        rows.sort(key=lambda item: (-item[0], item[1]))
        heading = _INDEX_MARKER + "# Workstream index\n"
        if session_id or branch:
            heading += f"Session: {_single_line(session_id or '?', 50)} · branch: {_single_line(branch or '?', 50)}\n"
        prompt = "\nRun /catchup <name> to read one workstream.\n"
        selected: list[str] = []
        for _, row in rows:
            omitted = len(rows) - len(selected) - 1
            suffix = f"… {omitted} more omitted.\n" if omitted else ""
            candidate = heading + "\n" + "\n".join(selected + [row]) + "\n" + suffix + prompt
            if len(candidate) > _MAX_INDEX:
                break
            selected.append(row)
        omitted = len(rows) - len(selected)
        body = "\n".join(selected) if selected else ("No workstream fits the budget." if rows else "No named workstreams.")
        suffix = f"\n… {omitted} more omitted." if omitted else ""
        result = heading + "\n" + body + suffix + prompt
        atomic_write(index, result, root=artifact)
        return result


STATUS_FORMS = ("STATUS: CONTINUE, STATUS: OWNER-GATE <P>-OG<n> (a gate id such as P2-OG1), "
                "STATUS: BLOCKED <owner> or STATUS: FAILED <reason>")


def parse_status(text: str) -> tuple[str, str]:
    """Parse the terminal status line from a relay body."""
    body = split_document(text)[1]
    status_lines = [
        line.strip()
        for line in body.splitlines()
        if line.strip().lower().startswith("status:")
    ]
    if len(status_lines) > 1:
        raise ValueError("two or more status lines")

    non_empty = [line.strip() for line in body.splitlines() if line.strip()]
    if not non_empty:
        raise ValueError("missing status line")

    last = non_empty[-1]
    if last == "STATUS: CONTINUE":
        return "CONTINUE", ""
    # The gate id is <plan prefix>-OG<n>; a prefix may hold digits and hyphens (P2-OG1, ARC-FLEET-OG3).
    m = re.fullmatch(r"STATUS: OWNER-GATE ([A-Z][A-Z0-9]{0,15}(?:-[A-Z0-9]{1,15}){0,3}-OG\d{1,4})", last)
    if m:
        return "OWNER-GATE", m.group(1)
    m = re.fullmatch(r"STATUS: BLOCKED (.+)", last)
    if m and m.group(1).strip():
        return "BLOCKED", m.group(1).strip()
    m = re.fullmatch(r"STATUS: FAILED (.+)", last)
    if m and m.group(1).strip():
        return "FAILED", m.group(1).strip()
    raise ValueError(f"invalid or missing status line: {last!r} (want {STATUS_FORMS})")


class MigrationReport(dict):
    """Report describing the outcome of a legacy migration."""

    @property
    def status(self) -> str:
        return self["status"]

    @property
    def migrated(self) -> list[str]:
        return self["migrated"]

    @property
    def conflicts(self) -> list[str]:
        return self["conflicts"]

    @property
    def backups(self) -> list[str]:
        return self["backups"]

    @property
    def trimmed(self) -> list[str]:
        """Migrated relays that were over the budget and now hold a pointer to the backup."""
        return self.get("trimmed", [])


def _utc_z(value: object = None) -> str:
    """`value` (an ISO time; naive means UTC) or now, as relay headers write it: UTC, seconds, `Z`.
    An unreadable value gives now, as the migration did before."""
    when = datetime.now(timezone.utc)
    if value:
        try:
            when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            pass
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def migrate_legacy(root: Path) -> MigrationReport:
    """Run the locked migration, then make sure an index exists when there was nothing to do.

    A previous run (or a racing session) may have removed the legacy files and then failed
    to write the index. render_index takes the index lock itself, so this check runs here,
    after the migration has released that lock.
    """
    report = _migrate_legacy_locked(root)
    if report.status == "clean":
        artifact = _notes(root)
        relay_dir = artifact / "relay"
        if (not os.path.lexists(artifact / "relay.md") and relay_dir.is_dir()
                and any(relay_dir.glob("*.md"))):
            render_index(root, None, None)
    return report


def _migrate_legacy_locked(root: Path) -> MigrationReport:
    """Migrate legacy workstreams.json and single relay.md into per-topic relays.

    Locked and read-once. Leaves local .bak backups of migrated files.
    Aborts on conflicting target relays and preserves the old relay until all imports validate.
    """
    artifact = _notes(root)
    legacy_ws = artifact / "workstreams.json"
    index_file = artifact / "relay.md"
    relay_dir = artifact / "relay"

    has_legacy_ws = legacy_ws.is_file() and not legacy_ws.is_symlink()
    has_legacy_relay = False
    if index_file.is_file() and not index_file.is_symlink():
        try:
            head = index_file.read_text(encoding="utf-8-sig", errors="ignore")
            has_legacy_relay = not head.startswith(_INDEX_MARKER)
        except OSError:
            has_legacy_relay = False

    if not has_legacy_ws and not has_legacy_relay:
        return MigrationReport(status="clean", migrated=[], conflicts=[], backups=[])

    with locked_path(index_file, root=artifact):
        # Re-check within lock
        has_legacy_ws = legacy_ws.is_file() and not legacy_ws.is_symlink()
        has_legacy_relay = False
        if index_file.is_file() and not index_file.is_symlink():
            try:
                head = index_file.read_text(encoding="utf-8-sig", errors="ignore")
                has_legacy_relay = not head.startswith(_INDEX_MARKER)
            except OSError:
                has_legacy_relay = False

        if not has_legacy_ws and not has_legacy_relay:
            return MigrationReport(status="clean", migrated=[], conflicts=[], backups=[])

        candidates: dict[str, str] = {}
        conflicts: list[str] = []
        trimmed: list[str] = []
        legacy_bak: Path | None = None

        # 1. Process legacy relay.md
        if has_legacy_relay:
            try:
                raw_relay = index_file.read_text(encoding="utf-8-sig")  # a BOM must not hide the header
            except UnicodeDecodeError:
                # Report, never guess: a lossy decode would migrate damaged text.
                return MigrationReport(status="conflict", migrated=[],
                                       conflicts=["legacy-relay-not-utf8"], backups=[])
            relay_meta = parse(raw_relay)
            relay_name = relay_meta.get("workstream")
            if not relay_name:
                plan_val = relay_meta.get("plan")
                if isinstance(plan_val, str) and plan_val:
                    relay_name = Path(plan_val.replace("\\", "/")).name.removesuffix(".md")
                else:
                    relay_name = "legacy"
            try:
                relay_name = _name(str(relay_name).lower())
            except ValueError:
                relay_name = "legacy"

            candidate_text = raw_relay
            # The full old text is saved here before any relay is written; an oversized relay points to it.
            legacy_bak = _free_backup(artifact / "relay.md.bak")
            # No header, or an opening --- with no closing one: keep the whole file as the body.
            header_closed = split_document(candidate_text)[1] != candidate_text
            if not candidate_text.startswith("---\n") or not header_closed:
                head = (f"---\ntype: relay\nworkstream: {relay_name}\nbranch: main\n"
                        f"session_id: legacy-migrated\nplan:\ngenerated:\n  by: {_MIGRATED_BY}\n"
                        f"  at: {_utc_z()}\n---\n\n")
                # The old text keeps its own headings, so it gets its own section, not the Next step.
                candidate_text = head + (
                    f"# Relay — {relay_name}\n\n## Next step (exact)\n"
                    "Read the migrated notes below, then rewrite this relay to the current state only.\n\n"
                    f"## Migrated notes\n{raw_relay}\n"
                )
            else:
                meta = parse(candidate_text)
                modified = False
                if meta.get("type") != "relay":
                    meta["type"] = "relay"
                    modified = True
                if meta.get("workstream") != relay_name:  # e.g. "Alpha" is stored as alpha.md
                    meta["workstream"] = relay_name
                    modified = True
                if not meta.get("branch"):
                    meta["branch"] = "main"
                    modified = True
                if not meta.get("session_id"):
                    meta["session_id"] = "legacy-migrated"
                    modified = True
                if "plan" not in meta:
                    meta["plan"] = ""
                    modified = True
                if not isinstance(meta.get("generated"), dict) or not meta["generated"].get("at"):
                    # Keep the original author and time from an inline "{ by: x, at: y }" map; else
                    # this script, now.
                    inline = str(meta.get("generated", ""))
                    by = re.search(r"\bby:\s*([^,}\n]+)", inline)
                    at = re.search(r"\bat:\s*([0-9][0-9T:.+\-Z]+)", inline)
                    meta["generated"] = {"by": by.group(1).strip() if by else _MIGRATED_BY,
                                         "at": _utc_z(at.group(1) if at else None)}
                    modified = True
                if modified:
                    # Plain writer: the plugin ships no YAML library, and this runs in user installs.
                    body = split_document(candidate_text)[1].lstrip("\n")
                    candidate_text = "---\n" + _header_text(meta) + "---\n\n" + body

            try:
                _validate_relay(relay_name, candidate_text)
            except Exception as exc:
                return MigrationReport(status="conflict", migrated=[], conflicts=[f"invalid-legacy-relay: {exc}"], backups=[])
            if len(candidate_text) > _RELAY_BUDGET_CHARS:
                # Keep the header; the body becomes a pointer. The full text is in the backup, outside the budget scope.
                head = candidate_text[:len(candidate_text) - len(split_document(candidate_text)[1])]
                candidate_text = head.rstrip("\n") + "\n\n" + _pointer_body(relay_name, legacy_bak.name)
                trimmed.append(relay_name)

            target_path = relay_dir / f"{_name(relay_name)}.md"
            if target_path.is_file() and not target_path.is_symlink():
                # Unreadable bytes compare unequal, so a corrupt target is a conflict, never overwritten.
                existing_text = target_path.read_text(encoding="utf-8", errors="replace")
                if existing_text.strip() != candidate_text.strip():
                    conflicts.append(relay_name)
            if relay_name not in conflicts:
                candidates[relay_name] = candidate_text

        # 2. Process legacy workstreams.json
        if has_legacy_ws:
            try:
                ws_data = json.loads(legacy_ws.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                return MigrationReport(status="conflict", migrated=[], conflicts=[f"invalid-workstreams-json: {exc}"], backups=[])
            if not isinstance(ws_data, dict):
                return MigrationReport(status="conflict", migrated=[], conflicts=["workstreams-json-not-dict"], backups=[])
            if "stack" not in ws_data:
                return MigrationReport(status="conflict", migrated=[],
                                       conflicts=["workstreams-json-has-no-stack"], backups=[])
            stack = ws_data["stack"]
            if not isinstance(stack, list):
                return MigrationReport(status="conflict", migrated=[], conflicts=["workstreams-stack-not-list"], backups=[])

            for frame in stack:
                if not isinstance(frame, dict):
                    continue
                plan = frame.get("plan")
                if plan:
                    stem = Path(str(plan).replace("\\", "/")).name.removesuffix(".md")
                else:
                    stem = "legacy"
                try:
                    frame_name = _name(stem.lower())
                except ValueError:
                    frame_name = "legacy"

                branch = frame.get("branch") or "main"
                session_id = frame.get("session_id") or "legacy-migrated"
                resume = frame.get("resumePointer") or "next step unrecorded"
                # _header_text folds every value to one line: a newline in workstreams.json
                # must not add or break header fields.
                header = _header_text({"type": "relay", "workstream": frame_name, "branch": str(branch),
                                       "session_id": str(session_id), "plan": str(plan or ""),
                                       "generated": {"by": _MIGRATED_BY, "at": _utc_z(frame.get("pushedAt"))}})
                candidate_text = (f"---\n{header}---\n\n# Relay — {frame_name}\n\n"
                                  f"## Next step (exact)\n{' '.join(str(resume).split())}\n")
                try:
                    _validate_relay(frame_name, candidate_text)
                except Exception as exc:
                    conflicts.append(f"invalid-frame-{frame_name}: {exc}")
                    continue

                target_path = relay_dir / f"{_name(frame_name)}.md"
                if target_path.is_file() and not target_path.is_symlink():
                    # Unreadable bytes compare unequal, so a corrupt target is a conflict, never overwritten.
                    existing_text = target_path.read_text(encoding="utf-8", errors="replace")
                    if existing_text.strip() != candidate_text.strip():
                        conflicts.append(frame_name)
                if frame_name in candidates and candidates[frame_name].strip() != candidate_text.strip():
                    conflicts.append(frame_name)
                if frame_name not in conflicts:
                    candidates[frame_name] = candidate_text

        # Abort on conflicting target relays
        if conflicts:
            return MigrationReport(status="conflict", migrated=[], conflicts=sorted(set(conflicts)), backups=[])

        # Write candidates
        relay_dir.mkdir(parents=True, exist_ok=True)
        if legacy_bak is not None:  # before any relay: a pointer in a relay must never name a missing file
            legacy_bak.write_bytes(index_file.read_bytes())
        migrated: list[str] = []
        for name, text in candidates.items():
            # Locked compare-and-swap on the target: a session that wrote this relay after the
            # conflict check above wins, and the legacy files are kept for a re-run.
            # Expect "absent": the conflict check above only let absent or identical targets through.
            try:
                current, current_hash = read_relay(root, name)
                if current_hash is not None and current.strip() == text.strip():
                    migrated.append(name)  # already identical: nothing to write
                    continue
                written = write_relay(root, name, text, None).status == "written"
            except (OSError, ValueError) as exc:
                return MigrationReport(status="conflict", migrated=migrated,
                                       conflicts=[f"{name}: cannot write relay ({type(exc).__name__})"],
                                       backups=[])
            if not written:
                return MigrationReport(status="conflict", migrated=migrated,
                                       conflicts=[f"{name}: written by another session during migration"],
                                       backups=[])
            migrated.append(name)

        backups: list[str] = []
        if has_legacy_ws:
            bak_path = _free_backup(artifact / "workstreams.json.bak")
            bak_path.write_bytes(legacy_ws.read_bytes())
            legacy_ws.unlink()
            backups.append(bak_path.name)

        if legacy_bak is not None:  # already saved above; the old relay.md goes now
            index_file.unlink()
            backups.append(legacy_bak.name)

    # Render index outside the lock so render_index can acquire its own lock
    render_index(root, None, None)
    return MigrationReport(status="migrated", migrated=migrated, conflicts=[], backups=backups, trimmed=trimmed)


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Workstream relay management")
    sub = parser.add_subparsers(dest="command")

    resolve_p = sub.add_parser("resolve", help="print the workstream name, or nothing")
    resolve_p.add_argument("--plan")
    resolve_p.add_argument("--branch")
    resolve_p.add_argument("--default-branch")
    resolve_p.add_argument("--suggest")

    read_p = sub.add_parser("read")
    read_p.add_argument("name")
    read_p.add_argument("--root", type=Path, default=Path("."))

    hash_p = sub.add_parser("hash", help="print the stored relay's hash, or 'none' when absent")
    hash_p.add_argument("name")
    hash_p.add_argument("--root", type=Path, default=Path("."))

    write_p = sub.add_parser("write")
    write_p.add_argument("name")
    write_p.add_argument("file", type=Path)
    write_p.add_argument("--expected-hash", help="hash from `hash`; 'none' when the relay must not exist yet")
    write_p.add_argument("--root", type=Path, default=Path("."))

    status_p = sub.add_parser("status")
    status_p.add_argument("name")
    status_p.add_argument("--root", type=Path, default=Path("."))
    status_p.add_argument("--json", action="store_true")

    put_p = sub.add_parser("put")
    put_p.add_argument("name")
    put_p.add_argument("file", type=Path)
    put_p.add_argument("--expected-hash")
    put_p.add_argument("--require-status", action="store_true")
    put_p.add_argument("--allow-dropped", metavar="REASON",
                       help="write even when an open item of the stored relay is gone from the new one; "
                            "REASON says why, and is printed with the dropped lines")
    put_p.add_argument("--carry-dropped", action="store_true",
                       help="instead of refusing, carry each dropped open item under "
                            f"'{_CARRIED_HEADING}' and warn (the checkpoint path)")
    put_p.add_argument("--budget-warn", action="store_true",
                       help="write a relay over the size budget with a WARNING instead of refusing "
                            "(the checkpoint path)")
    put_p.add_argument("--session-id")
    put_p.add_argument("--branch")
    put_p.add_argument("--root", type=Path, default=Path("."))

    render_p = sub.add_parser("render-index")
    render_p.add_argument("--session-id")
    render_p.add_argument("--branch")
    render_p.add_argument("--root", type=Path, default=Path("."))

    mig_p = sub.add_parser("migrate-legacy")
    mig_p.add_argument("--root", type=Path, default=Path("."))

    list_p = sub.add_parser("list", help="list each relay's name, branch and next step")
    list_p.add_argument("--root", type=Path, default=Path("."))
    list_p.add_argument("--json", action="store_true")

    mentions_p = sub.add_parser("mentions", help="list other relays whose Next step mentions an item")
    mentions_p.add_argument("--item", required=True)
    mentions_p.add_argument("--except", dest="except_name")
    mentions_p.add_argument("--root", type=Path, default=Path("."))

    args = parser.parse_args(argv)
    if args.command == "resolve":
        name = resolve_workstream(args.plan, args.branch, args.default_branch, args.suggest)
        if name:
            print(name)
        return 0
    if args.command == "read":
        text, _ = read_relay(args.root, args.name)
        sys.stdout.write(text)
        return 0
    elif args.command == "hash":
        print(read_relay(args.root, args.name)[1] or "none")
        return 0
    elif args.command == "write":
        content = args.file.read_text(encoding="utf-8")
        expected = None if args.expected_hash in (None, "none") else args.expected_hash
        refusal = _over_budget(args.name, content)
        if refusal:
            sys.stderr.write(refusal + "\n")
            return 1
        res = write_relay(args.root, args.name, content, expected)
        if res.status != "written":
            # The caller must see what changed; nothing was written.
            sys.stdout.write(res.diff + ("\n" if not res.diff.endswith("\n") else ""))
            sys.stderr.write("relay not written: the stored relay changed since you read it (diff above)\n")
            return 1
        print(res.content_hash)
        return 0
    elif args.command == "status":
        try:
            text, digest = read_relay(args.root, args.name)
        except ValueError as exc:
            sys.stderr.write(f"cannot read relay: {exc}\n")
            return 1
        if digest is None:
            sys.stderr.write(f"relay {args.name!r} not found\n")
            return 1
        try:
            kind, arg = parse_status(text)
        except ValueError as exc:
            sys.stderr.write(f"invalid relay status: {exc}\n")
            return 1
        if args.json:
            print(json.dumps({"schema": JSON_SCHEMA, "status": kind, "arg": arg}))
        else:
            if arg:
                print(f"STATUS: {kind} {arg}")
            else:
                print(f"STATUS: {kind}")
        return 0
    elif args.command == "put":
        try:
            content = args.file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            sys.stderr.write(f"cannot read file: {exc}\n")
            return 1
        if args.require_status:
            try:
                parse_status(content)
            except ValueError as exc:
                sys.stderr.write(f"relay rejected: {exc}\n")
                return 1
            if not has_next_heading(content):
                # Existing relays use only `## Resume prompt` / `## Open...`, so this never refuses. Without a
                # `## Next...` heading the dropped-item check reads only `## Open questions`.
                sys.stderr.write("WARNING: the relay has no ## Next heading; the dropped-item check reads only "
                                 "## Open questions (write ## Next step with the next card)\n")
        if args.expected_hash is not None:
            expected = None if args.expected_hash == "none" else args.expected_hash
        else:
            try:
                _, expected = read_relay(args.root, args.name)
            except ValueError as exc:
                sys.stderr.write(f"cannot read existing relay: {exc}\n")
                return 1
        refusal = _over_budget(args.name, content)
        if refusal and not (args.carry_dropped or args.budget_warn):  # plain put: the size check comes first
            sys.stderr.write(refusal + "\n")
            return 1
        reason = None if args.allow_dropped is None else " ".join(args.allow_dropped.split())
        if reason == "":
            sys.stderr.write("relay rejected: --allow-dropped needs a reason, for example "
                             "--allow-dropped \"parked as <slug>\"\n")
            return 1
        try:
            stored, stored_hash = read_relay(args.root, args.name)
        except (ValueError, UnicodeDecodeError, OSError):
            stored, stored_hash = "", None  # an unreadable stored relay is write_relay's to report
        # A stale hash is a concurrent edit: write_relay prints that diff, not a dropped-item list.
        # Any hash other than the stored one (an old hash, or `none` on an existing relay) is a conflict:
        # write_relay refuses it and prints the diff, so do not answer with a dropped-item list first.
        stale = expected != stored_hash
        gone = vanished_items(stored, content) if stored and not stale else []
        warnings: list[str] = []
        if gone and reason is None:
            if not args.carry_dropped:
                sys.stderr.write(_vanished_refusal(gone) + "\n")
                return 1
            content = _carry_items(content, gone)  # before the size check: a carried item counts in the budget
            warnings.append(f"WARNING: carried {len(gone)} open item(s) from the previous relay")
            gone = []
        refusal = _over_budget(args.name, content)
        if refusal:
            if not args.budget_warn:
                sys.stderr.write(refusal + "\n")
                return 1
            warnings.append(f"WARNING: relay is {len(content)} chars, over the {_RELAY_BUDGET_CHARS}-char budget; "
                            "shorten it at the next checkpoint")
        try:
            res = write_relay(args.root, args.name, content, expected)
        except ValueError as exc:
            sys.stderr.write(f"invalid relay: {exc}\n")
            return 1
        if res.status != "written":
            sys.stdout.write(res.diff + ("\n" if not res.diff.endswith("\n") else ""))
            sys.stderr.write("relay not written: the stored relay changed since you read it (diff above)\n")
            return 1
        for line in warnings:  # only once the relay is written: a refused write must not claim a carry
            sys.stderr.write(line + "\n")
        try:
            render_index(args.root, args.session_id, args.branch)
        except (OSError, ValueError) as exc:
            # The relay is written; only the startup index is stale. Say so, but do not report a failed put.
            sys.stderr.write(f"relay written, but the index was not rendered: {exc}\n")
        if gone:
            # On stderr, so stdout stays the hash alone (callers read it). The handoff output shows both.
            sys.stderr.write(f"dropped on purpose ({_single_line(reason, 140)}):\n"
                             + "\n".join(f"  - {_single_line(i, 140)}" for i in gone) + "\n")
        print(res.content_hash)
        return 0
    elif args.command == "render-index":
        render_index(args.root, args.session_id, args.branch)
        return 0
    elif args.command == "migrate-legacy":
        report = migrate_legacy(args.root)
        print(f"Migration status: {report.status}")
        for conflict in report.conflicts:
            print(f"  conflict: {conflict}")
        # An oversized old relay is cut to a pointer; say once where the full text went. The workstreams backup can
        # sit first in the list, so pick the relay.md backup by name.
        relay_backup = next((b for b in report.backups if b.startswith("relay.md")), "relay.md.bak")
        for name in report.trimmed:
            print(f"  note: .caddis/relay/{name}.md was over the {_RELAY_BUDGET_CHARS}-char relay budget, so it holds "
                  f"a pointer; the full old text is in .caddis/{relay_backup}")
        return 0 if report.status in ("clean", "migrated") else 1
    elif args.command == "list":
        try:
            data = relays_json(args.root) if args.json else None
            directory = _relay_dir(args.root)
        except ValueError as exc:  # the relay folder escapes .caddis: one error, never a traceback
            if args.json:
                print(json.dumps({"schema": JSON_SCHEMA, "error": str(exc)}))
            else:
                sys.stderr.write(f"cannot list relays: {exc}\n")
            return 1
        if args.json:
            print(json.dumps(data, indent=2))
            return 0
        for name, meta, content in _relays(directory):
            branch_label = _single_line(str(meta.get("branch", "?")), 50)
            print(f"{name}\t{branch_label}\t{_next_step(content)}")
        return 0
    elif args.command == "mentions":
        artifact = _notes(args.root)
        directory = artifact / "relay"
        if directory.exists() and not directory.resolve().is_relative_to(artifact.resolve()):
            raise ValueError("relay directory escapes artifact root")
        skip = args.except_name.lower() if args.except_name else None
        for name, _meta, content in _relays(directory):
            if skip and name.lower() == skip:  # names compare case-insensitively
                continue
            match = _NEXT.search(content)
            if match and _item_matches(args.item, match.group(1)):
                print(name)
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
