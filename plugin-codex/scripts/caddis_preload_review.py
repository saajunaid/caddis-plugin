#!/usr/bin/env python3
"""caddis /preload-review: how big is what loads before the first prompt?

Reads files only. Measures (estimated tokens, chars / 4):
  user rules       ~/.claude/CLAUDE.md and ~/AGENTS.md, with their @imports
  enabled skills   name + description of every skill in the enabled plugins (cache + synced),
                   account skills (~/.claude/skills/synced) and ~/.claude/skills
  synced plugins   ~/.claude/plugins/synced/*/*/.claude-plugin/plugin.json (unless "<name>@synced": false)
  local plugins    enabledPlugins in <repo>/.claude/settings.local.json
  MCP server names from ~/.claude.json, <repo>/.mcp.json and .mcp.json inside enabled plugins (names only)
  per repo         root rules (+ @imports) and the MEMORY.md index = start-up cost;
                   nested CLAUDE.md / AGENTS.md load on demand, so they are reported apart

Secrets: `~/.claude/settings.json` and `<repo>/.claude/settings.local.json` are read for plugin/skill keys only.
`~/.claude.json` and `.mcp.json` are read for server names only. A file that does not parse is reported by error
class name, never by message.

CLI: caddis_preload_review.py [--root PATH] [--home PATH] [--json] [--limit-repo-startup N]
                              [--limit-memory N] [--stamp]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

_reconfig = getattr(sys.stdout, "reconfigure", None)
if _reconfig:
    with contextlib.suppress(OSError, ValueError):
        _reconfig(encoding="utf-8")

MAX_IMPORT_DEPTH = 4
# Folders the nested-rules walk never enters.
SKIP_DIRS = frozenset({"node_modules", ".git", ".worktrees", ".venv", "venv", "__pycache__", "dist", "build", ".next"})
RULE_NAMES = ("CLAUDE.md", "AGENTS.md")
_IMPORT_RE = re.compile(r"^\s*@(\S+)")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


# ── data ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PluginSkills:
    plugin: str
    version: str
    count: int
    chars: int


@dataclass(frozen=True)
class RepoRow:
    name: str
    rules_chars: int
    memory_index_chars: int
    memory_index_lines: int
    memory_files: int
    memory_chars: int
    nested_files: int
    nested_chars: int
    project_skills: int
    has_mcp_json: bool
    local_plugins: list[str] = field(default_factory=list)
    plugin_mcp: list[str] = field(default_factory=list)
    disabled_plugins: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class UserRow:
    rules_chars: int
    skills: list[PluginSkills] = field(default_factory=list)
    mcp: list[str] = field(default_factory=list)
    enabled_known: bool = True
    synced_plugins: list[str] = field(default_factory=list)
    account_skills: list[str] = field(default_factory=list)


# ── measure ──────────────────────────────────────────────────────────────────


def est_tokens(chars: int) -> int:
    """Token estimate: chars / 4. An estimate only."""
    return round(chars / 4)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _import_target(ref: str, importer: Path, home: Path) -> Path:
    if ref == "~" or ref.startswith(("~/", "~\\")):
        return home / ref[2:]
    target = Path(ref)
    return target if target.is_absolute() else importer.parent / target


def _import_refs(text: str) -> list[str]:
    """`@path` lines outside fenced code blocks."""
    refs: list[str] = []
    fence = ""
    for line in text.splitlines():
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
            continue
        if fence:
            continue
        m = _IMPORT_RE.match(line)
        if m:
            refs.append(m.group(1))
    return refs


def rules_chars(path: Path, home: Path, _seen: set[Path] | None = None, _depth: int = 0) -> int:
    """Chars of a rules file plus the files it imports with `@path` (depth 4, each file once)."""
    seen = _seen if _seen is not None else set()
    if _depth > MAX_IMPORT_DEPTH:
        return 0
    try:
        key = path.resolve()
    except OSError:
        return 0
    if key in seen or not path.is_file():
        return 0
    text = _read_text(path)
    if text is None:
        return 0
    seen.add(key)
    total = len(text)
    for ref in _import_refs(text):
        total += rules_chars(_import_target(ref, path, home), home, seen, _depth + 1)
    return total


def _load_json_keys(path: Path) -> tuple[dict | None, str | None]:
    """(parsed object, None), or (None, error class name). Never returns an error message."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, type(e).__name__
    return (data, None) if isinstance(data, dict) else (None, "NotAnObject")


def enabled_plugins(home: Path) -> set[str] | None:
    """`plugin@marketplace` keys set to true in settings.json `enabledPlugins`. None = unknown."""
    data, _err = _load_json_keys(home / ".claude" / "settings.json")
    if data is None:
        return None
    plugins = data.get("enabledPlugins")
    if not isinstance(plugins, dict):
        return None
    return {k for k, v in plugins.items() if v is True}


def disabled_synced_plugins(home: Path) -> set[str]:
    """Synced plugin names explicitly disabled via `"<name>@synced": false` in `~/.claude/settings.json`."""
    data, _err = _load_json_keys(home / ".claude" / "settings.json")
    if data is None:
        return set()
    plugins = data.get("enabledPlugins")
    if not isinstance(plugins, dict):
        return set()
    suffix = "@synced"
    return {k[: -len(suffix)] for k, v in plugins.items() if isinstance(k, str) and k.endswith(suffix) and v is False}


def _disabled_skills(home: Path) -> set[str]:
    """Skill names turned off in `~/.claude/settings.json` `skillOverrides`."""
    data, _err = _load_json_keys(home / ".claude" / "settings.json")
    if data is None:
        return set()
    overrides = data.get("skillOverrides")
    if not isinstance(overrides, dict):
        return set()
    return {
        k.removeprefix("anthropic-skills:")
        for k, v in overrides.items()
        if isinstance(k, str) and (v is False or (isinstance(v, str) and v.lower() == "off"))
    }


def local_enabled_plugins(repo: Path) -> list[str]:
    """`plugin@marketplace` keys set to true in `<repo>/.claude/settings.local.json` `enabledPlugins`."""
    data, _err = _load_json_keys(repo / ".claude" / "settings.local.json")
    if data is None:
        return []
    plugins = data.get("enabledPlugins")
    if not isinstance(plugins, dict):
        return []
    return sorted(k for k, v in plugins.items() if isinstance(k, str) and v is True)


def local_disabled_plugins(repo: Path) -> list[str]:
    """`plugin@marketplace` keys set to false in `<repo>/.claude/settings.local.json` `enabledPlugins`."""
    data, _err = _load_json_keys(repo / ".claude" / "settings.local.json")
    if data is None:
        return []
    plugins = data.get("enabledPlugins")
    if not isinstance(plugins, dict):
        return []
    return sorted(k for k, v in plugins.items() if isinstance(k, str) and v is False)


_GEN_SUFFIX_RE = re.compile(r"~g(\d+)$")


def _gen_key(name: str) -> int:
    m = _GEN_SUFFIX_RE.search(name)
    return int(m.group(1)) if m else 0


def _version_key(name: str) -> tuple[int, tuple[int, ...]]:
    """Numeric versions compare as int tuples; anything else sorts below every numeric version."""
    parts = name.split(".")
    if all(p.isdigit() for p in parts):
        return (1, tuple(int(p) for p in parts))
    return (0, ())


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _skill_name_from_md(skill_md: Path) -> str:
    text = _read_text(skill_md)
    if text is not None:
        m = re.match(r"---\s*\n(.*?)\n---", text, re.DOTALL)
        if m:
            found = re.search(r"^name:[ \t]*(.*)$", m.group(1), re.MULTILINE)
            if found:
                cleaned = _strip_quotes(found.group(1))
                if cleaned:
                    return cleaned
    return skill_md.parent.name.split("~", 1)[0]


def _skill_chars(skill_md: Path) -> int:
    """len(name) + len(description) from the SKILL.md frontmatter: what the skill list carries."""
    text = _read_text(skill_md)
    if text is None:
        return 0
    m = re.match(r"---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return 0
    fm = m.group(1)
    name = re.search(r"^name:[ \t]*(.*)$", fm, re.MULTILINE)
    desc = re.search(r"^description:[ \t]*(.*?)(?=^[\w-]+:|\Z)", fm, re.DOTALL | re.MULTILINE)
    return len(_strip_quotes(name.group(1)) if name else "") + len(_strip_quotes(desc.group(1)) if desc else "")


def _skills_in(base: Path, *, exclude_dirs: frozenset[str] = frozenset()) -> tuple[int, int]:
    files = [
        f
        for f in sorted(base.glob("skills/*/SKILL.md"))
        if not f.parent.name.startswith(".") and f.parent.name not in exclude_dirs
    ]
    return len(files), sum(_skill_chars(f) for f in files)


def _iter_cached_plugins(home: Path) -> list[tuple[str, str, str, Path]]:
    """`[(plugin_key, plugin_name, newest_version, version_dir)]` for all cached plugins on disk."""
    out: list[tuple[str, str, str, Path]] = []
    cache = home / ".claude" / "plugins" / "cache"
    if not cache.is_dir():
        return out
    for market in sorted(p for p in cache.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for plugin in sorted(p for p in market.iterdir() if p.is_dir() and not p.name.startswith(".")):
            versions = [v for v in plugin.iterdir() if v.is_dir() and not v.name.startswith(".")]
            if not versions:
                continue
            newest = max(versions, key=lambda v: (_version_key(v.name), v.name))
            out.append((f"{plugin.name}@{market.name}", plugin.name, newest.name, newest))
    return out


def _cached_plugin_dirs(
    home: Path,
    enabled: set[str] | None,
    *,
    disabled: set[str] | frozenset[str] = frozenset(),
) -> list[tuple[str, str, Path]]:
    """`[(plugin_name, newest_version, version_dir)]` for enabled cached plugins."""
    out: list[tuple[str, str, Path]] = []
    for key, pname, version, newest in _iter_cached_plugins(home):
        if key in disabled:
            continue
        if enabled is not None and key not in enabled:
            continue
        out.append((pname, version, newest))
    return out


def _synced_names(keys: set[str] | frozenset[str]) -> set[str]:
    suffix = "@synced"
    return {k[: -len(suffix)] for k in keys if k.endswith(suffix)}


def _synced_plugin_dirs(
    home: Path,
    *,
    disabled_override: set[str] | None = None,
) -> list[tuple[str, str, Path]]:
    """`[(plugin_name, version, plugin_dir)]` for enabled synced claude.ai plugins (newest generation per name)."""
    synced = home / ".claude" / "plugins" / "synced"
    if not synced.is_dir():
        return []
    disabled = disabled_synced_plugins(home) if disabled_override is None else disabled_override
    by_name: dict[str, list[tuple[str, Path]]] = {}
    for bucket in sorted(p for p in synced.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for pdir in sorted(p for p in bucket.iterdir() if p.is_dir() and not p.name.startswith(".")):
            pjson = pdir / ".claude-plugin" / "plugin.json"
            if not pjson.is_file():
                continue
            data, _err = _load_json_keys(pjson)
            raw_name = data.get("name") if isinstance(data, dict) else None
            name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else pdir.name.split("~", 1)[0]
            if name in disabled:
                continue
            raw_ver = data.get("version") if isinstance(data, dict) else None
            version = raw_ver.strip() if isinstance(raw_ver, str) else ""
            by_name.setdefault(name, []).append((version, pdir))
    out: list[tuple[str, str, Path]] = []
    for name in sorted(by_name):
        version, newest_dir = max(
            by_name[name],
            key=lambda item: (_version_key(item[0]), item[0], _gen_key(item[1].name), item[1].name),
        )
        out.append((name, version, newest_dir))
    return out


def _effective_plugin_dirs(
    home: Path,
    enabled: set[str] | None,
    repo: Path | None,
) -> tuple[list[tuple[str, str, Path]], list[tuple[str, str, Path]]]:
    if repo is None:
        return _cached_plugin_dirs(home, enabled), _synced_plugin_dirs(home)
    local_on = set(local_enabled_plugins(repo))
    local_off = set(local_disabled_plugins(repo))
    eff_enabled = None if enabled is None else (enabled | local_on) - local_off
    synced_off = (disabled_synced_plugins(home) - _synced_names(local_on)) | _synced_names(local_off)
    return (
        _cached_plugin_dirs(home, eff_enabled, disabled=local_off),
        _synced_plugin_dirs(home, disabled_override=synced_off),
    )


def _account_skill_files(home: Path) -> list[tuple[str, Path]]:
    """`[(skill_name, skill_md)]` under `~/.claude/skills/synced`, skipping dot-prefixed folders like `.staging`."""
    synced = home / ".claude" / "skills" / "synced"
    if not synced.is_dir():
        return []
    disabled = _disabled_skills(home)
    by_name: dict[str, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(synced):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current = Path(dirpath)
        if current == synced or "SKILL.md" not in filenames:
            continue
        skill_md = current / "SKILL.md"
        if not skill_md.is_file():
            continue
        dirnames.clear()
        name = _skill_name_from_md(skill_md)
        if name in disabled:
            continue
        by_name.setdefault(name, []).append(skill_md)
    out: list[tuple[str, Path]] = []
    for name in sorted(by_name):
        best = max(by_name[name], key=lambda f: (_gen_key(f.parent.name), f.parent.name))
        out.append((name, best))
    return out


def skill_listing(home: Path, enabled: set[str] | None, *, repo: Path | None = None) -> list[PluginSkills]:
    """Skills per plugin (cached + synced, newest version only), account skills, then user skills.

    `enabled` None counts every cached plugin (minus any disabled in `repo`'s `settings.local.json`).
    A cache folder is `<marketplace>/<plugin>/<version>`.
    """
    out: list[PluginSkills] = []
    cached_dirs, synced_dirs = _effective_plugin_dirs(home, enabled, repo)
    for pname, version, pdir in cached_dirs:
        count, chars = _skills_in(pdir)
        if count:
            out.append(PluginSkills(pname, version, count, chars))
    for pname, version, pdir in synced_dirs:
        count, chars = _skills_in(pdir)
        if count:
            out.append(PluginSkills(f"{pname}@synced", version, count, chars))
    acct = _account_skill_files(home)
    if acct:
        out.append(PluginSkills("account", "synced", len(acct), sum(_skill_chars(f) for _, f in acct)))
    user_skills = home / ".claude"
    count, chars = _skills_in(user_skills, exclude_dirs=frozenset({"synced"}))
    if count:
        out.append(PluginSkills("user", "", count, chars))
    return out


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _plugin_mcp_names(plugin_name: str, plugin_dir: Path) -> list[str]:
    """Server names from `<plugin_dir>/.mcp.json` formatted as `plugin:<plugin>:<server>`. Names only."""
    mcp_json = plugin_dir / ".mcp.json"
    if not mcp_json.exists():
        return []
    data, err = _load_json_keys(mcp_json)
    if data is None:
        return [f"<unreadable plugin:{plugin_name} .mcp.json: {err}>"]
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        return [f"plugin:{plugin_name}:{srv}" for srv in servers]
    return [f"plugin:{plugin_name}:{srv}" for srv, cfg in data.items() if isinstance(cfg, dict)]


def mcp_names(home: Path, repo: Path | None) -> list[str]:
    """MCP server names only. A value, URL, argument or env var is never read into the result.

    Sources: `~/.claude.json` `mcpServers` (user), its `projects[*].mcpServers` (the repo's entry, or all of
    them when `repo` is None), `<repo>/.mcp.json`, and `.mcp.json` inside enabled plugins (cached, synced, and
    project-local when `repo` is given). A file that does not parse adds `<unreadable: ErrorClass>`.
    """
    names: list[str] = []
    data, err = _load_json_keys(home / ".claude.json")
    if data is None:
        if (home / ".claude.json").exists():
            names.append(f"<unreadable ~/.claude.json: {err}>")
    else:
        servers = data.get("mcpServers")
        if isinstance(servers, dict):
            names += [str(n) for n in servers]
        projects = data.get("projects")
        if isinstance(projects, dict):
            for proj_path, proj in projects.items():
                if repo is not None and _norm(proj_path) != _norm(repo):
                    continue
                if isinstance(proj, dict) and isinstance(proj.get("mcpServers"), dict):
                    label = Path(proj_path).name
                    names += [f"{n} ({label})" for n in proj["mcpServers"]]
    if repo is not None:
        mcp_json = repo / ".mcp.json"
        pdata, perr = _load_json_keys(mcp_json)
        if pdata is None:
            if mcp_json.exists():
                names.append(f"<unreadable .mcp.json: {perr}>")
        elif isinstance(pdata.get("mcpServers"), dict):
            names += [f"{n} (.mcp.json)" for n in pdata["mcpServers"]]
    enabled = enabled_plugins(home)
    cached_dirs, synced_dirs = _effective_plugin_dirs(home, enabled, repo)
    for pname, _ver, pdir in cached_dirs:
        names += _plugin_mcp_names(pname, pdir)
    for pname, _ver, pdir in synced_dirs:
        names += _plugin_mcp_names(pname, pdir)
    return list(dict.fromkeys(names))


def project_memory_dir(home: Path, repo: Path) -> Path:
    """`~/.claude/projects/<repo path with every non-alphanumeric char as '-'>/memory`."""
    return home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(repo)) / "memory"


def _top_rule_files(root: Path) -> list[Path]:
    return [root / "CLAUDE.md", root / "AGENTS.md", root / ".claude" / "CLAUDE.md", root / "CLAUDE.local.md"]


def _nested_rules(repo: Path) -> tuple[int, int]:
    files = chars = 0
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if Path(dirpath) == repo:
            continue
        for fname in filenames:
            # <repo>/.claude/CLAUDE.md is a start-up file (counted in rules_chars), not a nested one
            if fname in RULE_NAMES and Path(dirpath) != repo / ".claude":
                text = _read_text(Path(dirpath) / fname)
                if text is not None:
                    files += 1
                    chars += len(text)
    return files, chars


def scan_repo(home: Path, repo: Path) -> RepoRow:
    seen: set[Path] = set()
    rules = sum(rules_chars(f, home, seen) for f in _top_rule_files(repo))
    mem = project_memory_dir(home, repo)
    index = _read_text(mem / "MEMORY.md") or ""
    others = [f for f in sorted(mem.glob("*.md")) if f.name != "MEMORY.md"] if mem.is_dir() else []
    mem_chars = sum(len(_read_text(f) or "") for f in others)
    nested_files, nested_chars = _nested_rules(repo)
    local = local_enabled_plugins(repo)
    local_mcp: list[str] = []
    if local:
        local_set = set(local)
        for pname, _ver, pdir in _cached_plugin_dirs(home, local_set):
            local_mcp += _plugin_mcp_names(pname, pdir)
        local_synced = _synced_names(local_set)
        if local_synced:
            for pname, _ver, pdir in _synced_plugin_dirs(home, disabled_override=set()):
                if pname in local_synced:
                    local_mcp += _plugin_mcp_names(pname, pdir)
    local_off = set(local_disabled_plugins(repo))
    switched_off: list[str] = []
    if local_off:
        user_enabled = enabled_plugins(home)
        user_cached = user_enabled if user_enabled is not None else {key for key, *_ in _iter_cached_plugins(home)}
        user_synced = {f"{name}@synced" for name, _ver, _dir in _synced_plugin_dirs(home)}
        switched_off = sorted(local_off & (user_cached | user_synced))
    return RepoRow(
        name=repo.name,
        rules_chars=rules,
        memory_index_chars=len(index),
        memory_index_lines=len(index.splitlines()),
        memory_files=len(others),
        memory_chars=mem_chars,
        nested_files=nested_files,
        nested_chars=nested_chars,
        project_skills=len(list(repo.glob(".claude/skills/*/SKILL.md"))),
        has_mcp_json=(repo / ".mcp.json").is_file(),
        local_plugins=local,
        plugin_mcp=list(dict.fromkeys(local_mcp)),
        disabled_plugins=switched_off,
    )


def scan_user(home: Path) -> UserRow:
    seen: set[Path] = set()
    rules = sum(rules_chars(f, home, seen) for f in (home / ".claude" / "CLAUDE.md", home / "AGENTS.md"))
    enabled = enabled_plugins(home)
    return UserRow(
        rules_chars=rules,
        skills=skill_listing(home, enabled),
        mcp=mcp_names(home, None),
        enabled_known=enabled is not None,
        synced_plugins=[name for name, _ver, _dir in _synced_plugin_dirs(home)],
        account_skills=[name for name, _f in _account_skill_files(home)],
    )


# ── stamp ────────────────────────────────────────────────────────────────────

STAMP_NAME = ".last-preload-review"


@dataclass(frozen=True)
class Stamp:
    date: dt.date
    plugins: str


def plugins_hash(enabled: set[str] | None) -> str:
    """sha256 hex of the sorted enabled plugin keys; the fixed text `unknown` when the set is unknown."""
    if enabled is None:
        return "unknown"
    return hashlib.sha256("\n".join(sorted(enabled)).encode("utf-8")).hexdigest()


def _stamp_path(repo: Path) -> Path:
    return repo / ".caddis" / STAMP_NAME


def read_stamp(repo: Path) -> Stamp | None:
    """The stamp of `repo`, or None when the file is missing or malformed."""
    text = _read_text(_stamp_path(repo))
    if text is None:
        return None
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    try:
        when = dt.date.fromisoformat(fields["date"])
    except (KeyError, ValueError):
        return None
    plugins = fields.get("plugins", "")
    return Stamp(when, plugins) if plugins else None


def write_stamp(repo: Path, enabled: set[str] | None, today: dt.date) -> None:
    """Write `<repo>/.caddis/.last-preload-review`: two lines, the date and the plugin-set hash."""
    path = _stamp_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"date: {today.isoformat()}\nplugins: {plugins_hash(enabled)}\n", encoding="utf-8", newline="\n")


# ── report ───────────────────────────────────────────────────────────────────

CONTEXT_NOTE = (
    "Exact MCP tool lists, and skills that do not come from the plugin cache, need one /context run in a "
    "session. Compare it with this table."
)


@dataclass(frozen=True)
class Limits:
    repo_startup: int = 8000
    rules_file: int = 6000
    memory_tokens: int = 2000
    memory_lines: int = 200
    plugin_skills: int = 10


def startup_chars(row: RepoRow) -> int:
    return row.rules_chars + row.memory_index_chars


def _sorted_rows(rows: list[RepoRow]) -> list[RepoRow]:
    return sorted(rows, key=lambda r: (-startup_chars(r), r.name))


def cut_candidates(user: UserRow, rows: list[RepoRow], limits: Limits) -> list[str]:
    """Advice lines. Each names one action; the command changes nothing."""
    out: list[str] = []
    if est_tokens(user.rules_chars) > limits.rules_file:
        out.append(
            f"User rules: about {est_tokens(user.rules_chars):,} tokens (limit {limits.rules_file:,}). "
            "Run caddis:claude-md-curator on the user rules."
        )
    for s in user.skills:
        if s.plugin != "caddis" and s.count > limits.plugin_skills:
            if s.plugin == "user":
                action = "Move unused skills out of ~/.claude/skills."
            elif s.plugin == "account":
                action = "Turn unused account skills off with skillOverrides in ~/.claude/settings.json."
            else:
                action = "Turn the plugin off if you do not use it."
            out.append(f"Plugin {s.plugin}: {s.count} skills (limit {limits.plugin_skills}). {action}")
    for r in _sorted_rows(rows):
        start = est_tokens(startup_chars(r))
        if start > limits.repo_startup:
            out.append(
                f"{r.name}: start-up about {start:,} tokens (limit {limits.repo_startup:,}). "
                "Run caddis:claude-md-curator on its rules file."
            )
        rules = est_tokens(r.rules_chars)
        if rules > limits.rules_file:
            out.append(
                f"{r.name}: rules about {rules:,} tokens with imports (limit {limits.rules_file:,}). "
                "Move how-to text into a doc that loads on demand."
            )
        index_tokens = est_tokens(r.memory_index_chars)
        if index_tokens > limits.memory_tokens or r.memory_index_lines > limits.memory_lines:
            out.append(
                f"{r.name}: memory index about {index_tokens:,} tokens, {r.memory_index_lines} lines "
                f"(limits {limits.memory_tokens:,} tokens, {limits.memory_lines} lines). Shorten the index lines."
            )
    return out


def _skills_chars(user: UserRow) -> int:
    return sum(s.chars for s in user.skills)


def _format_local_plugins(row: RepoRow) -> str:
    parts: list[str] = []
    if row.local_plugins:
        text = ", ".join(row.local_plugins)
        if row.plugin_mcp:
            text += f" (mcp: {', '.join(row.plugin_mcp)})"
        parts.append(text)
    if row.disabled_plugins:
        parts.append(f"off: {', '.join(row.disabled_plugins)}")
    return "; ".join(parts).replace("|", "\\|") if parts else "-"


def render_markdown(user: UserRow, rows: list[RepoRow], limits: Limits, root: Path) -> str:
    skills_tokens = est_tokens(_skills_chars(user))
    lines = [
        "# Start-up size (estimates, chars ÷ 4)",
        "",
        f"Root: `{root}`",
        "",
        "## User level (same in every repo)",
        "",
        f"- Rules: about {est_tokens(user.rules_chars):,} tokens (estimate)",
        f"- Skills (name + description): about {skills_tokens:,} tokens, {sum(s.count for s in user.skills)} skills (estimate)",
    ]
    if not user.enabled_known:
        lines.append("- enabledPlugins unknown: counted every cached plugin")
    lines.append(f"- Synced plugins: {', '.join(user.synced_plugins) if user.synced_plugins else 'none'}")
    lines.append(f"- Account skills (synced): {', '.join(user.account_skills) if user.account_skills else 'none'}")
    lines.append(f"- MCP servers (names only): {', '.join(user.mcp) if user.mcp else 'none'}")
    lines.append(f"- User-level total: about {est_tokens(user.rules_chars + _skills_chars(user)):,} tokens (estimate)")
    if user.skills:
        lines += ["", "| plugin | version | skills | tokens (estimate) |", "|---|---|---|---|"]
        lines += [
            f"| {s.plugin} | {s.version or '-'} | {s.count} | {est_tokens(s.chars):,} |"
            for s in sorted(user.skills, key=lambda s: -s.chars)
        ]
    lines += [
        "",
        "## Repos (tokens are estimates)",
        "",
        "START = rules + memory index. Nested files load only when Claude works in that folder.",
        "",
        "| repo | rules | memory index | START | memory files | nested files | nested tokens | local plugins |",
        "|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.name} | {est_tokens(r.rules_chars):,} | {est_tokens(r.memory_index_chars):,} "
        f"| {est_tokens(startup_chars(r)):,} | {r.memory_files} | {r.nested_files} | {est_tokens(r.nested_chars):,} "
        f"| {_format_local_plugins(r)} |"
        for r in _sorted_rows(rows)
    ]
    candidates = cut_candidates(user, rows, limits)
    lines += ["", "## Cut candidates", ""]
    lines += [f"- {c}" for c in candidates] if candidates else ["none over the limits"]
    lines += ["", CONTEXT_NOTE, ""]
    return "\n".join(lines)


def render_json(user: UserRow, rows: list[RepoRow], limits: Limits) -> str:
    data = {
        "estimate": True,
        "user": {
            "rules_chars": user.rules_chars,
            "rules_tokens": est_tokens(user.rules_chars),
            "skills": [{**asdict(s), "tokens": est_tokens(s.chars)} for s in user.skills],
            "skills_tokens": est_tokens(_skills_chars(user)),
            "synced_plugins": user.synced_plugins,
            "account_skills": user.account_skills,
            "mcp": user.mcp,
            "enabled_known": user.enabled_known,
        },
        "repos": [
            {
                **asdict(r),
                "rules_tokens": est_tokens(r.rules_chars),
                "memory_index_tokens": est_tokens(r.memory_index_chars),
                "startup_tokens": est_tokens(startup_chars(r)),
                "nested_tokens": est_tokens(r.nested_chars),
            }
            for r in _sorted_rows(rows)
        ],
        "candidates": cut_candidates(user, rows, limits),
        "limits": asdict(limits),
    }
    return json.dumps(data, indent=2, ensure_ascii=False)


# ── cli ──────────────────────────────────────────────────────────────────────


def today() -> dt.date:
    return dt.datetime.now().astimezone().date()


def find_repo(start: Path) -> Path | None:
    """The nearest folder at or above `start` that holds `.git` (a folder, or a file in a worktree)."""
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return None


def default_root(cwd: Path) -> Path:
    """Parent of the git repo that holds `cwd`; `cwd` itself when it is not in a repo."""
    repo = find_repo(cwd)
    return repo.parent if repo else cwd


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show what loads before the first prompt. Reads files only.")
    ap.add_argument("--root", help="folder that holds the repos (default: parent of the current git repo)")
    ap.add_argument("--home", help="home folder to read (default: the user home; tests use a fake one)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    ap.add_argument("--limit-repo-startup", type=int, default=Limits.repo_startup, metavar="N")
    ap.add_argument("--limit-memory", type=int, default=Limits.memory_tokens, metavar="N")
    ap.add_argument("--stamp", action="store_true", help="after the report, record the date and the plugin set")
    args = ap.parse_args(argv)

    cwd = Path.cwd()
    home = Path(args.home).expanduser() if args.home else Path.home()
    root = (Path(args.root).expanduser() if args.root else default_root(cwd)).resolve()
    if not root.is_dir():
        print(f"error: root is not a folder: {root}", file=sys.stderr)
        return 2
    limits = Limits(repo_startup=args.limit_repo_startup, memory_tokens=args.limit_memory)

    user = scan_user(home)
    rows = [scan_repo(home, d) for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith(".")]
    print(render_json(user, rows, limits) if args.json else render_markdown(user, rows, limits, root))

    if args.stamp:
        repo = find_repo(cwd)
        if repo is None:
            print("no git repo here: stamp not written", file=sys.stderr)
        else:
            write_stamp(repo, enabled_plugins(home), today())
    return 0


if __name__ == "__main__":
    sys.exit(main())
