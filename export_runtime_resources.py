from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import caddis_frontmatter
except ModuleNotFoundError as exc:
    if exc.name != "caddis_frontmatter":
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent / "claude-harness" / "scripts"))
    import caddis_frontmatter

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_MANIFEST_PATH = PROJECT_ROOT / ".github" / "runtime-targets.json"

TOOL_MAP: dict[str, list[str]] = {
    "read": ["Read", "Glob"],
    "search": ["Grep"],
    "edit": ["Edit", "Write", "MultiEdit"],
    "execute": ["Bash"],
    "web": ["WebSearch", "WebFetch"],
    "problems": [],
    "testFailure": [],
    "changes": [],
}


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    """Load the runtime export manifest."""
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def ensure_clean_dir(path: Path) -> None:
    """Recreate a directory from scratch."""
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


CACHE_DIR_NAMES = {"__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".coverage", "htmlcov"}

# Vendored binary assets that NOTHING in the pool references, and that dominate the shipped
# payload. Measured 2026-08-27: `canvas-fonts/` alone is 81 files and 5.16 MB — 42% of
# everything `npm i -g @caddis/cli` downloads — and a grep across the whole pool for
# `canvas-fonts` or any bundled `.ttf` returns ZERO hits. The only .ttf references anywhere
# are to SYSTEM fonts (C:\Windows\Fonts, /System/Library/Fonts) in an unrelated skill.
#
# Excluded at EXPORT, deliberately NOT deleted from the pool: canvas-design is vendored
# Apache-2.0 from upstream, and deleting its assets would fight the next re-sync. The pool
# stays a faithful copy; the bundle stops carrying what nothing asks for.
#
# If a skill ever DOES need a bundled font, delete its entry here rather than working around
# it — and say in the skill which file it loads, so the reference check can see it.
UNREFERENCED_ASSET_DIRS = {"canvas-fonts"}


@dataclass
class ExportStats:
    profile: str
    files_copied: int = 0
    skipped_by_reason: dict[str, int] = field(default_factory=dict)
    # Hard errors that make the export fail-closed (missing declared sources,
    # phantom skills in a roster). Distinct from skips, which are expected.
    errors: list[str] = field(default_factory=list)

    def bump_skip(self, reason: str, count: int = 1) -> None:
        self.skipped_by_reason[reason] = self.skipped_by_reason.get(reason, 0) + count

    def add_error(self, message: str) -> None:
        self.errors.append(message)


def _ignore_caches(_dir: str, names: list[str]) -> list[str]:
    """shutil.copytree ignore callable that drops Python cache dirs at every depth."""
    return [n for n in names if n in CACHE_DIR_NAMES]


def _glob_excluded(rel_path: Path, patterns: list[str]) -> bool:
    """True if `rel_path` (relative to the copy source) matches any glob in `patterns`.

    Patterns are POSIX-style and matched with fnmatch. A pattern ending in `/**`
    also matches the directory itself (not just its contents), so `tests/**`
    excludes the `tests` directory AND everything under it — fnmatch alone would
    only match children, since `**` still requires the literal `/` that follows.
    """
    if not patterns:
        return False
    rel_posix = rel_path.as_posix()
    for pattern in patterns:
        if pattern.endswith("/**"):
            prefix = pattern[:-3]
            if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
                return True
            continue
        if fnmatch.fnmatch(rel_posix, pattern):
            return True
    return False


def copy_tree(
    source: Path,
    destination: Path,
    excluded_names: set[str] | None = None,
    included_names: set[str] | None = None,
    depth2_included: dict[str, set[str]] | None = None,
    depth2_excluded: set[str] | None = None,
    stats: ExportStats | None = None,
    exclude: list[str] | None = None,
) -> int:
    """Copy a directory tree with optional top-level and depth-2 allow/deny lists.

    included_names:   allowlist at depth 0 (direct children of source).
    depth2_included:  per-category allowlist at depth 1.  A dict mapping
                      category-name → set of allowed item names.  Categories
                      absent from the dict are excluded entirely when the dict
                      is provided (i.e. it is a full allowlist across categories).
    depth2_excluded:  category-agnostic denylist at depth 1 — skill names to skip
                      regardless of category.  Used by the extras bundle, which copies
                      everything-minus-core (no allowlist, just a denylist of the core).
    exclude:          glob patterns (POSIX, relative to `source`) skipped at any depth,
                      e.g. `tests/**` drops a `tests/` dir and everything under it.
    """
    excluded_names = excluded_names or set()
    included_names = included_names or set()
    exclude = exclude or []
    destination.mkdir(parents=True, exist_ok=True)
    copied_files = 0

    for root_str, dirs, files in os.walk(source):
        root = Path(root_str)
        rel_root = root.relative_to(source)
        depth = 0 if rel_root == Path(".") else len(rel_root.parts)
        is_depth0 = depth == 0
        is_depth1 = depth == 1
        depth1_category = rel_root.parts[0] if is_depth1 else None

        kept_dirs: list[str] = []
        for d in dirs:
            if d in CACHE_DIR_NAMES:
                if stats is not None:
                    stats.bump_skip("cache_dir")
                continue
            # Unreferenced vendored assets — see UNREFERENCED_ASSET_DIRS. Any depth: these
            # sit under a skill, not at the top level.
            if d in UNREFERENCED_ASSET_DIRS:
                if stats is not None:
                    stats.bump_skip("unreferenced_asset_dir")
                continue
            # exclude: glob patterns relative to source, matched at any depth
            if exclude and _glob_excluded(rel_root / d, exclude):
                if stats is not None:
                    stats.bump_skip("excluded_glob")
                continue
            # depth-0: top-level included_names allowlist
            if is_depth0 and included_names and d not in included_names:
                if stats is not None:
                    stats.bump_skip("not_included")
                continue
            # depth-0: top-level excluded_names
            if is_depth0 and d in excluded_names:
                if stats is not None:
                    stats.bump_skip("excluded_name")
                continue
            # depth-0: depth2_included acts as category allowlist
            if is_depth0 and depth2_included is not None and d not in depth2_included:
                if stats is not None:
                    stats.bump_skip("not_included")
                continue
            # depth-1: per-category skill allowlist
            if is_depth1 and depth2_included is not None and depth1_category is not None:
                category_filter = depth2_included.get(depth1_category)
                if category_filter is not None and d not in category_filter:
                    if stats is not None:
                        stats.bump_skip("not_included")
                    continue
            # depth-1: category-agnostic skill denylist (extras = everything minus core)
            if is_depth1 and depth2_excluded and d in depth2_excluded:
                if stats is not None:
                    stats.bump_skip("excluded_skill")
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs

        for filename in files:
            if filename in CACHE_DIR_NAMES:
                if stats is not None:
                    stats.bump_skip("cache_file")
                continue
            if exclude and _glob_excluded(rel_root / filename, exclude):
                if stats is not None:
                    stats.bump_skip("excluded_glob")
                continue
            if is_depth0 and included_names and filename not in included_names:
                if stats is not None:
                    stats.bump_skip("not_included")
                continue
            if is_depth0 and filename in excluded_names:
                if stats is not None:
                    stats.bump_skip("excluded_name")
                continue
            if is_depth0 and depth2_included is not None and filename not in depth2_included:
                # depth2_included is a directory-level allowlist — never filter root files
                pass
            if is_depth1 and depth2_included is not None and depth1_category is not None:
                category_filter = depth2_included.get(depth1_category)
                if category_filter is not None and filename not in category_filter:
                    if stats is not None:
                        stats.bump_skip("not_included")
                    continue

            src_file = root / filename
            dest_dir = destination / rel_root
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest_dir / filename)
            copied_files += 1

    return copied_files


def copy_file(source: Path, destination: Path) -> int:
    """Copy a single file, creating parent directories when necessary."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return 1


def private_skills(manifest: dict[str, Any]) -> set[str]:
    """Skill names and categories that a denylist holds back and no roster ships.

    The extras denylist names the core skills (they ship in core) and the private ones (they ship
    nowhere). Taking away every name a roster includes leaves only the private ones."""
    denied: set[str] = set()
    shipped: set[str] = set()
    for target in manifest.get("targets", []):
        for copy_spec in target.get("copies", []):
            denied |= set(copy_spec.get("excluded_skills", []))
            for skills in (copy_spec.get("included_skills") or {}).values():
                shipped |= set(skills)
    return denied - shipped


def _build_reference():
    """scripts/build_reference.py as a module: one module object per process."""
    name = "build_reference"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / "scripts" / "build_reference.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load scripts/build_reference.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def write_guide_data(destination: Path, manifest: dict[str, Any]) -> None:
    """Write the hub guide data (build_reference.guide_json) as JSON, without private skills."""
    data = _build_reference().guide_json()
    hidden = private_skills(manifest)
    data["skills"] = [
        s for s in data["skills"] if s["name"] not in hidden and s["category"] not in hidden
    ]
    data["counts"]["skills"] = len(data["skills"])
    data["counts"]["core"] = sum(1 for s in data["skills"] if s["core"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def flatten_skill_tree(skills_dir: Path, stats: ExportStats | None = None) -> int:
    """Collapse skills/<category>/<skill>/ → skills/<skill>/ for plugin discovery.

    Claude Code discovers plugin skills at skills/<name>/SKILL.md (flat, one level deep).
    The pool is organized by category, so each skill dir is lifted up one level and the
    now-empty category dir is dropped. Top-level files (e.g. _registry.md) are left in
    place. A category child that is NOT a leaf skill (no SKILL.md of its own — e.g. a
    nested skill *bundle*) is left where it is; such bundles must be kept out of the
    roster since they don't fit the flat model. Returns the number of skills moved.
    """
    if not skills_dir.exists():
        return 0
    moved = 0
    for category in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        for skill in sorted(p for p in category.iterdir() if p.is_dir()):
            if not (skill / "SKILL.md").is_file():
                continue  # not a leaf skill (bundle) — leave for roster exclusion
            target = skills_dir / skill.name
            if target.exists():
                raise ValueError(
                    f"flatten_skills: name collision '{skill.name}' in {skills_dir}"
                )
            shutil.move(str(skill), str(target))
            moved += 1
        leftover = list(category.iterdir())
        if not leftover:
            category.rmdir()
        elif stats is not None:
            stats.bump_skip("flatten_left_nonempty")
    return moved


def convert_tools_to_claude_format(copilot_tools: list[str]) -> str:
    """Map Copilot tool names to Claude agent tool names."""
    claude_tools: list[str] = []

    for tool in copilot_tools:
        normalized = tool.strip()
        if "/" in normalized:
            continue
        for mapped in TOOL_MAP.get(normalized, []):
            if mapped and mapped not in claude_tools:
                claude_tools.append(mapped)

    if not claude_tools:
        # No mapped tools → default read-only. NEVER implicitly grant Bash (shell):
        # a Copilot agent that never declared 'execute' must not silently gain
        # arbitrary command execution on conversion. Explicit 'execute' still maps
        # to Bash above.
        claude_tools = ["Read", "Grep", "Glob"]

    return ", ".join(claude_tools)


def split_frontmatter(text: str) -> tuple[str, str]:
    """Split a markdown file into frontmatter and body."""
    if not text.startswith("---"):
        return "", text

    closing_index = text.find("\n---", 3)
    if closing_index == -1:
        return "", text

    frontmatter = text[4:closing_index]
    body = text[closing_index + 4 :].lstrip("\n")
    return frontmatter, body


def extract_simple_frontmatter(frontmatter: str) -> dict[str, str]:
    """Extract simple frontmatter key/value pairs without a YAML dependency."""
    parsed = caddis_frontmatter.parse(f"---\n{frontmatter}\n---\n")
    # Callers format these as text; a nested map or list collapses to "" as it did before.
    return {key: value if isinstance(value, str) else "" for key, value in parsed.items()}


def extract_tools(frontmatter: str) -> list[str]:
    """Extract tools from a one-line list in frontmatter."""
    for line in frontmatter.splitlines():
        if not line.startswith("tools:"):
            continue
        raw = line.split("[", 1)[-1].rsplit("]", 1)[0]
        return [item.strip().strip('"').strip("'") for item in raw.split(",") if item.strip()]
    return []


def convert_agent_to_claude(source_file: Path, destination_file: Path) -> None:
    """Convert a Copilot .agent.md file into Claude-compatible agent markdown."""
    content = source_file.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(content)
    data = extract_simple_frontmatter(frontmatter)
    claude_tools = convert_tools_to_claude_format(extract_tools(frontmatter))

    lines = [
        "---",
        f"name: {data.get('name', source_file.stem)}",
        f'description: {json.dumps(data.get("description", ""))}',
        f'tools: {json.dumps(claude_tools)}',
        "---",
        "",
        body,
    ]
    destination_file.parent.mkdir(parents=True, exist_ok=True)
    destination_file.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def convert_instruction_to_rule(source_file: Path, destination_file: Path) -> None:
    """Convert a Copilot instruction file into a Claude rules file."""
    content = source_file.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(content)
    data = extract_simple_frontmatter(frontmatter)
    description = data.get("description", "")
    globs = data.get("applyTo", "**")

    lines = [
        "---",
        f'description: {json.dumps(description)}',
        f'globs: [{json.dumps(globs)}]',
        "---",
        "",
        body,
    ]
    destination_file.parent.mkdir(parents=True, exist_ok=True)
    destination_file.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _normalize_paths(paths: list[str]) -> set[str]:
    """Normalize manifest path entries to forward-slash relative form."""
    return {p.replace("\\", "/").strip("/") for p in paths if p}


def write_plugin_manifests(bundle_root: Path, plugin_dir: Path, target: dict[str, Any]) -> None:
    """Emit the plugin + marketplace manifests for a plugin-shaped target.

    Two-level layout: `marketplace.json` lives at the bundle root (which becomes the host
    repo root after publish), and the plugin itself — including `plugin.json` — lives in a
    subdirectory (`plugin/`). The marketplace's `plugin_source` points at that subdir. This
    is required because the host repo (caddis-plugin) carries other content, so the plugin cannot
    occupy the repo root with `source: "."`.
    """
    plugin = target.get("plugin")
    if not plugin:
        return
    plugin_meta = plugin_dir / ".claude-plugin"
    plugin_meta.mkdir(parents=True, exist_ok=True)
    plugin_manifest = {k: v for k, v in plugin.items() if v not in (None, "", [], {})}
    (plugin_meta / "plugin.json").write_text(
        json.dumps(plugin_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    mkt = target.get("marketplace")
    if mkt:
        mkt_meta = bundle_root / ".claude-plugin"
        mkt_meta.mkdir(parents=True, exist_ok=True)
        marketplace_manifest: dict[str, Any] = {"name": mkt["name"], "owner": mkt["owner"]}
        if mkt.get("description"):
            marketplace_manifest["description"] = mkt["description"]
        # A marketplace may list multiple plugins explicitly (core + extras). When the
        # manifest provides a `plugins` array, ship it verbatim; otherwise fall back to a
        # single entry built from this target's plugin block.
        if mkt.get("plugins"):
            marketplace_manifest["plugins"] = mkt["plugins"]
        else:
            marketplace_manifest["plugins"] = [
                {
                    "name": plugin["name"],
                    "source": mkt.get("plugin_source", "./plugin"),
                    "description": plugin.get("description", ""),
                }
            ]
        (mkt_meta / "marketplace.json").write_text(
            json.dumps(marketplace_manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def _canonical_plugin_version(manifest: dict[str, Any], plugin_name: str | None = None) -> str:
    """The single-source plugin version — the SAME-NAMED Claude plugin's version (bumped by
    sync.ps1), so one manifest bump propagates to every plugin-shaped target: `caddis` follows
    the `claude` target, `caddis-extras` follows `claude-extras`. Without the name match the
    extras agy plugin would wrongly inherit the core version (the first versioned target).
    Falls back to the first versioned target when no name matches."""
    fallback = ""
    for t in manifest.get("targets", []):
        plugin = t.get("plugin") or {}
        ver = plugin.get("version")
        if not ver:
            continue
        if plugin_name and plugin.get("name") == plugin_name:
            return ver
        if not fallback:
            fallback = ver
    return fallback or "0.0.0"


_AGY_DROP_AGENT_KEYS = re.compile(r"^\s*(tools|model|color)\s*:", re.IGNORECASE)
# The agy 1.6.4 names of the Claude Code tools an agent file may list. Another tool name stops the build.
_AGY_TOOLS = {"Read": "read_file", "Grep": "read_file", "Glob": "read_file", "Edit": "edit_file", "Write": "write_file",
              "Bash": "run_command, manage_task"}


def strip_agent_frontmatter_for_agy(agents_dir: Path) -> int:
    """Drop the Claude-only keys `tools`, `model` and `color` from the plugin's agent files, and write `tools` again
    with the agy names. Returns the count adjusted. agy 1.6.4 wants a YAML list there: it skips the whole agent when
    `tools` is a comma string, and an agent with no `tools` cannot write or run. The agent keeps what its Claude file
    grants, in the order read, edit, write, run, so a review agent never gets a write tool."""
    if not agents_dir.is_dir():
        return 0
    n = 0
    for md in sorted(agents_dir.glob("*.md")):
        lines = md.read_text(encoding="utf-8").splitlines(keepends=True)
        if not lines or lines[0].strip() != "---":
            continue
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is None:
            continue
        kept = [lines[0]] + [ln for ln in lines[1:end] if not _AGY_DROP_AGENT_KEYS.match(ln)] + lines[end:]
        claude = extract_simple_frontmatter("".join(lines[1:end])).get("tools", "")
        granted = {_AGY_TOOLS[t.strip()] for t in claude.split(",") if t.strip()}
        if granted:
            kept.insert(1, f"tools: [{', '.join(t for t in dict.fromkeys(_AGY_TOOLS.values()) if t in granted)}]\n")
        if kept != lines:
            md.write_text("".join(kept), encoding="utf-8")
            n += 1
    return n


def convert_commands_to_skills(commands_dir: Path, skills_dir: Path) -> int:
    """agy's runtime only discovers skills at ``skills/<name>/SKILL.md`` (name+description BOTH required);
    it never ingests ``commands/*.md`` — the install "N converted to skills" line is a count message only,
    verified empirically on agy 1.1.7 (a command surfaces only once relocated to ``skills/`` AND given a
    ``name:``; adding ``name:`` while it stays in ``commands/`` does nothing). Reshape each command into
    ``skills/<stem>/SKILL.md`` with an injected ``name: <stem>`` (agy has no command concept, so caddis
    commands surface AS skills, like the rest), then drop the now-dead ``commands/`` dir. Runs on any bundle whose
    target sets `commands_as_skills: true` — agy and Codex both, since neither has a command
    concept — Claude Code keeps consuming ``commands/*.md`` unchanged. Fails closed on a name
    collision with an existing skill. Returns the count converted."""
    if not commands_dir.is_dir():
        return 0
    n = 0
    for md in sorted(commands_dir.glob("*.md")):
        frontmatter, body = split_frontmatter(md.read_text(encoding="utf-8"))
        desc = extract_simple_frontmatter(frontmatter).get("description", "").strip()
        rendered_desc = json.dumps(desc) if ": " in desc else desc
        dest = skills_dir / md.stem / "SKILL.md"
        if dest.exists():
            raise ValueError(
                f"agy command->skill collision: skills/{md.stem}/SKILL.md already exists (command {md.name})"
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f"---\nname: {md.stem}\ndescription: {rendered_desc}\n---\n\n{body}", encoding="utf-8")
        n += 1
    shutil.rmtree(commands_dir)
    return n


def write_agy_plugin_manifest(
    workspace_root: Path, target: dict[str, Any], manifest: dict[str, Any]
) -> None:
    """Emit an Antigravity (`agy`) plugin.json at the plugin ROOT (agy 1.1.5 contract — NOT the
    Claude `.claude-plugin/` layout). Required keys: name, version. See
    docs/analysis/antigravity-plugin-contract.md. Version single-sourced from the claude plugin."""
    spec = target.get("agy_plugin")
    if not spec:
        return
    plugin = {
        "name": spec["name"],
        "version": spec.get("version") or _canonical_plugin_version(manifest, spec["name"]),
    }
    if spec.get("description"):
        plugin["description"] = spec["description"]
    workspace_root.mkdir(parents=True, exist_ok=True)
    (workspace_root / "plugin.json").write_text(
        json.dumps(plugin, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def write_bundle_registry(skills_dir: Path, category_map: dict[str, str] | None = None) -> int:
    """Regenerate _registry.md from the skills actually present in the bundle.

    Self-contained (no pool manifest dependency) so the shipped subset's registry matches
    what was exported, not the full 133-skill pool. Handles both the categorized layout
    (skills/<category>/<skill>/SKILL.md) and the flattened plugin layout
    (skills/<skill>/SKILL.md) — for the latter the category comes from `category_map`
    (skill-name → category), defaulting to "general". Returns the number of rows written.
    """
    if not skills_dir.exists():
        return 0
    category_map = category_map or {}
    by_category: dict[str, list[tuple[str, str, str]]] = {}
    for skill_md in sorted(skills_dir.rglob("SKILL.md")):
        rel = skill_md.relative_to(skills_dir)
        if len(rel.parts) < 2:
            continue
        name_dir = rel.parts[-2]
        if len(rel.parts) >= 3:
            category = rel.parts[0]            # categorized layout
        else:
            category = category_map.get(name_dir, "general")  # flattened layout
        frontmatter, _ = split_frontmatter(skill_md.read_text(encoding="utf-8"))
        data = extract_simple_frontmatter(frontmatter)
        name = data.get("name", name_dir)
        description = " ".join(data.get("description", "").split())
        display = " ".join(w.capitalize() for w in name.replace("-", " ").split())
        path = "/".join(rel.parts[:-1]) + "/"
        by_category.setdefault(category, []).append((display, path, description))

    lines = [
        "# Skills Registry",
        "",
        "> Bundle skill inventory generated from `SKILL.md` frontmatter for the shipped subset.",
        "> Load a skill by reading its `SKILL.md`.",
        "",
        "---",
        "",
        "## Skills by Category",
        "",
    ]
    count = 0
    for category in sorted(by_category):
        lines.append(f"### {category.capitalize()}")
        lines.append("")
        lines.append("| Skill | Path | When to Use |")
        lines.append("|-------|------|-------------|")
        for display, path, description in sorted(by_category[category]):
            lines.append(f"| {display} | `{path}` | {description} |")
            count += 1
        lines.append("")
    (skills_dir / "_registry.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return count


def _validate_skill_roster(
    source_skills: Path, roster: dict[str, set[str]]
) -> list[str]:
    """Return roster entries (category or skill) absent from ``source_skills``.

    A target's ``included_skills`` maps category → skill names. If a named category
    isn't a real directory, or a named skill isn't present under it, the roster is
    stale: the export would silently ship fewer skills than declared (as the `codex`
    target did with 5 renamed frontend skills). Callers treat any result as fatal.
    """
    problems: list[str] = []
    for category in sorted(roster):
        category_dir = source_skills / category
        if not category_dir.is_dir():
            problems.append(
                f"included_skills category '{category}' does not exist under "
                f"{source_skills.name}/"
            )
            continue
        present = {p.name for p in category_dir.iterdir() if p.is_dir()}
        for skill in sorted(roster[category]):
            if skill not in present:
                problems.append(f"included_skills skill '{category}/{skill}' does not exist")
    return problems


# `${VAR}`, `${VAR:-x}` and `$VAR`: the whole reference, so the sigil is never left behind.
_PLUGIN_ROOT_REF = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT(?::[-=+?][^}]*)?\}|\$CLAUDE_PLUGIN_ROOT\b")


def export_target(manifest: dict[str, Any], target: dict[str, Any]) -> ExportStats:
    """Export one runtime target from the canonical .github source."""
    canonical_root = PROJECT_ROOT / manifest["canonical_root"]
    output_root = PROJECT_ROOT / manifest["output_root"] / target["name"]
    workspace_root = output_root / target["workspace_root"]
    stats = ExportStats(profile=target["name"])
    # extra_roots: a target may pull some copies/files from a second source root
    # (e.g. the claude target sources agents/commands from `claude-harness/`, not `.github`).
    extra_roots: dict[str, Path] = {
        key: PROJECT_ROOT / rel for key, rel in target.get("extra_roots", {}).items()
    }

    def _base_root(spec: dict[str, Any]) -> Path:
        root_key = spec.get("root")
        if root_key:
            if root_key not in extra_roots:
                raise ValueError(
                    f"{target['name']}: copy/file references unknown root '{root_key}'"
                )
            return extra_roots[root_key]
        return canonical_root
    exclusion_cfg = manifest.get("exclusions", {})
    # A target may opt back into otherwise-private content (e.g. the personal `claude`
    # bundle includes vmie; a future public plugin target omits it). include_private
    # lifts the named items out of the global exclusions for THIS target only.
    include_private = set(target.get("include_private", []))
    skill_exclusions = set(exclusion_cfg.get("skills", [])) - include_private
    private_roots = set(exclusion_cfg.get("private_roots", [])) - include_private
    private_paths = _normalize_paths(exclusion_cfg.get("private_paths", []))

    ensure_clean_dir(output_root)

    for copy_spec in target.get("copies", []):
        source_rel = copy_spec["source"].replace("\\", "/").strip("/")
        if source_rel in private_paths or source_rel in private_roots:
            print(f"[SKIP] {target['name']}: copy '{source_rel}' is in exclusions")
            stats.bump_skip("private_path")
            continue
        source = _base_root(copy_spec) / copy_spec["source"]
        destination = workspace_root / copy_spec["destination"]
        excluded_names: set[str] = set(private_roots)
        included_names: set[str] = set(copy_spec.get("included_names", []))
        depth2_included: dict[str, set[str]] | None = None
        depth2_excluded: set[str] | None = None
        if source_rel == "skills":
            excluded_names |= skill_exclusions
            raw_skill_roster = copy_spec.get("included_skills")
            # A plugin target may reuse another target's roster (single source, no duplication):
            # `included_skills_from: <target-name>` pulls that target's skills-copy included_skills.
            if not raw_skill_roster and copy_spec.get("included_skills_from"):
                ref = copy_spec["included_skills_from"]
                ref_target = next((t for t in manifest.get("targets", []) if t["name"] == ref), None)
                if ref_target:
                    for cs in ref_target.get("copies", []):
                        if cs.get("source", "").replace("\\", "/").strip("/") == "skills" and cs.get("included_skills"):
                            raw_skill_roster = cs["included_skills"]
                            break
                if not raw_skill_roster:
                    stats.add_error(f"included_skills_from '{ref}' resolved no roster")
                    print(f"[FAIL] {target['name']}: included_skills_from '{ref}' resolved no roster")
            if raw_skill_roster:
                depth2_included = {cat: set(skills) for cat, skills in raw_skill_roster.items()}
            excluded_skills = set(copy_spec.get("excluded_skills", []))
            # An extras bundle may reuse another target's denylist (single source): the tail =
            # every pool skill EXCEPT the core. `excluded_skills_from: <target>` pulls that target's
            # excluded_skills (e.g. claude-extras' denylist) so core/extras stays one split.
            if not excluded_skills and copy_spec.get("excluded_skills_from"):
                ref = copy_spec["excluded_skills_from"]
                ref_target = next((t for t in manifest.get("targets", []) if t["name"] == ref), None)
                if ref_target:
                    for cs in ref_target.get("copies", []):
                        if cs.get("source", "").replace("\\", "/").strip("/") == "skills" and cs.get("excluded_skills"):
                            excluded_skills = set(cs["excluded_skills"])
                            break
                if not excluded_skills:
                    stats.add_error(f"excluded_skills_from '{ref}' resolved no denylist")
                    print(f"[FAIL] {target['name']}: excluded_skills_from '{ref}' resolved no denylist")
            if excluded_skills:
                depth2_excluded = excluded_skills
        excluded_names |= set(copy_spec.get("excluded_names", []))
        if not source.exists():
            stats.bump_skip("missing_source")
            stats.add_error(f"copy source '{source_rel}' does not exist")
            print(f"[FAIL] {target['name']}: copy source '{source_rel}' does not exist")
            continue
        # Fail-closed: a stale skill roster (names a skill/category not on disk)
        # would otherwise silently ship fewer skills than declared.
        if depth2_included is not None:
            for problem in _validate_skill_roster(source, depth2_included):
                stats.add_error(problem)
                print(f"[FAIL] {target['name']}: {problem}")
        stats.files_copied += copy_tree(
            source,
            destination,
            excluded_names=excluded_names,
            included_names=included_names,
            depth2_included=depth2_included,
            depth2_excluded=depth2_excluded,
            stats=stats,
            exclude=copy_spec.get("exclude"),
        )
        if copy_spec.get("flatten_skills"):
            flatten_skill_tree(destination, stats)

    for file_spec in target.get("files", []):
        source_rel = file_spec["source"].replace("\\", "/").strip("/")
        top = source_rel.split("/", 1)[0]
        if source_rel in private_paths or top in private_paths or top in private_roots:
            print(f"[SKIP] {target['name']}: file '{source_rel}' is in exclusions")
            stats.bump_skip("private_path")
            continue
        source = _base_root(file_spec) / file_spec["source"]
        destination = workspace_root / file_spec["destination"]
        if not source.exists():
            stats.bump_skip("missing_source")
            stats.add_error(f"file source '{source_rel}' does not exist")
            print(f"[FAIL] {target['name']}: file source '{source_rel}' does not exist")
            continue
        stats.files_copied += copy_file(source, destination)

    # The hub guide reads its data from a file beside the collector: an install has no source
    # pool for build_reference.py to scan, so the data is built here, from the source.
    guide_dest = target.get("guide_data")
    if guide_dest:
        try:
            write_guide_data(workspace_root / guide_dest, manifest)
            stats.files_copied += 1
        except Exception as exc:  # noqa: BLE001 - any failure is an export error, reported below
            stats.add_error(f"guide data '{guide_dest}' could not be built: {exc}")
            print(f"[FAIL] {target['name']}: guide data '{guide_dest}' could not be built: {exc}")

    for transform_spec in target.get("transforms", []):
        source_dir = canonical_root / transform_spec["source"]
        destination_dir = workspace_root / transform_spec["destination"]
        destination_dir.mkdir(parents=True, exist_ok=True)

        if transform_spec["type"] == "agents_to_claude":
            for source_file in source_dir.glob("*.agent.md"):
                destination_file = destination_dir / f"{source_file.stem.replace('.agent', '')}.md"
                convert_agent_to_claude(source_file, destination_file)
        elif transform_spec["type"] == "instructions_to_rules":
            for source_file in source_dir.glob("*.instructions.md"):
                destination_file = destination_dir / f"{source_file.stem.replace('.instructions', '')}.md"
                convert_instruction_to_rule(source_file, destination_file)
        else:
            raise ValueError(f"Unsupported transform type: {transform_spec['type']}")

    # Plugin packaging (Phase 4): emit .claude-plugin manifests + a bundle-scoped skill registry.
    # marketplace.json at the bundle root (output_root); plugin.json + content under workspace_root.
    if target.get("plugin"):
        # A plugin-shaped target may FOLLOW another plugin's version instead of storing its own.
        # sync.ps1 bumps by plugin NAME ("caddis", "caddis-extras"), so any other name would
        # never be bumped and would silently freeze — which is exactly what codex-plugin did.
        follows = target.get("version_follows")
        if follows:
            target["plugin"]["version"] = _canonical_plugin_version(manifest, follows)
        write_plugin_manifests(output_root, workspace_root, target)
        # Build a full skill→category map from the source pool so the flattened registry
        # keeps real categories (works for both allowlist and denylist rosters).
        cat_map: dict[str, str] = {}
        canonical_skills = canonical_root / "skills"
        if canonical_skills.exists():
            for cat_dir in canonical_skills.iterdir():
                if cat_dir.is_dir():
                    for sk in cat_dir.iterdir():
                        if sk.is_dir():
                            cat_map[sk.name] = cat_dir.name
        rows = write_bundle_registry(workspace_root / "skills", cat_map or None)
        if rows:
            stats.bump_skip("registry_rows_written", rows)

    # Antigravity (agy) plugin packaging: plugin.json at the plugin ROOT + a bundle-scoped registry.
    # Neither agy nor Codex has a command concept, so a bundle for either reshapes commands
    # into skills. Keyed on an explicit manifest flag rather than the target NAME, so adding a
    # third command-less runtime is a data change.
    if target.get("commands_as_skills"):
        n = convert_commands_to_skills(workspace_root / "commands", workspace_root / "skills")
        if n:
            print(f"[OK] {target['name']}: {n} command(s) reshaped into skills")

    # Codex and agy set NO plugin-root variable in shell commands — verified live: CLAUDE_PLUGIN_ROOT
    # and CADDIS_PLUGIN_ROOT are unset. Rewrite CLAUDE_PLUGIN_ROOT to the deterministic install
    # path, expanding {version} and keeping ${HOME} literal (bash and PowerShell both expand it).
    if target.get("plugin_root_path"):
        root = target["plugin_root_path"].replace("{version}", target.get("plugin", {}).get("version", ""))
        n = 0
        for md in (workspace_root / "skills").rglob("SKILL.md"):
            t = md.read_text(encoding="utf-8")
            if "CLAUDE_PLUGIN_ROOT" in t:
                # `${VAR}`, `${VAR:-x}` and `$VAR` become the path whole; a bare mention in prose
                # follows. Folding the sigil into the pattern keeps `$VAR` from becoming `$${HOME}`.
                new_t = _PLUGIN_ROOT_REF.sub(lambda _m: root, t)
                new_t = new_t.replace("CLAUDE_PLUGIN_ROOT", root)
                md.write_text(new_t, encoding="utf-8")
                n += 1
        if n:
            print(f"[OK] {target['name']}: CLAUDE_PLUGIN_ROOT -> {root} in {n} skill(s)")

    if target.get("agy_plugin"):
        write_agy_plugin_manifest(workspace_root, target, manifest)
        strip_agent_frontmatter_for_agy(workspace_root / "agents")
        cat_map = {}
        canonical_skills = canonical_root / "skills"
        if canonical_skills.exists():
            for cat_dir in canonical_skills.iterdir():
                if cat_dir.is_dir():
                    for sk in cat_dir.iterdir():
                        if sk.is_dir():
                            cat_map[sk.name] = cat_dir.name
        rows = write_bundle_registry(workspace_root / "skills", cat_map or None)
        if rows:
            stats.bump_skip("registry_rows_written", rows)

    return stats


def _select_targets(manifest: dict[str, Any], profiles: list[str] | None) -> list[dict[str, Any]]:
    targets = manifest["targets"]
    if not profiles:
        return targets
    requested = {p.strip() for p in profiles if p and p.strip()}
    selected = [t for t in targets if t.get("name") in requested]
    if len(selected) != len(requested):
        known = {t.get("name") for t in targets}
        missing = sorted(requested - known)
        raise ValueError(f"Unknown profile(s): {', '.join(missing)}; known: {', '.join(sorted(known))}")
    return selected


def _print_report(all_stats: list[ExportStats]) -> None:
    print("\n=== Export report ===")
    for stats in all_stats:
        print(f"profile={stats.profile}")
        print(f"  files_copied: {stats.files_copied}")
        if stats.skipped_by_reason:
            print("  skipped:")
            for reason, count in sorted(stats.skipped_by_reason.items()):
                print(f"    - {reason}: {count}")
        else:
            print("  skipped: none")
        if stats.errors:
            print("  errors:")
            for err in stats.errors:
                print(f"    - {err}")
        else:
            print("  errors: none")


def main() -> int:
    """Build runtime-specific resource exports from the canonical .github source."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to the runtime export manifest.",
    )
    parser.add_argument(
        "--profile",
        action="append",
        help="Export only the named profile(s). Repeat the flag to select multiple.",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="Print per-profile export counts, skip counts, and dependency errors.",
    )
    args = parser.parse_args()

    manifest = load_manifest(args.manifest)
    exclusion_cfg = manifest.get("exclusions", {})
    forbidden_names = set(exclusion_cfg.get("private_roots", [])) | set(
        exclusion_cfg.get("skills", [])
    ) | _normalize_paths(exclusion_cfg.get("private_paths", []))

    all_stats: list[ExportStats] = []
    try:
        selected_targets = _select_targets(manifest, args.profile)
    except ValueError as exc:
        print(f"[FAIL] {exc}")
        return 1

    for target in selected_targets:
        stats = export_target(manifest, target)
        all_stats.append(stats)
        print(f"[OK] Exported {target['name']} resources")

    if args.report:
        _print_report(all_stats)

    # Fail-closed: missing declared sources and phantom skills are defects, not skips.
    export_errors = [
        f"{stats.profile}: {err}" for stats in all_stats for err in stats.errors
    ]
    if export_errors:
        print(f"[FAIL] Export errors detected ({len(export_errors)}):")
        for err in export_errors:
            print(f"   - {err}")
        return 1

    # Post-export verification: no private content in any output tree
    output_root = PROJECT_ROOT / manifest["output_root"]
    leaks: list[str] = []
    target_names = {t["name"] for t in selected_targets}
    include_private_by_target = {
        t["name"]: set(t.get("include_private", [])) for t in selected_targets
    }
    for path in output_root.rglob("*"):
        rel_parts = path.relative_to(output_root).parts
        if not rel_parts or rel_parts[0] not in target_names:
            continue
        # a target that opted into private content is not "leaking" it
        tgt_forbidden = forbidden_names - include_private_by_target.get(rel_parts[0], set())
        if any(part in tgt_forbidden for part in rel_parts):
            leaks.append(str(path.relative_to(output_root)))
    if leaks:
        print(f"[FAIL] Private content leaked into export ({len(leaks)} paths):")
        for leak in leaks[:20]:
            print(f"   - {leak}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
