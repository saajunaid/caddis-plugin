"""Generic doc-discipline checker for caddis-managed repos.

Ported from an internal project and made harness-generic: the same route-drift /
doc-map-integrity / rules-file-budget checks, but every check **auto-skips** when its inputs
are absent, so a backend-only or doc-less repo passes silently with no noise. Read-only; never writes.

Four checks (all relative to a passed-in repo root — no module-level ROOT):

1. **Page-guide route coverage** — every live route in ``frontend/src/routeTree.gen.ts`` has an
   entry in ``UI_PAGE_GUIDE.md``. A missing entry is a hard failure. Absent route tree OR page
   guide → skip **silently** (a backend repo must not be nagged to "run npm run build").
2. **Doc-map integrity** — every link in ``<artifact-dir>/kb/DOC-MAP.md`` resolves (dangling = hard
   failure), and every KB note (``<artifact-dir>/kb/*.md``) is indexed in it (orphan = warning). Only the
   curated KB is governed — the wider ``docs/`` folder is NOT policed. Absent doc-map → **skip**.
3. **Rules-file budget** — the always-loaded rules file stays lean (warning only). Post-migration
   that is ``AGENTS.md`` (canonical) plus its tiny ``CLAUDE.md`` @import shim; a pre-migration repo has
   only ``CLAUDE.md``. Config key ``agents_md_budget`` (``claude_md_budget`` is the back-compat alias).
4. **OKF v0.3 trust signals** — when an artifact-dir doc declares ``status`` / ``stale_after`` /
   ``verified`` / ``generated``, they must be well-formed (warning only). **Opt-in by presence:** a
   missing trust field is never reported, so every pre-v0.2 document passes silently. Nothing here
   can fail the gate — the signals are recommended, not required. See
   ``.github/instructions/document-frontmatter.instructions.md``.

Usage::

    python scripts/check_doc_coverage.py            # human report, exit 0
    python scripts/check_doc_coverage.py --check    # gate mode, exit 1 on a hard failure

Enforcement is tiered: only *missing routes* and *dangling doc-map links* fail the gate (they are
unambiguous and rare). Everything else warns. In --check mode a clean repo prints nothing.

Defaults are baked in as module constants; a per-repo ``<artifact-dir>/config.toml [doc_coverage]``
override is a deliberate fast-follow, not part of this version.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Shared header reader. setup_project_ai copies this checker into a project's scripts/ without
# it, so fall back to this file's own top-level field reader rather than crashing there.
try:
    from caddis_frontmatter import parse as _parse_header
except ImportError:  # pragma: no cover - exercised by the copied-alone setup test
    _parse_header = None

# Shared per-repo config reader + artifact-dir resolution (fail-open). Fall back to shims if it's
# ever absent, so the gate degrades to baked-in defaults rather than crashing.
try:
    from claudster_config import (ARTIFACT_DIRS, artifact_read, artifact_root, get_int, get_str,
                                  get_str_list, load_config)
except Exception:  # pragma: no cover - defensive shim
    ARTIFACT_DIRS = (".caddis",)  # type: ignore

    def artifact_root(root):  # type: ignore
        return Path(root) / ARTIFACT_DIRS[0]

    def artifact_read(root, *parts):  # type: ignore
        return artifact_root(root).joinpath(*parts)

    def load_config(root, section):  # type: ignore
        return {}

    def get_int(cfg, key, default):  # type: ignore
        return default

    def get_str(cfg, key, default):  # type: ignore
        return default

    def get_str_list(cfg, key, default):  # type: ignore
        return default

# Directories never worth scanning for CLAUDE.md — pruned DURING the walk so we never descend into a
# huge/vendored tree (and never trip over a broken symlink inside node_modules, which crashes rglob).
_SKIP_DIRS = {".venv", "venv", "node_modules", ".git", "__pycache__", ".mypy_cache",
              ".ruff_cache", ".pytest_cache", ".tanstack", "dist", "build"}

# Default locations, relative to the repo root passed into run(). Generic — no repo-specific names.
DEFAULT_ROUTE_TREE = "frontend/src/routeTree.gen.ts"
DEFAULT_PAGE_GUIDE = "UI_PAGE_GUIDE.md"
# Nominal doc-map path. The real one is resolved per-repo by doc_map_path().
DOC_MAP_REL = "kb/DOC-MAP.md"
DEFAULT_DOC_MAP = f".caddis/{DOC_MAP_REL}"

# Routes intentionally undocumented in the page guide (pure framework/internal paths). Keep tiny.
IGNORE_ROUTES: frozenset[str] = frozenset()

# Always-loaded rules file line budget; keep it lean. Warning only. Post-migration the canonical file
# is AGENTS.md (measured with its CLAUDE.md @import shim); pre-migration repos have only CLAUDE.md.
# Name kept as CLAUDE_MD_BUDGET for back-compat; AGENTS_MD_BUDGET is an alias.
CLAUDE_MD_BUDGET = 200
AGENTS_MD_BUDGET = CLAUDE_MD_BUDGET

# The doc-map governs ONLY the curated KB it indexes (<artifact-dir>/kb/). The wider docs/ folder is
# the project's own documentation and is intentionally NOT policed — the KB is the code-relevant set
# the team curates. Orphan = a KB note that isn't indexed in the doc-map (warning only). Scoping this
# to the KB means zero assumptions about any project's docs/ layout, and no noise.
GOVERNED_GLOBS: tuple[str, ...] = tuple(f"{name}/kb/*.md" for name in ARTIFACT_DIRS)


def doc_map_path(root) -> Path:
    """This repo's DOC-MAP, under ``.caddis/kb/``. Both the read target for the gate and the write
    target for ``reindex``."""
    return artifact_read(root, *DOC_MAP_REL.split("/"))


def kb_dir(root) -> Path:
    """This repo's KB folder — beside its DOC-MAP, so notes and index never split across dirs."""
    return doc_map_path(root).parent


# --------------------------------------------------------------------------- #
# Pure functions (no filesystem) — the testable core. Ported verbatim.
# --------------------------------------------------------------------------- #
def extract_code_routes(route_tree_text: str) -> set[str]:
    """Route paths registered in the generated TanStack route tree."""
    return {
        route.strip()
        for route in re.findall(r"""path:\s*['"]([^'"]+)['"]""", route_tree_text)
        if route.strip().startswith("/")
    }


def extract_documented_routes(guide_text: str) -> set[str]:
    """Backtick-wrapped ``/route`` tokens in the page guide, excluding API endpoints.

    HTML comments are stripped first (symmetry with ``extract_docmap_entries``) so an example route
    in a maintenance comment is not mistaken for a documented route (which would warn as a phantom).
    """
    guide_text = re.sub(r"<!--.*?-->", "", guide_text, flags=re.DOTALL)
    found: set[str] = set()
    for token in re.findall(r"`(/[^`]*)`", guide_text):
        token = token.strip()
        if token.startswith("/api/"):
            continue
        found.add(token)
    return found


def route_coverage_gaps(
    route_tree_text: str,
    guide_text: str,
    ignore: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Return ``(missing, extra)`` — live routes absent from the guide, and vice versa."""
    code = extract_code_routes(route_tree_text) - set(ignore)
    documented = extract_documented_routes(guide_text)
    missing = sorted(code - documented)
    extra = sorted(documented - code)
    return missing, extra


def oversize_files(lengths: dict[str, int], budget: int) -> list[tuple[str, int]]:
    """Files whose line count exceeds ``budget``, sorted by name."""
    return sorted((name, n) for name, n in lengths.items() if n > budget)


def extract_docmap_entries(docmap_text: str) -> set[str]:
    """``*.md`` link targets the doc-map points at, as written (markdown link syntax).

    Targets are returned verbatim except for a stripped leading ``./``; ``http(s)`` links are
    excluded. Resolving them against the doc-map's directory is the caller's job (see ``run``).
    Links inside HTML comments are ignored — a doc-map's maintenance guide may show example links
    that don't exist yet, and those must not register as real (dangling) entries.
    """
    # OKF-lite: if the doc-map itself carries a leading frontmatter block, a `.md`
    # link written inside it must not register as an entry (it would read as dangling).
    docmap_text = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", "", docmap_text, flags=re.DOTALL)
    docmap_text = re.sub(r"<!--.*?-->", "", docmap_text, flags=re.DOTALL)
    entries: set[str] = set()
    for target in re.findall(r"\]\(([^)]+\.md)\)", docmap_text):
        target = target.strip()
        if target.startswith(("http://", "https://")):
            continue
        if target.startswith("./"):
            target = target[2:]
        entries.add(target)
    return entries


# --------------------------------------------------------------------------- #
# OKF v0.3 trust signals — well-formedness only, WARNING only (plus one INFO line, never a failure).
#
# Contract (see .github/instructions/document-frontmatter.instructions.md):
#   * `type` is the only required field. A MISSING trust field is never reported — not as a
#     failure, not as a warning. These checks are opt-in by presence, so every pre-v0.2 document
#     stays silent. Backward compatibility is the load-bearing property here.
#   * A malformed field that IS present warns, so a typo surfaces without gating anything.
#   * Deliberately hand-rolled, not PyYAML: the harness ships no third-party deps, and a doc-gate
#     must never be the reason a repo needs one. We only need four top-level keys.
# --------------------------------------------------------------------------- #

# Both vocabularies are accepted — caddis's work-tracking values AND OKF v0.3's. Neither supersedes
# the other; the instruction file carries the mapping. Legacy synonyms included so old docs stay quiet.
TRUST_STATUS_VALUES: frozenset[str] = frozenset({
    "draft", "stable", "deprecated",                      # OKF v0.3 (same words as v0.2)
    "current", "done", "superseded", "ready", "proposed", # caddis
    "shipped", "implemented",                             # caddis legacy synonyms for `done`
    "open", "doing", "dropped",                           # caddis parking-lot (`done` shared above)
})

# Words writers reach for that are not in the vocabulary, mapped to the nearest known word. An explicit map, not
# fuzzy matching: "in-progress" is not close to "doing" by spelling. `open`/`doing`/`done` are the parking-lot
# words, `proposed` is the plan word for "written, not yet agreed".
STATUS_SYNONYMS: dict[str, str] = {
    "in-progress": "doing", "in_progress": "doing", "inprogress": "doing", "in progress": "doing",
    "active": "doing", "wip": "doing", "started": "doing",
    "final": "done", "complete": "done", "completed": "done", "closed": "done", "finished": "done",
    "resolved": "done",
    "todo": "open", "new": "open", "pending": "open", "backlog": "open",
    "planned": "proposed", "proposal": "proposed",
    "cancelled": "dropped", "canceled": "dropped", "abandoned": "dropped", "rejected": "dropped",
    "obsolete": "superseded", "replaced": "superseded",
    "approved": "ready",
}

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# OKF v0.3 section 5: a date-time MUST carry an offset (Z or +hh:mm); a date-only value is the start of that day in UTC.
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")
_ISO_DATETIME_NO_OFFSET_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
_BY_RE = re.compile(r"(?:^|[\s{,])by:\s*([^,}\n]+)", re.MULTILINE)
_AT_RE = re.compile(r"(?:^|[\s{,])at:\s*([^,}\n]+)", re.MULTILINE)


def frontmatter_block(text: str) -> str | None:
    """The raw body of a leading ``---`` YAML block, or None when the document has no frontmatter."""
    match = _FRONTMATTER_RE.match(text.lstrip("﻿"))
    return match.group(1) if match else None


def _header_fields(text: str) -> dict:
    """Top-level header fields: the shared reader when present, else ``type``/``status``/``stale_after``."""
    if _parse_header is not None:
        return _parse_header(text)
    block = frontmatter_block(text)
    if block is None:
        return {}
    fields = ((key, _top_level_field(block, key)) for key in ("type", "status", "stale_after"))
    return {key: _scalar(field[0]) for key, field in fields if field is not None}


def _scalar(raw: str) -> str:
    """A frontmatter scalar with its trailing ``# comment`` and surrounding quotes removed."""
    return re.sub(r"\s+#.*$", "", raw).strip().strip("'\"").strip()


def _top_level_field(block: str, key: str) -> tuple[str, list[str]] | None:
    """``(inline value, nested lines)`` for an unindented ``key:`` in ``block``; None if absent.

    Nested lines are the indented continuation lines that follow — which is how both
    ``verified:``-then-``  - {...}`` and a block-style mapping are captured without a YAML parser.
    """
    lines = block.splitlines()
    for i, line in enumerate(lines):
        match = re.match(rf"^{re.escape(key)}:[ \t]*(.*)$", line)
        if not match:
            continue
        nested: list[str] = []
        for follow in lines[i + 1:]:
            if follow.strip() and not follow[:1].isspace():
                break                      # next top-level key ends this field
            if follow.strip():
                nested.append(follow)
        return match.group(1), nested
    return None


def _actor_entry_issues(chunk: str, what: str) -> list[str]:
    """Warnings for one ``{by, at}`` record, written inline (flow) or as indented block style."""
    issues: list[str] = []
    by = _BY_RE.search(chunk)
    at = _AT_RE.search(chunk)
    if not by or not _scalar(by.group(1)):
        issues.append(f"{what} entry is missing `by:`")
    if not at:
        issues.append(f"{what} entry is missing `at:`")
    else:
        value = _scalar(at.group(1))
        # A date-time with an offset is the standard; a bare date is valid (start of day, UTC).
        if _ISO_DATETIME_NO_OFFSET_RE.match(value):
            issues.append(f"{what} `at: {value}` has no offset (add Z or +hh:mm, e.g. YYYY-MM-DDTHH:MM:SSZ)")
        elif not (_ISO_DATETIME_RE.match(value) or _ISO_DATE_RE.match(value)):
            issues.append(f"{what} `at: {value}` is not an ISO 8601 timestamp (YYYY-MM-DDTHH:MM:SSZ)")
    return issues


def _split_list_entries(nested: list[str]) -> list[str]:
    """Group indented lines into ``- ``-introduced list entries (one chunk of text each)."""
    entries: list[str] = []
    for line in nested:
        if line.strip().startswith("- "):
            entries.append(line.strip()[2:])
        elif entries:
            entries[-1] += "\n" + line.strip()
    return entries


def _verified_entries(verified: tuple[str, list[str]]) -> list[str]:
    """The text of each ``verified`` entry: block list, inline flow sequence, or one bare mapping."""
    inline, nested = verified
    entries = _split_list_entries(nested)
    flow = _scalar(inline)
    if not entries and flow.startswith("["):
        # Inline flow-sequence form: verified: [ { by: x, at: y }, { ... } ]
        entries = [e for e in flow.strip("[]").split("},") if e.strip()]
    elif not entries and flow.startswith("{"):
        # OKF v0.3 5.2: a bare { by, at } mapping is a list with one item.
        entries = [flow]
    elif not entries and not flow and nested:
        # The same bare mapping in block style: `verified:` then indented `by:` / `at:` lines.
        entries = ["\n".join(line.strip() for line in nested)]
    return entries


def _parse_instant(value: str) -> datetime | None:
    """A UTC-comparable instant for a valid ISO date or date-time with offset; None otherwise."""
    value = value.strip()
    try:
        if _ISO_DATE_RE.match(value):
            return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)   # start of day, UTC
        if _ISO_DATETIME_RE.match(value):
            return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return None


def trust_signal_info(text: str) -> list[str]:
    """INFO lines (never warnings) for OKF v0.3 5.3: no ``verified`` entry is current.

    Fires only when every dated entry is older than ``generated.at``; such entries are history. Silent when either date is absent or
    malformed (the warnings cover that). Pure; never raises.
    """
    block = frontmatter_block(text)
    if block is None:
        return []
    generated = _top_level_field(block, "generated")
    verified = _top_level_field(block, "verified")
    if generated is None or verified is None:
        return []
    gen_at = _AT_RE.search(generated[0] + "\n" + "\n".join(generated[1]))
    gen_instant = _parse_instant(_scalar(gen_at.group(1))) if gen_at else None
    if gen_instant is None:
        return []
    # One current entry is enough: the older ones are then plain history and need no comment.
    dated: list[tuple[datetime, str]] = []
    for entry in _verified_entries(verified):
        at = _AT_RE.search(entry)
        value = _scalar(at.group(1)) if at else ""
        instant = _parse_instant(value)
        if instant is not None:
            dated.append((instant, value))
    if not dated or any(instant >= gen_instant for instant, _ in dated):
        return []
    latest = max(dated)[1]
    return [
        f"every `verified` entry is older than `generated.at` (latest `at: {latest}`) — "
        "history, not a current verification (OKF v0.3)"
    ]


def trust_signal_warnings(text: str) -> list[str]:
    """Well-formedness warnings for the OKF v0.3 trust signals present in ``text``. Pure.

    Returns ``[]`` for a document with no frontmatter, or with frontmatter carrying none of the
    trust fields — silence is the correct answer for every pre-v0.2 document. Never raises, and
    the caller must never treat a returned string as a gate failure.
    """
    block = frontmatter_block(text)
    if block is None:
        return []
    meta = _header_fields(text)
    warns: list[str] = []

    if "status" in meta:
        value = _scalar(str(meta["status"]))
        # Only a single bare token is vetted. caddis has long-standing docs whose status is a
        # sentence ("DRAFT — approved shape (Option 2), awaiting go"); vetting those would nag
        # about prose that predates the field's vocabulary. A one-word typo still surfaces.
        if value and " " not in value and value.lower() not in TRUST_STATUS_VALUES:
            hint = STATUS_SYNONYMS.get(value.lower())
            warns.append(
                f"`status: {value}` is not a known value "
                f"({', '.join(sorted(TRUST_STATUS_VALUES))})"
                + (f"; did you mean `{hint}`?" if hint else "")
            )

    if "stale_after" in meta:
        value = _scalar(str(meta["stale_after"]))
        if not value:
            warns.append("`stale_after:` is empty — give an ISO date (YYYY-MM-DD) or drop the field")
        elif not (_ISO_DATE_RE.match(value) or _ISO_DATETIME_RE.match(value)):
            warns.append(f"`stale_after: {value}` is not an ISO date (YYYY-MM-DD)")

    verified = _top_level_field(block, "verified")
    if verified is not None:
        inline, _nested = verified
        entries = _verified_entries(verified)
        flow = _scalar(inline)
        if entries:
            for entry in entries:
                warns.extend(_actor_entry_issues(entry, "`verified`"))
        elif flow and not flow.startswith(("[", "{")):
            warns.append("`verified:` must be a list of `{ by, at }` entries, not a scalar")
        else:
            warns.append("`verified:` is present but lists no `{ by, at }` entries")

    generated = _top_level_field(block, "generated")
    if generated is not None:
        inline, nested = generated
        chunk = inline + "\n" + "\n".join(nested)
        if not chunk.strip():
            warns.append("`generated:` is present but empty — needs `{ by, at }`")
        else:
            warns.extend(_actor_entry_issues(chunk, "`generated`"))

    return warns


def docmap_issues(
    entries: set[str],
    governed: set[str],
    existing: set[str],
) -> tuple[list[str], list[str]]:
    """Return ``(orphans, dangling)``.

    orphan = a governed reference doc that the map does not index.
    dangling = a path the map links to that does not exist on disk.
    """
    orphans = sorted(governed - entries)
    dangling = sorted(e for e in entries if e not in existing)
    return orphans, dangling


# --------------------------------------------------------------------------- #
# Filesystem glue — all path resolution and skip logic lives here.
# --------------------------------------------------------------------------- #
def _to_root_relative(target: str, doc_map_file: Path, root: Path) -> str:
    """Resolve a doc-map link target (written relative to the doc-map) to a repo-root path."""
    resolved = (doc_map_file.parent / target).resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return target  # outside the repo — leave as-is (will surface as dangling)


def _governed_docs(root: Path, globs: tuple[str, ...]) -> set[str]:
    docs: set[str] = set()
    for pattern in globs:
        for path in root.glob(pattern):
            if path.is_file():
                docs.add(path.relative_to(root).as_posix())
    return docs


def scan_trust_signals(root: Path, check=None) -> list[tuple[str, list[str]]]:
    """``(repo-relative path, messages)`` for every artifact-dir doc with a malformed trust field.

    ``check`` is the per-document function: ``trust_signal_warnings`` (default) or ``trust_signal_info``.

    Scoped to the caddis artifact dir(s) — the docs this standard governs — not the whole repo, and
    not ``docs/``. A repo with no artifact dir yields nothing. Files that produce no warnings are
    omitted, so the common case (no trust fields anywhere) returns an empty list.
    """
    root = Path(root)
    out: list[tuple[str, list[str]]] = []
    for name in ARTIFACT_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in sorted(filenames):
                if not fn.endswith(".md"):
                    continue
                path = Path(dirpath) / fn
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue      # vanished/locked mid-scan — never crash the gate
                issues = (check or trust_signal_warnings)(text)
                if issues:
                    out.append((path.relative_to(root).as_posix(), issues))
    return sorted(out)


def _count_lines(path: Path) -> int | None:
    # errors="replace": scans arbitrary repo files; a non-UTF-8 rules file must not crash the gate.
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return None  # vanished/locked file mid-scan — skip, never crash the gate


def _rules_md_lengths(root: Path) -> dict[str, int]:
    """Line counts of the always-loaded rules file per folder.

    Post-migration the canonical rules live in ``AGENTS.md`` and ``CLAUDE.md`` is a tiny ``@AGENTS.md``
    import shim; the size Claude Code actually loads is AGENTS.md + the shim, so both are summed and the
    entry is keyed by the AGENTS.md path. A pre-migration folder has only ``CLAUDE.md`` — measure that.
    os.walk with in-place dir pruning skips vendored/generated trees DURING traversal so we never
    descend into node_modules (slow, and a broken symlink there raises FileNotFoundError mid-rglob).
    """
    lengths: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        d = Path(dirpath)
        if "AGENTS.md" in filenames:
            n = _count_lines(d / "AGENTS.md")
            if n is None:
                continue
            if "CLAUDE.md" in filenames:            # + the @import shim it loads alongside
                n += _count_lines(d / "CLAUDE.md") or 0
            lengths[(d / "AGENTS.md").relative_to(root).as_posix()] = n
        elif "CLAUDE.md" in filenames:              # pre-migration repo: CLAUDE.md is the rules file
            n = _count_lines(d / "CLAUDE.md")
            if n is not None:
                lengths[(d / "CLAUDE.md").relative_to(root).as_posix()] = n
    return lengths


def _repo_root() -> Path:
    """Resolve the repo root: git top-level if available, else cwd. Location-independent, so it
    works wherever setup-project-ai copies the checker (and matches the caddis hooks)."""
    try:
        import subprocess
        out = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5,
            # No console window when the parent has none (a hook or an editor task).
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip())
    except Exception:
        pass
    return Path.cwd()


# --------------------------------------------------------------------------- #
# Doc-map generation & reindex — deterministic scaffolding / backfill for repos
# that have the harness but no KB yet (the KB was introduced late). ADDITIVE: it
# creates a missing map and indexes un-indexed KB notes, but never deletes a
# human-written row (mirrors knowledge-transfer's "append, don't delete"); a
# dangling link is *reported*, not removed. Reused by setup_project_ai for the
# fresh-scaffold path so both share one implementation.
# --------------------------------------------------------------------------- #

# Root-level docs worth linking from a fresh map, each with a canned one-liner. Only the
# ones that actually exist get linked (a dangling link is a hard gate failure).
_KNOWN_ROOT_DOCS: tuple[tuple[str, str], ...] = (
    ("README.md", "Repo overview — what it is, how to run it."),
    ("ARCHITECTURE.md", "System architecture."),
    ("DESIGN.md", "Design notes / decisions."),
    ("MIGRATION.md", "Migration / cutover notes."),
    ("CONTRIBUTING.md", "How to contribute / dev setup."),
    ("CHANGELOG.md", "Release history."),
    ("ROADMAP.md", "Roadmap."),
)
_MAX_DISCOVERED_DOCS = 8   # cap docs/ links so a large docs tree can't bloat the map

_DOCMAP_SCAFFOLD = """\
# DOC-MAP — {name} code knowledge index (the KB)

> **What this is:** the curated index of the docs that matter for understanding *this codebase* —
> one line each: what it is and when to read it. A router, not a summary; detail lives in the linked
> docs. KB notes live beside this file in `{artifact_dir}/kb/`.
>
> **Discipline:** kept honest by `check_doc_coverage.py` —
> every linked table row must resolve (a link to a missing file is a **hard failure**), and a KB note
> (`{artifact_dir}/kb/*.md`) not indexed here **warns**. Only `{artifact_dir}/kb/*.md` is governed.

## Read first
1. `CLAUDE.md` — project laws + the dev harness (if the repo has one).
2. The entries below, by area.

## Knowledge base (`{artifact_dir}/kb/`)

| Doc | What / when to read |
|---|---|
| _(no KB notes yet — add them here as links)_ | |

## Other key code-relevant docs

| Doc | What / when to read |
|---|---|
| _(optionally link a README, design doc, or runbook)_ | |

---

*Governed = `{artifact_dir}/kb/*.md` only (must be indexed here). The wider repo docs are not policed.*
"""


def discover_reference_docs(root: Path) -> list[tuple[str, str]]:
    """Deterministically find code-relevant docs worth linking from a fresh map.

    Returns ``(repo-root-relative posix path, one-line description)`` pairs. Only **existing** files
    are returned (a dangling link would hard-fail the gate). Scans the known root docs, then
    ``docs/**/*.md`` (sorted, capped); never the KB itself or vendored trees.
    """
    root = Path(root)
    found: list[tuple[str, str]] = []
    for name, desc in _KNOWN_ROOT_DOCS:
        if (root / name).is_file():
            found.append((name, desc))
    docs_dir = root / "docs"
    if docs_dir.is_dir():
        # os.walk (not rglob) with in-place dir-pruning: skips vendored trees and does not follow
        # symlinks (followlinks=False), so a symlinked directory loop can't send it spinning. The
        # is_file() guard below then excludes broken file-symlinks — linking one would make the
        # freshly-built map dangle against its own gate.
        rels: list[str] = []
        for dirpath, dirnames, filenames in os.walk(docs_dir):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                if not fn.endswith(".md"):
                    continue
                fp = Path(dirpath) / fn
                try:
                    if fp.is_file():   # follows symlinks → a broken link is False → excluded
                        rels.append(fp.relative_to(root).as_posix())
                except (OSError, ValueError):
                    continue
        found.extend((rel, "Reference doc.") for rel in sorted(rels)[:_MAX_DISCOVERED_DOCS])
    return found


def _row(target: str, label: str, desc: str) -> str:
    """One markdown table row: ``| [label](target) | desc |``."""
    return f"| [{label}]({target}) | {desc} |"


# A placeholder row's LABEL cell is *entirely* an italic ``_(…)_`` stub. Matching the whole cell (not
# just a ``_(`` prefix) avoids dropping a real row whose label merely starts with ``_(`` — e.g.
# ``| _(deprecated)_ [old.md](old.md) | … |`` is a real linked doc, not a placeholder.
_PLACEHOLDER_LABEL = re.compile(r"^_\(.*\)_$")


def _is_placeholder_row(row: str) -> bool:
    """True for a scaffold placeholder row — one whose *label* (first) cell is only an ``_(…)_`` stub.

    Checks ONLY the label cell, and requires the WHOLE cell to be the italic stub. A real row's label
    is a ``[link](…)``; its *description* cell may legitimately contain ``_(`` (e.g. "the `_(x)_` case")
    — neither must be mistaken for a placeholder, or the row is silently dropped (data loss).
    """
    cells = [c.strip() for c in row.split("|")]
    return len(cells) > 1 and bool(_PLACEHOLDER_LABEL.match(cells[1]))


def reference_rows(root: Path) -> list[str]:
    """Table rows for every discovered reference doc, its link written relative to the doc-map dir.

    The doc-map lives two levels deep (`<artifact-dir>/kb/`), so a repo-root path is reached via `../../`.
    """
    return [_row("../../" + rel, rel, desc) for rel, desc in discover_reference_docs(root)]


def kb_note_rows(root: Path, indexed: set[str] | None = None) -> list[str]:
    """Rows for `<artifact-dir>/kb/*.md` notes (excluding DOC-MAP), skipping already-indexed ones.

    ``indexed`` holds repo-root-relative paths already linked in the map. The description is a plain
    nudge (NOT an ``_(…)_`` placeholder, so a later reindex won't drop it) for the agent/human to fill.
    A half-migrated repo (both dirs present) has BOTH scanned, so a straggler note left in the legacy
    dir is still indexed — its link is written relative to the doc-map, like any other row.

    Defaults to ``None`` rather than ``frozenset()``: the annotation said ``set[str]`` while the
    default was a frozenset, so the two disagreed and mypy failed the file. ``None`` is the idiomatic
    way to get an empty default without a shared mutable one.
    """
    indexed = indexed or set()
    root = Path(root)
    home = kb_dir(root)
    notes = {p.resolve(): p for name in ARTIFACT_DIRS for p in (root / name / "kb").glob("*.md")}
    rows: list[str] = []
    for p in sorted(notes.values()):
        rel = p.relative_to(root).as_posix()
        if p.name == "DOC-MAP.md" or rel in indexed:
            continue
        if p.parent.resolve() != home.resolve():
            rows.append(_row("../../" + rel, rel, "auto-indexed — add a one-line 'when to read'."))
            continue
        rows.append(_row(p.name, p.name, "auto-indexed — add a one-line 'when to read'."))
    return rows


def insert_table_rows(text: str, heading_contains: str, rows: list[str]) -> str:
    """Append ``rows`` to the markdown table under the first ``## …heading_contains…`` heading. Pure.

    Drops italic placeholder rows (a first cell containing ``_(``) when adding real rows. If the
    heading or its table can't be located, returns ``text`` unchanged — fail-safe, never corrupts.
    """
    if not rows:
        return text
    lines = text.splitlines()
    heading = next(
        (i for i, ln in enumerate(lines)
         if ln.strip().startswith("## ") and heading_contains.lower() in ln.strip().lower()),
        None,
    )
    if heading is None:
        return text
    start = end = None
    for i in range(heading + 1, len(lines)):
        s = lines[i].strip()
        if s.startswith("## "):
            break
        if s.startswith("|"):
            start = i if start is None else start
            end = i
        elif start is not None and not s:
            break
    # Both or neither: `end` is only ever assigned in the same branch that sets `start`, so this
    # cannot fire in practice — but the narrowing is what lets mypy see that `end + 1` below is
    # int + int rather than None + int, and the type checker is right that nothing else proved it.
    if start is None or end is None:
        return text
    head = lines[start:start + 2]                     # header row + |---| separator
    body = [b for b in lines[start + 2:end + 1] if not _is_placeholder_row(b)]  # keep real rows
    out = "\n".join(lines[:start] + head + body + rows + lines[end + 1:])
    return out + "\n" if text.endswith("\n") else out   # preserve trailing newline (git-clean)


# A link to a SIBLING note — `[x](x.md)` or `[x](./x.md)` — is what marks a table as the KB index.
# A link that climbs out (`../../docs/guide.md`) marks a table of other docs, which must not get
# KB rows appended to it.
_SIBLING_NOTE_LINK = re.compile(r"\]\((?:\./)?[^/()\s]+\.md\)")


def insert_into_note_table(text: str, rows: list[str]) -> str:
    """Append ``rows`` to the first table that already links sibling KB notes, whatever its heading.

    The fallback for a DOC-MAP written by hand before the scaffold existed. Found 2026-09-10 in
    a consumer repo: a working 15-row table with no ``## Knowledge base`` heading, invisible to
    ``insert_table_rows``, so every new note had to be indexed by hand. Returns ``text`` unchanged
    when no such table exists. Pure.
    """
    if not rows:
        return text
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].strip().startswith("|"):
            i += 1
            continue
        start = i
        while i < len(lines) and lines[i].strip().startswith("|"):
            i += 1
        end = i - 1
        if end - start < 1 or set(lines[start + 1].strip()) - set("|-: "):
            continue                                      # no |---| separator: not a table
        first_cells = [r.split("|")[1] for r in lines[start + 2:end + 1] if r.count("|") > 1]
        if any(_SIBLING_NOTE_LINK.search(c) for c in first_cells):
            head = lines[start:start + 2]
            body = [b for b in lines[start + 2:end + 1] if not _is_placeholder_row(b)]
            out = "\n".join(lines[:start] + head + body + rows + lines[end + 1:])
            return out + "\n" if text.endswith("\n") else out
    return text


def build_docmap(root: Path, project_name: str = "project") -> str:
    """Full DOC-MAP text for a fresh repo: scaffold + discovered reference docs + existing KB notes.

    The scaffold names the artifact dir this repo actually uses, so an unmigrated repo's map doesn't
    tell readers to look in a `.caddis/kb/` that isn't there."""
    text = _DOCMAP_SCAFFOLD.replace("{name}", project_name)
    text = text.replace("{artifact_dir}", artifact_root(root).name)
    text = insert_table_rows(text, "Knowledge base", kb_note_rows(root))
    text = insert_table_rows(text, "Other key", reference_rows(root))
    return text


def dangling_as_written(text: str, doc_map_file: Path, root: Path) -> list[str]:
    """As-written ``.md`` link targets in ``text`` whose resolved file is missing on disk (sorted).

    Returned verbatim (not root-relative) so a row can be matched and removed as-written by
    :func:`remove_rows_with_targets`.
    """
    return sorted(
        t for t in extract_docmap_entries(text)
        if not (root / _to_root_relative(t, doc_map_file, root)).exists()
    )


def _dangling_rootrel(text: str, doc_map_file: Path, root: Path) -> list[str]:
    """Repo-root-relative ``.md`` links in ``text`` whose file is missing on disk (sorted)."""
    ents = {_to_root_relative(t, doc_map_file, root) for t in extract_docmap_entries(text)}
    return sorted(e for e in ents if not (root / e).exists())


def remove_rows_with_targets(text: str, targets: list[str]) -> str:
    """Drop markdown table rows whose link points at any of ``targets`` (as-written). Pure.

    Only ``|``-delimited rows are removed (the index table itself) — prose links are left alone.
    Tolerates a leading ``./`` in the written link, and preserves a trailing newline.
    """
    if not targets:
        return text
    tset = set(targets)

    def _links_dangling(line: str) -> bool:
        return line.lstrip().startswith("|") and any(
            f"]({t})" in line or f"](./{t})" in line for t in tset
        )

    kept = [ln for ln in text.splitlines() if not _links_dangling(ln)]
    out = "\n".join(kept)
    return out + "\n" if text.endswith("\n") else out


def _atomic_write(path: Path, text: str) -> bool:
    """Write ``text`` via a same-dir, per-process temp file + atomic replace. Returns True on success.

    A crash mid-write can't leave a truncated DOC-MAP. The temp name
    is PID-tagged so two concurrent runs don't fight over one temp. Returns **False (never raises)** if
    the target is locked — on Windows an open editor / AV can hold it — so a maintenance run degrades to
    a clear message instead of a stack trace.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(path)
        return True
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def reindex(
    root: Path, project_name: str = "project", write: bool = True, prune: bool = False
) -> tuple[bool, list[str]]:
    """Create a missing DOC-MAP, index un-indexed KB notes, and (with ``prune``) drop dangling rows.

    Returns ``(changed, summary_lines)``. Indexing is additive (never deletes). ``prune`` is the
    explicit, destructive opt-in that removes index ROWS linking to now-missing files. The summary
    reports **only what actually landed** — a prose dangling link (not a table row) or a missing
    Knowledge-base table is reported as still-broken, never as done. Without ``prune``, dangling links
    are only *reported*.
    """
    root = Path(root)
    doc_map = doc_map_path(root)
    doc_map_rel = doc_map.relative_to(root).as_posix()
    if not doc_map.exists():
        text = build_docmap(root, project_name)
        if write and not _atomic_write(doc_map, text):
            return False, [f"could not create {doc_map_rel} (target locked?) — no changes made"]
        return True, [f"created {doc_map_rel} ({text.count('](')} link(s) pre-indexed)"]

    original = doc_map.read_text(encoding="utf-8")
    entries = {_to_root_relative(t, doc_map, root) for t in extract_docmap_entries(original)}
    governed = _governed_docs(root, GOVERNED_GLOBS) - {doc_map.relative_to(root).as_posix()}
    existing = {e for e in entries if (root / e).exists()}
    orphans, dangling = docmap_issues(entries, governed, existing)

    summary: list[str] = []
    updated = original

    # Index orphan KB notes (additive). Report success ONLY if the rows actually landed — insert is a
    # no-op when the "Knowledge base" heading/table is absent, and we must not claim work we didn't do.
    if orphans:
        new_rows = kb_note_rows(root, entries)
        after = insert_table_rows(updated, "Knowledge base", new_rows)
        if after == updated:
            after = insert_into_note_table(updated, new_rows)   # a hand-made map, no heading
        if after != updated:
            updated = after
            summary.append(f"indexed {len(orphans)} KB note(s): " + ", ".join(orphans))
        else:
            summary.append(f"could not index {len(orphans)} note(s) — no 'Knowledge base' table found: "
                           + ", ".join(orphans))

    # Dangling links. --prune removes only table ROWS; a dangling link in prose survives, so report
    # what was actually pruned vs. what remains — never claim the gate is clean when it isn't.
    if dangling:
        if prune:
            updated = remove_rows_with_targets(updated, dangling_as_written(updated, doc_map, root))
            remaining = _dangling_rootrel(updated, doc_map, root)
            pruned = [d for d in dangling if d not in remaining]
            if pruned:
                summary.append(f"pruned {len(pruned)} dangling link(s): " + ", ".join(pruned))
            if remaining:
                summary.append(f"{len(remaining)} dangling link(s) remain (in prose, not a table row) "
                               "— fix by hand: " + ", ".join(remaining))
        else:
            summary.append(f"{len(dangling)} dangling link(s) to fix (run --prune to remove): "
                           + ", ".join(dangling))

    changed = updated != original
    if changed and write and not _atomic_write(doc_map, updated):
        return False, summary + ["WARNING: could not write DOC-MAP (target locked?) — changes NOT saved"]
    if not summary:
        summary.append("DOC-MAP.md already in sync — nothing to do.")
    return changed, summary


def run(root: Path, check: bool) -> int:
    root = Path(root)
    # Optional per-repo overrides ([doc_coverage] in <artifact-dir>/config.toml); defaults otherwise.
    cfg = load_config(root, "doc_coverage")
    route_tree = root / get_str(cfg, "route_tree", DEFAULT_ROUTE_TREE)
    page_guide = root / get_str(cfg, "page_guide", DEFAULT_PAGE_GUIDE)
    doc_map = doc_map_path(root)
    # agents_md_budget is the current key; claude_md_budget is the accepted back-compat alias.
    budget = get_int(cfg, "agents_md_budget", get_int(cfg, "claude_md_budget", CLAUDE_MD_BUDGET))
    ignore = frozenset(get_str_list(cfg, "ignore_routes", list(IGNORE_ROUTES)))

    hard_failures: list[str] = []
    warnings: list[str] = []

    # 1. Page-guide route coverage. Skip SILENTLY when either input is absent — a backend-only
    #    repo has no route tree and must not be nagged (inversion vs the ported reference impl).
    if route_tree.exists() and page_guide.exists():
        missing, extra = route_coverage_gaps(
            route_tree.read_text(encoding="utf-8"),
            page_guide.read_text(encoding="utf-8"),
            ignore=ignore,
        )
        if missing:
            hard_failures.append("UI_PAGE_GUIDE.md missing route(s): " + ", ".join(missing))
        if extra:
            warnings.append("UI_PAGE_GUIDE.md documents route(s) not in code: " + ", ".join(extra))

    # 2. Doc-map integrity. Skip when the doc-map is absent — a repo without a KB is fine, NOT a
    #    hard failure (inversion vs the ported reference impl, which failed here). Links are written
    #    relative to the doc-map's own location; normalise to repo-root-relative before comparing.
    if doc_map.exists():
        raw = extract_docmap_entries(doc_map.read_text(encoding="utf-8"))
        entries = {_to_root_relative(target, doc_map, root) for target in raw}
        governed = _governed_docs(root, GOVERNED_GLOBS) - {doc_map.relative_to(root).as_posix()}
        existing = {e for e in entries if (root / e).exists()}
        orphans, dangling = docmap_issues(entries, governed, existing)
        if dangling:
            hard_failures.append("DOC-MAP.md links to missing file(s): " + ", ".join(dangling))
        if orphans:
            warnings.append("DOC-MAP.md does not index governed doc(s): " + ", ".join(orphans))

    # 3. Rules-file budget (warning only) — AGENTS.md (+ its CLAUDE.md shim), or CLAUDE.md pre-migration.
    for name, n in oversize_files(_rules_md_lengths(root), budget):
        warnings.append(f"{name} is {n} lines (> {budget} budget)")

    # 4. OKF v0.3 trust signals (warning only, and only when a field is PRESENT and malformed).
    #    Never a hard failure and never reported for an absent field — the trust signals are
    #    recommended, not required, so a pre-v0.2 repo produces exactly zero output here.
    for rel, issues in scan_trust_signals(root):
        for issue in issues:
            warnings.append(f"{rel}: {issue}")

    for rel, notes in scan_trust_signals(root, trust_signal_info):
        for note in notes:
            print(f"  info: {rel}: {note}")

    for w in warnings:
        print(f"  warning: {w}")

    if hard_failures:
        print("\nDoc coverage check FAILED:")
        for f in hard_failures:
            print(f"  - {f}")
        print("\nFix: add the missing page(s) to UI_PAGE_GUIDE.md / index them in DOC-MAP.md.")
        return 1 if check else 0

    # Quiet on success in gate mode (no noise); give the human a confirmation otherwise.
    if not check:
        print("Doc coverage OK." if not warnings else "\nDoc coverage OK (warnings above).")
    return 0


def run_reindex(root: Path, prune: bool = False) -> int:
    """Run the reindex, print its summary, and return the exit code.

    Non-zero when any part of the work was NOT done — a note it could not index, or a DOC-MAP it
    could not write. Until 2026-09-10 this always exited 0, so a partial success looked exactly
    like a full one and a repo could sit with unindexed notes indefinitely.
    """
    root = Path(root)
    _changed, summary = reindex(root, root.name, prune=prune)
    for line in summary:
        print(f"[kb] {line}")
    return 1 if any(s.startswith(("could not", "WARNING")) for s in summary) else 0


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows cp1252 can't encode some doc names
    parser = argparse.ArgumentParser(
        description="Verify reference docs cover the live app; exit non-zero on hard drift.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Gate mode: exit non-zero on a hard failure (missing route / dangling link).",
    )
    parser.add_argument(
        "--reindex",
        action="store_true",
        help="Create a missing DOC-MAP or index un-indexed KB notes (additive; writes the file).",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="With reindex: also REMOVE index rows that link to missing files (destructive; opt-in).",
    )
    args = parser.parse_args()
    root = _repo_root()
    # Reindex/prune are maintenance actions (the `/kb` command drives them), not a gate — but they
    # still exit non-zero when part of the work could not be done.
    if args.reindex or args.prune:
        sys.exit(run_reindex(root, prune=args.prune))
    # Resolve the repo root from git (cwd fallback) — the pre-push gate runs from the repo root,
    # so this is correct wherever the checker is copied. Tests call run() with an explicit root.
    sys.exit(run(root, args.check))


if __name__ == "__main__":
    main()
