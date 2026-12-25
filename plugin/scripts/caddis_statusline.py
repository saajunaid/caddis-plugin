#!/usr/bin/env python
"""caddis status line — one renderer for Claude Code and agy.

Usage:
  caddis_statusline.py --profile claude|agy     (reads the host's status JSON on stdin)
  caddis_statusline.py --install [--host claude|agy|both] [--dry-run]
  caddis_statusline.py --check | --sample [--profile claude|agy] | --title | --refresh

The two hosts send different field names, so there are two profiles, not one schema. Every lookup is
defensive: a host that drops a field loses one item, never the line.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

# No child process opens a console window on Windows. Inline (not scripts/no_window.py) because
# ~/.caddis/statusline.py runs as a standalone copy with no sibling modules.
_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}
_DEBUG_LOG = Path.home() / ".caddis" / "statusline_debug.log"


def _debug_log(msg: str) -> None:
    if not os.environ.get("CADDIS_STATUSLINE_DEBUG"):
        return
    try:
        import datetime
        with open(_DEBUG_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')}] [PID {os.getpid()}] {msg}\n")
    except Exception:
        pass


_debug_log(f"INVOKE: argv={sys.argv} cwd={os.getcwd()}")

CONFIG_PATH = Path.home() / ".caddis" / "statusline.json"
DEFAULT_CONFIG = {
    "color": True, "icons": True, "progress_bar": True, "bar_width": 8,
    "thinking": False, "git": True, "separator": "|",
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg.update({k: v for k, v in raw.items() if k in DEFAULT_CONFIG})
    except Exception:
        pass
    return cfg


class C:
    """ANSI escapes; empty strings when colour is off."""

    def __init__(self, enabled: bool = True) -> None:
        e = (lambda code: f"\033[{code}m") if enabled else (lambda _code: "")
        self.reset, self.bold, self.dim = e("0"), e("1"), e("90")
        self.red, self.green, self.yellow = e("91"), e("92"), e("93")
        self.blue, self.magenta, self.cyan, self.white = e("94"), e("95"), e("96"), e("97")


ICONS = {
    "dir": "⌂", "branch": "⎇", "model": "◆", "ctx": "◉",
    "working": "◐", "idle": "○", "circle": "●", "bar_full": "▰", "bar_empty": "▱",
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_CTX_PAREN_RE = re.compile(r"\s*\([^)]*context\)", re.IGNORECASE)
_EFFORT_PAREN_RE = re.compile(r"\s*\((low|medium|high|extra|xhigh|max)\)\s*$", re.IGNORECASE)
_CLAUDE_PREFIX_RE = re.compile(r"^Claude\s+(?=\S)", re.IGNORECASE)
_GEMINI_PREFIX_RE = re.compile(r"^Gemini(?:\s+\d+(?:\.\d+)?)?\s+(?=\S)", re.IGNORECASE)


def icon(cfg: dict, name: str) -> str:
    return (ICONS[name] + " ") if cfg.get("icons", True) else ""


def dig(data, *keys):
    cur = data
    for k in keys:
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(k)
    return "" if (cur is None or cur is False or cur == "") else cur


def as_int(value, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return default


def fmt_tokens(n) -> str:
    """3200 -> 3.2k, 84239 -> 84k, 412000 -> 412k, 1000000 -> 1M."""
    n = as_int(n)
    if n <= 0:
        return "0"
    if n >= 999_500:
        return f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if n >= 10_000:
        return f"{round(n / 1_000)}k"
    if n >= 1_000:
        tenths = round(n / 100)
        return "10k" if tenths >= 100 else f"{tenths // 10}.{tenths % 10}k".replace(".0k", "k")
    return str(n)


def progress_bar(pct: float, width: int, cfg: dict, c: C) -> str:
    pct = max(0.0, min(100.0, float(pct)))
    width = max(1, width)
    filled = int(round(pct / 100.0 * width))
    full_ch = ICONS["bar_full"] if cfg.get("icons", True) else "#"
    empty_ch = ICONS["bar_empty"] if cfg.get("icons", True) else "."
    col = ctx_color(c, pct)
    if filled >= width:
        return col + (full_ch * width) + c.reset
    if filled <= 0:
        return c.dim + (empty_ch * width) + c.reset
    return col + (full_ch * filled) + c.dim + (empty_ch * (width - filled)) + c.reset


def visible_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in _ANSI_RE.sub("", text))


def truncate_ansi(text: str, max_cols: int, reset: str) -> str:
    if max_cols <= 0:
        return ""
    if visible_width(text) <= max_cols:
        return text
    ellipsis = "…" if max_cols >= 4 else ""
    limit = max_cols - len(ellipsis)
    out: list[str] = []
    cols = pos = 0
    saw_ansi = False
    while pos < len(text):
        m = _ANSI_RE.match(text, pos)
        if m:
            out.append(m.group(0))
            saw_ansi = True
            pos = m.end()
            continue
        ch = text[pos]
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if cols + w > limit:
            break
        out.append(ch)
        cols += w
        pos += 1
    out.append(ellipsis)
    if saw_ansi and reset:
        out.append(reset)
    return "".join(out)


def target_width(data: dict, cfg: dict) -> int:
    for raw in (
        data.get("terminal_width") if isinstance(data, dict) else None,
        dig(data, "terminal", "columns"),
        dig(data, "terminal", "width"),
        os.environ.get("COLUMNS"),
    ):
        w = as_int(raw, 0)
        if w > 0:
            return w
    try:
        return shutil.get_terminal_size(fallback=(120, 24)).columns
    except Exception:
        return 120


def fit_segments(c: C, cfg: dict, items: list[tuple[str, str, str]], drop_order: tuple[str, ...], width: int) -> str:
    """Drop least-valuable right-side items first so narrow terminals stay readable and never wrap."""
    active = [(k, full, comp) for k, full, comp in items if full]
    if not active:
        return ""
    sep = " " + c.dim + str(cfg.get("separator", "|")) + c.reset + " "

    def render(cur: list[tuple[str, str, str]], compact_ctx: bool = False) -> str:
        return sep.join((comp if compact_ctx else full) for _k, full, comp in cur)

    line = render(active)
    if width <= 0 or visible_width(line) <= width:
        return line
    for drop_key in drop_order:
        if len(active) <= 1:
            break
        nxt = [item for item in active if item[0] != drop_key]
        if len(nxt) != len(active):
            active = nxt
            line = render(active)
            if visible_width(line) <= width:
                return line
    line = render(active, compact_ctx=True)
    return line if visible_width(line) <= width else truncate_ansi(line, width, c.reset)


def _atomic_write(target: str | Path, text: str) -> None:
    p = str(target)
    tmp = f"{p}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_GIT_CACHE_FILE = Path.home() / ".caddis" / ".git_status_cache.json"


def git_facts(cwd: str) -> dict:
    """One `git status --porcelain=v2 --branch` call -> branch, staged/unstaged/untracked, ahead/behind.
    A 2-second cache stops git process thrashing on rapid status updates."""
    out = {"branch": "", "staged": 0, "unstaged": 0, "untracked": 0, "ahead": 0, "behind": 0}
    if not cwd or not os.path.isdir(cwd):
        return out
    now = time.time()
    try:
        cached = json.loads(_GIT_CACHE_FILE.read_text(encoding="utf-8"))
        if cached.get("cwd") == cwd and (now - cached.get("time", 0)) < 2.0:
            return cached.get("facts", out)
    except Exception:
        pass

    try:
        proc = subprocess.run(
            ["git", "-C", cwd, "--no-optional-locks", "status", "--porcelain=v2", "--branch"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=0.8, check=False, **_NO_WINDOW_KW,
        )
        text = proc.stdout.decode("utf-8", "replace")
    except Exception:
        return out  # slow or missing git: no git item this frame, never a late line

    for line in text.splitlines():
        if line.startswith("# branch.head "):
            head = line.split(" ", 2)[2].strip()
            if head and head != "(detached)":
                out["branch"] = head
        elif line.startswith("# branch.ab "):
            parts = line.split()
            if len(parts) >= 4:
                out["ahead"] = as_int(parts[2].lstrip("+"))
                out["behind"] = as_int(parts[3].lstrip("-"))
        elif line[:2] in ("1 ", "2 "):
            xy = line.split(" ")[1]
            if len(xy) >= 2:
                out["staged"] += int(xy[0] != ".")
                out["unstaged"] += int(xy[1] != ".")
        elif line.startswith("u "):
            out["unstaged"] += 1
        elif line.startswith("? "):
            out["untracked"] += 1

    try:
        _atomic_write(_GIT_CACHE_FILE, json.dumps({"cwd": cwd, "time": now, "facts": out}))
    except Exception:
        pass
    return out


def _resolve_git(cwd: str, cfg: dict, fallback_branch: str) -> dict:
    git = {"branch": fallback_branch, "staged": 0, "unstaged": 0, "untracked": 0, "ahead": 0, "behind": 0}
    if cfg.get("git", True):
        found = git_facts(cwd)
        found["branch"] = git["branch"] or found["branch"]
        return found
    return git


def shared_root(path: str) -> Path | None:
    """The main checkout of the repo holding `path`, also from a worktree. Reads .git files, no subprocess."""
    try:
        cur = Path(path).resolve()
        for walk in (cur, *cur.parents):
            dot_git = walk / ".git"
            if dot_git.is_dir():
                return walk
            if dot_git.is_file():  # worktree: "gitdir: <main>/.git/worktrees/<name>", with a commondir file
                gitdir = (walk / dot_git.read_text(encoding="utf-8").split(":", 1)[1].strip()).resolve()
                if not (gitdir / "commondir").is_file():
                    return walk  # submodule or --separate-git-dir: this folder is the main checkout
                common = (gitdir / "commondir").read_text(encoding="utf-8").strip()
                return (gitdir / common).resolve().parent
        return cur
    except (OSError, IndexError, ValueError):
        return None


def _safe_session_id(session_id) -> str:
    """A file-name-safe form of a session id (letters, digits, - and _ only, 64 chars at most); "" when empty."""
    return "".join(ch if (ch.isalnum() and ch.isascii()) or ch in "-_" else "_" for ch in str(session_id or ""))[:64].strip(".")


def live_work(cwd: str, session_id: str) -> str:
    """`work` from <shared root>/.caddis/session-state/<session-id>.live.json, or "" (no item)."""
    sid = _safe_session_id(session_id)
    root = shared_root(cwd) if cwd and sid and sid == str(session_id) else None  # never a path from the payload
    if root is None:
        return ""
    try:
        work = json.loads((root / ".caddis" / "session-state" / f"{sid}.live.json").read_text(encoding="utf-8"))["work"]
        return _CTRL_RE.sub(" ", _ANSI_RE.sub("", work)).strip()
    except Exception:
        return ""


_WINDOW_MIN, _WINDOW_MAX = 50_000, 10_000_000


def record_window(session_id: str, window: int) -> None:
    """Cache `<home>/.caddis/sessions/<safe_id>.ctxwindow` for hooks without a window field."""
    try:
        if isinstance(window, bool) or not isinstance(window, int) or not (_WINDOW_MIN <= window <= _WINDOW_MAX):
            return
        raw_sid = str(session_id or "").strip()
        if not raw_sid or "/" in raw_sid or "\\" in raw_sid or raw_sid in (".", ".."):
            return
        sid = _safe_session_id(raw_sid)
        if not sid:
            return
        sessions_dir = os.path.join(os.path.expanduser("~"), ".caddis", "sessions")
        target = os.path.join(sessions_dir, sid + ".ctxwindow")
        text = str(window)
        try:
            with open(target, encoding="utf-8") as fh:
                if fh.read().strip() == text:
                    return
        except OSError:
            pass
        os.makedirs(sessions_dir, exist_ok=True)
        _atomic_write(target, text)
    except Exception:
        pass


def ctx_color(c: C, pct: float) -> str:
    return c.red if pct >= 80 else (c.yellow if pct >= 60 else c.green)


def dir_segment(c: C, cfg: dict, cwd: str) -> str:
    if not cwd:
        return ""
    return c.cyan + icon(cfg, "dir") + (os.path.basename(cwd.rstrip("/\\")) or cwd) + c.reset


def git_segment(c: C, cfg: dict, git: dict) -> str:
    branch = git.get("branch") or ""
    if not branch:
        return ""
    body = c.yellow + icon(cfg, "branch") + branch
    for key, prefix, col in (
        ("staged", "+", c.green), ("unstaged", ICONS["circle"], c.red),
        ("untracked", "?", c.blue), ("ahead", "↑", c.green), ("behind", "↓", c.red),
    ):
        if git.get(key):
            body += f" {col}{prefix}{git[key]}"
    return body + c.reset


def model_segment(c: C, cfg: dict, raw_model: str, raw_effort: str, profile: str) -> str:
    if not raw_model:
        return ""
    name = _CTX_PAREN_RE.sub("", str(raw_model)).strip()
    m = _EFFORT_PAREN_RE.search(name)
    paren_effort = m.group(1).lower() if m else ""
    if m:
        name = name[:m.start()].strip()
    name = (_CLAUDE_PREFIX_RE if profile == "claude" else _GEMINI_PREFIX_RE).sub("", name).strip()
    if not name:
        return ""
    effort = str(raw_effort or paren_effort or "").strip().lower()
    if effort and name.lower().endswith(" " + effort):
        effort = ""
    return c.green + icon(cfg, "model") + name + (c.dim + " " + effort if effort else "") + c.reset


def claude_compact_point(window: int) -> int:
    """Where Claude Code auto-compacts: the window less its 33k reserve (about 967k on 1M), or the
    CLAUDE_AUTOCOMPACT_PCT_OVERRIDE share of the window when that is lower."""
    limit = window - 33_000
    try:
        share = float(os.environ.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE") or 0)
    except ValueError:
        share = 0.0
    return min(limit, round(window * share / 100)) if share > 0 else limit


def context_pair(c: C, cfg: dict, cw: dict, profile: str) -> tuple[str, str, int]:
    """Return `(full_segment, compact_segment, window)`. The percentage is the host's own: Claude reports it
    against the window; for agy the base is not proven, so the window size is never shown beside it."""
    if not isinstance(cw, dict) or not cw:
        return "", "", 0
    usage = cw.get("current_usage") if isinstance(cw.get("current_usage"), dict) else {}
    cu_used = (
        as_int(usage.get("input_tokens"))
        + as_int(usage.get("cache_read_input_tokens") or usage.get("cache_read_tokens"))
        + as_int(usage.get("cache_creation_input_tokens") or usage.get("cache_write_tokens"))
    )
    max_tokens = as_int(cw.get("context_window_size"))
    raw_pct = cw.get("used_percentage")
    has_pct = isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool)
    if not has_pct:
        rem = cw.get("remaining_percentage")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
            raw_pct, has_pct = 100.0 - float(rem), True

    total_in = as_int(cw.get("total_input_tokens"))
    if cu_used > 0:
        used = cu_used
    elif (total_in > 0 and max_tokens > 0 and total_in <= max_tokens
          and (not has_pct or abs(total_in / max_tokens * 100.0 - float(raw_pct)) <= 2.0)):
        used = total_in
    else:
        used = 0

    pct = float(raw_pct) if has_pct else 0.0
    if used > 0 and max_tokens > 0 and not has_pct:
        pct = used / max_tokens * 100.0
    ceiling = 0  # 0 = not known: no count down
    if profile == "claude":
        ceiling = claude_compact_point(max_tokens) if max_tokens > 0 else 0
    elif used > 0 and has_pct and pct > 0.0:
        # agy sends no compaction ceiling, and what its percentage is against is not proven: no count down.
        # A percentage that cannot belong to the used tokens is replaced.
        implied = round(used * 100.0 / pct)
        if max_tokens > 0 and not max(20_000, max_tokens // 10) <= implied <= max_tokens * 1.05:
            pct = used / max_tokens * 100.0  # e.g. a cumulative 140% on 100k of 1M
    pct = max(0.0, min(100.0, pct))
    if used <= 0 and pct <= 0.0:
        return "", "", max_tokens

    col = ctx_color(c, pct)
    head = c.white + (icon(cfg, "ctx") if cfg.get("icons", True) else "ctx ") + c.reset
    tail = [col + ("%d%%" % as_int(pct)) + c.reset]
    if used > 0:
        tail.append(c.white + fmt_tokens(used) + c.reset)
    if 0 < 0.8 * ceiling <= used < ceiling:
        tail.append(c.red + fmt_tokens(ceiling - used) + " to compact" + c.reset)

    compact = head + " ".join(tail)
    full = (head + progress_bar(pct, as_int(cfg.get("bar_width"), 8), cfg, c) + " " + " ".join(tail)
            if cfg.get("progress_bar", True) else compact)
    return full, compact, max_tokens


def render_claude(data: dict, cfg: dict) -> str:
    c = C(cfg.get("color", True))
    cwd = str(dig(data, "cwd") or dig(data, "workspace", "current_dir") or "")
    sid = str(dig(data, "session_id") or "")
    git = _resolve_git(cwd, cfg, str(dig(data, "worktree", "branch") or ""))
    raw_model = str(dig(data, "model", "display_name") or dig(data, "model", "id") or "")
    raw_effort = str(dig(data, "effort", "level") or dig(data, "model", "effort") or "")

    items: list[tuple[str, str, str]] = [
        ("dir", s := dir_segment(c, cfg, cwd), s),
        ("git", s := git_segment(c, cfg, git), s),
        ("model", s := model_segment(c, cfg, raw_model, raw_effort, "claude"), s),
    ]
    cw = data.get("context_window") if isinstance(data.get("context_window"), dict) else {}
    if cw:
        ctx_full, ctx_comp, max_tokens = context_pair(c, cfg, cw, "claude")
        record_window(sid, max_tokens)
        items.append(("ctx", ctx_full, ctx_comp))
    work = live_work(cwd, sid)
    if work:
        items.append(("work", w := c.magenta + work + c.reset, w))
    return fit_segments(c, cfg, items, ("work", "model", "dir", "git"), target_width(data, cfg))


def _agy_state_segment(c: C, cfg: dict, data: dict) -> str:
    state = str(dig(data, "agent_state") or dig(data, "execution_mode") or "").strip().lower()
    if not state or (state == "thinking" and not cfg.get("thinking", False)):
        return ""
    icons_on = cfg.get("icons", True)
    if state == "idle":
        return c.dim + ((ICONS["idle"] + " ") if icons_on else "") + "idle" + c.reset
    if state == "error":
        return c.red + ((ICONS["circle"] + " ") if icons_on else "") + "error" + c.reset
    col = c.cyan if state == "thinking" else c.green
    return col + ((ICONS["working"] + " ") if icons_on else "") + state + c.reset


def _agy_cost_segment(c: C, data: dict) -> str:
    cost = data.get("cost") if isinstance(data, dict) else None
    raw = cost.get("total_cost_usd") if isinstance(cost, dict) else None
    if raw is None or isinstance(raw, bool) or raw == "":
        return ""
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return ""
    if val <= 0.0:
        return ""
    return c.yellow + (("$%.2f" % val) if val >= 0.01 else ("$%.3f" % val)) + c.reset


def render_agy(data: dict, cfg: dict) -> str:
    c = C(cfg.get("color", True))
    cwd = str(dig(data, "cwd") or dig(data, "workspace", "current_dir") or "")
    git = _resolve_git(cwd, cfg, str(dig(data, "vcs", "branch") or ""))
    raw_model = str(dig(data, "model", "display_name") or dig(data, "model", "id") or "")
    raw_effort = str(dig(data, "model", "effort") or dig(data, "effort", "level") or "")

    items: list[tuple[str, str, str]] = [
        ("state", s := _agy_state_segment(c, cfg, data), s),
        ("model", s := model_segment(c, cfg, raw_model, raw_effort, "agy"), s),
        ("dir", s := dir_segment(c, cfg, cwd), s),
        ("git", s := git_segment(c, cfg, git), s),
    ]
    cw = data.get("context_window") if isinstance(data.get("context_window"), dict) else {}
    if cw:
        ctx_full, ctx_comp, _window = context_pair(c, cfg, cw, "agy")
        items.append(("ctx", ctx_full, ctx_comp))
    items.append(("cost", s := _agy_cost_segment(c, data), s))
    return fit_segments(c, cfg, items, ("cost", "dir", "model", "git", "state"), target_width(data, cfg))


RENDERERS = {"claude": render_claude, "agy": render_agy}

INSTALL_DIR = Path.home() / ".caddis"
INSTALLED_SCRIPT = INSTALL_DIR / "statusline.py"
VERSION_STAMP = INSTALL_DIR / "statusline.version"
HOST_SETTINGS = {
    "claude": Path.home() / ".claude" / "settings.json",
    "agy": Path.home() / ".gemini" / "antigravity-cli" / "settings.json",
}


def plugin_version(here: Path | None = None) -> str:
    base = Path(here or Path(__file__).resolve().parent).parent
    for manifest in (base / ".claude-plugin" / "plugin.json", base / "plugin.json"):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and str(data.get("name", "")).startswith("caddis") and data.get("version"):
            return str(data["version"])
    return ""


def _version_key(text: str):
    parts = str(text or "").strip().split(".")
    return tuple(int(x) for x in parts) if parts and all(x.isdigit() for x in parts) else None


def _copy_with_backup(src: Path, dest: Path) -> bool:
    if src.resolve() == dest.resolve():
        return False
    if dest.is_file():
        if src.read_bytes() == dest.read_bytes():
            return False
        shutil.copyfile(str(dest), str(dest.with_name(dest.name + ".bak")))
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    shutil.copyfile(str(src), str(tmp))
    os.replace(str(tmp), str(dest))
    return True


def refresh_installed(src: Path | None = None, version: str | None = None) -> bool:
    """Bring ~/.caddis/statusline.py up to this plugin's copy (session-start hook).

    Why (20 Oct 2026): only --install copied the renderer, so a caddis update never reached it, and an old copy
    kept opening console windows. Nothing happens unless it was installed; only a newer plugin version copies
    (an older session never downgrades); a source checkout has no version and never copies."""
    src = Path(src or Path(__file__).resolve())
    version = plugin_version() if version is None else version
    if not INSTALLED_SCRIPT.is_file() or _version_key(version) is None:
        return False
    try:
        stamped = VERSION_STAMP.read_text(encoding="utf-8").strip()
    except OSError:
        stamped = ""
    old = _version_key(stamped)
    if old is not None and old >= _version_key(version):
        return False
    try:
        copied = _copy_with_backup(src, INSTALLED_SCRIPT)
        VERSION_STAMP.write_text(version + "\n", encoding="utf-8")
        return copied
    except OSError:
        return False  # a session start must never fail over the status line


def python_command() -> str:
    # A name, not an absolute path: both hosts inherit PATH, and a name survives a Python upgrade.
    return next((c for c in ("python", "python3") if shutil.which(c)), "python")


def install(hosts, dry_run: bool = False) -> int:
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve()
    # A stable path: the plugin cache path holds the version and breaks on every upgrade.
    if not dry_run:
        _copy_with_backup(src, INSTALLED_SCRIPT)
        version = plugin_version()
        if _version_key(version) is not None:
            try:
                VERSION_STAMP.write_text(version + "\n", encoding="utf-8")
            except OSError:
                pass
    print("renderer -> %s" % INSTALLED_SCRIPT)
    if not CONFIG_PATH.exists():
        if not dry_run:
            CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
        print("config   -> %s (created)" % CONFIG_PATH)
    else:
        print("config   -> %s (kept, not overwritten)" % CONFIG_PATH)

    py = python_command()
    failures = 0
    for host in hosts:
        settings = HOST_SETTINGS[host]
        target = str(INSTALLED_SCRIPT)
        # Claude Code runs the command through a shell, so the path is quoted. agy splits the string itself and
        # keeps quotes as path characters (seen 27 Aug 2026), so a home with a space cannot be expressed.
        if host == "agy":
            if " " in target:
                print("  !! agy    home path contains a space (%s). Wire by hand; skipped." % target)
                failures += 1
                continue
            command = "%s %s --profile %s" % (py, target, host)
        else:
            command = '%s "%s" --profile %s' % (py, target, host)
        try:
            failures += wire_host(host, settings, command, dry_run)
        except Exception as exc:
            print("  !! %s: %s" % (host, exc))
            failures += 1
    return failures


def wire_host(host: str, settings_path: Path, command: str, dry_run: bool) -> int:
    if not settings_path.parent.exists():
        print("  -- %-6s not installed (%s missing) — skipped" % (host, settings_path.parent))
        return 0
    data = {}
    if settings_path.exists():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print("  !! %s: %s is not valid JSON (%s) — refusing to write" % (host, settings_path, exc))
            return 1
        if not isinstance(data, dict):
            print("  !! %s: %s is not a JSON object — refusing to write" % (host, settings_path))
            return 1

    # agy ignores a statusLine block without "enabled".
    entry = {"type": "command", "command": command, **({"enabled": True} if host == "agy" else {})}
    changed = data.get("statusLine") != entry
    data["statusLine"] = entry
    if host == "agy":
        title_entry = {"type": "command", "command": command.replace("--profile agy", "--title"), "enabled": True}
        changed = changed or data.get("title") != title_entry
        data["title"] = title_entry
    if not changed:
        print("  ok %-6s already wired" % host)
        return 0
    if not dry_run:
        if settings_path.exists():
            shutil.copyfile(str(settings_path), str(settings_path.with_suffix(settings_path.suffix + ".bak-caddis-statusline")))
        settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("  ok %-6s wired -> %s" % (host, settings_path))
    return 0


def check() -> int:
    print("renderer: %s %s" % (INSTALLED_SCRIPT, "(present)" if INSTALLED_SCRIPT.exists() else "(MISSING)"))
    print("config:   %s %s" % (CONFIG_PATH, "(present)" if CONFIG_PATH.exists() else "(defaults)"))
    bad = 0
    for host, settings_path in HOST_SETTINGS.items():
        if not settings_path.exists():
            print("  -- %-6s %s (not installed)" % (host, settings_path))
            continue
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except Exception:
            print("  !! %-6s %s is not valid JSON" % (host, settings_path))
            bad += 1
            continue
        entry = data.get("statusLine")
        cmd = str(entry.get("command", "")) if isinstance(entry, dict) else ""
        if isinstance(entry, dict) and "statusline.py" in cmd and "--profile " + host in cmd:
            print("  ok %-6s %s" % (host, cmd))
        else:
            print("  !! %-6s %s" % (host, "points elsewhere: " + cmd if isinstance(entry, dict) else "no statusLine configured"))
            bad += 1
        if host == "agy":
            t_entry = data.get("title")
            t_cmd = str(t_entry.get("command", "")) if isinstance(t_entry, dict) else ""
            if "statusline.py" in t_cmd and "--title" in t_cmd:
                print("  ok agy-title %s" % t_cmd)
            else:
                print("  -- agy-title not wired to statusline.py (run --install to wire)")
    return bad


SAMPLES = {
    "claude": {
        "cwd": os.getcwd(), "session_id": "a1b2c3d4-0000-0000-0000-000000000000",
        "model": {"display_name": "Opus 5.6 (1M context)"}, "workspace": {"current_dir": os.getcwd()},
        "effort": {"level": "high"},
        "context_window": {
            "context_window_size": 1_000_000, "total_input_tokens": 412_000, "used_percentage": 41.2,
            "current_usage": {"input_tokens": 12_000, "cache_read_input_tokens": 386_000,
                              "cache_creation_input_tokens": 14_000, "output_tokens": 3_100},
        },
    },
    "agy": {
        "cwd": os.getcwd(), "session_id": "9f8e7d6c-0000-0000-0000-000000000000",
        "agent_state": "working", "model": {"display_name": "Gemini Neon (High)", "effort": "high"},
        "workspace": {"current_dir": os.getcwd()},
        "context_window": {
            "context_window_size": 1_048_576, "total_input_tokens": 88_244, "total_output_tokens": 61_074,
            "current_usage": {"input_tokens": 63_382, "cache_read_input_tokens": 20_857, "output_tokens": 346},
            "used_percentage": 14.24,
        },
        "cost": {"total_cost_usd": 0.42},
    },
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="caddis status line — one renderer, every host.")
    parser.add_argument("--profile", choices=sorted(RENDERERS), default="claude")
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--host", choices=["claude", "agy", "both"], default="both")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--sample", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument("--title", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args(argv)

    if args.refresh:
        refresh_installed()
        return 0  # silent and never failing: it runs at every session start
    # The line is Unicode: the Windows default cp1252 raises on the glyphs.
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if args.title:
        cwd = os.getcwd()
        repo = os.path.basename(cwd) or cwd
        branch = git_facts(cwd).get("branch", "")
        print(f"agy: {repo} [{branch}]" if branch else f"agy: {repo}", flush=True)
        return 0
    if args.install:
        hosts = ["claude", "agy"] if args.host == "both" else [args.host]
        return 1 if install(hosts, args.dry_run) else 0
    if args.check:
        return 1 if check() else 0

    cfg = load_config()
    if args.no_color:
        cfg["color"] = False
    t0 = time.time()
    if args.sample:
        data = SAMPLES[args.profile]
    else:
        try:
            raw = sys.stdin.read()
        except Exception as e:
            _debug_log(f"stdin.read exception: {e}")
            raw = ""
        _debug_log(f"stdin read: {len(raw)} bytes in {time.time()-t0:.3f}s")
        _debug_log("stdin json: " + raw[:20 * 1024].replace("\r", " ").replace("\n", " "))
        start = raw.find("{")  # skips a UTF-8 BOM or leading noise
        try:
            data = json.loads(raw[start:]) if start >= 0 else {}
        except Exception as e:
            _debug_log(f"json.loads exception: {e}")
            data = {}
        if not isinstance(data, dict):
            data = {}

    try:
        line = RENDERERS[args.profile](data, cfg)
        _debug_log(f"Rendered in {time.time()-t0:.3f}s")
    except Exception:
        if os.environ.get("CADDIS_STATUSLINE_DEBUG"):
            import traceback
            _debug_log(f"Renderer exception: {traceback.format_exc()}")
        line = os.path.basename(os.getcwd())  # a status line must never break the host

    try:
        print(line)
        sys.stdout.flush()
        _debug_log(f"Printed and flushed in {time.time()-t0:.3f}s")
    except (BrokenPipeError, OSError) as e:
        # agy closes the pipe when it cancels a render; devnull stops a second error at exit.
        _debug_log(f"BrokenPipeError on flush: {e}")
        try:
            devnull = open(os.devnull, "w")
            os.dup2(devnull.fileno(), sys.stdout.fileno())
        except Exception:
            pass
    except Exception as e:
        _debug_log(f"Flush exception: {e}")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except BaseException:
        if os.environ.get("CADDIS_STATUSLINE_DEBUG"):
            import traceback
            _debug_log(f"Unhandled exception in main: {traceback.format_exc()}")
        code = 0
    try:
        sys.stdout.flush()
    except Exception:
        pass
    _debug_log(f"EXIT with code {code}")
    os._exit(code)
