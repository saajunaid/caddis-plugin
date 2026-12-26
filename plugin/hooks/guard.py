"""PreToolUse guard — a deterministic safety net for destructive tool calls.

Classifies a pending Bash/PowerShell/Edit/Write/MultiEdit/Read/Grep into a risk tier and tells Claude
Code to **deny** (block) or **ask** (confirm) before it runs; low-risk calls emit nothing and fall
through to the normal permission flow. Ported from fann-core's permissions model. Pure
Python, cross-platform, no third-party deps.

Tiers:
  deny  — writing OR READING a secret file (.env*, *.pem/*.key, **/secrets/**,
          **/.secrets/**, credentials), copying/moving onto one through the shell, reading one via cat/type/
          Get-Content/etc. or an inline python/node one-liner, or a catastrophic shell command
          (rm -rf / ~ /* $HOME / drive-root, find -delete from root, fork bomb, dd to a device,
          mkfs, recursive chmod 777 on root), or a commit that takes more than named files
          (git add -A/./-u/<directory>, git commit -a). Blocked outright.
          `CADDIS_GUARD_ALLOW_ENV=1` (1/true/yes/on) lifts every env-file read/write deny (`.env*`, `*.env`,
          `~/.caddis/keys.env`; tools and shell); secrets folders and key files stay denied. Always denied, switch or
          not: `git add`/`git stage`/`git commit`/`git mv`/`git update-index` naming an env file (templates such as
          `.env.example` are fine) and `git push --no-verify`: env files never go into git.
          Guard self-unlock: an agent write that adds, changes or removes a guard switch (CADDIS_GUARD_ALLOW_ENV,
          CADDIS_GUARD_DISABLED, CADDIS_GUARD_MODE, CADDIS_ALLOW_PUBLISH, disableAllHooks) in a Claude Code settings
          file or a shell profile, or sets one in the user environment (setx), is denied. The owner sets them by hand,
          or (Claude Code only) an agent right after the owner picks a Yes answer that names the switch, to a question
          naming it (owner_switch_approval). An agent write to a session transcript (<config>/projects/**/*.jsonl) is denied.
  ask   — consequential-but-legit: lockfile / CI-workflow writes; rm -rf <path>, find -delete,
          git force-push / reset --hard / clean -f / history rewrite, DB drop, package publish,
          piping a download into a shell, a git tree move (switch, rebase, pull, ...) in a checkout whose
          AGENTS.md says `Shared checkout: yes` (deny when headless). The user confirms. (Routine config like package.json/
          tsconfig is NOT gated — frequent and not dangerous; over-prompting gets the guard disabled.)
  (also deny: a write of a file directly at a drive root, `E:/x` or `/x`; never `rm`, Claude Code checks that)
  allow — everything else; the hook stays silent so normal handling applies.

Escape hatch: `.caddis/config.toml [guard] allow = ["substr", ...]` may only DOWNGRADE an `ask`
to `allow` (it can never override a `deny`); it matches the command/path value. Use specific strings.

Kill switch (robustness #13): a model can write files, so no file can turn the guard off.
  * env var `CADDIS_GUARD_DISABLED=1` (also 1/true/yes/on) is the only full off (every tier, deny included),
    and only in an interactive session. Under `CADDIS_HEADLESS=1` it acts as deny-only.
  * `.caddis/config.toml [guard] enabled = false` (or `mode = "off"`) acts as deny-only: no prompts, every
    deny stays. A write to any `.caddis/config.toml` or `~/.caddis/*.toml` asks, by tool and through the shell.

Failure (robustness #13): hooks.json gives this hook `timeout: 30` and `onFailure: "block"`, so a hang or a
crash blocks the call. An internal error denies a shell or write call ("guard error: ..."); only a payload
that is not a JSON object stays open, because then there is no call to judge.

Artifact dir: reads `.caddis/config.toml`.
The name is duplicated from scripts/claudster_config.py ON PURPOSE — this hook runs on EVERY tool
call and is safety-critical, so it stays import-free and self-contained (see the module list above).
"""
from __future__ import annotations

import fnmatch
import json
import math
import os
import posixpath
import re
import shlex
import stat
import subprocess
import sys
import time

# Functional identity, mirrored from scripts/claudster_config.py (see the note above).
_ARTIFACT_DIR = ".caddis"
_ENV_PREFIX = "CADDIS"

# ── protected-path rules (write → deny) ──────────────────────────────────────
_SECRET_BASENAMES = {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials",
                     ".npmrc", ".pypirc", ".netrc", ".pgpass", ".htpasswd"}
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
_ENV_RE = re.compile(r"(^|/)\.env(\.|$)", re.I)
_ENV_EXAMPLE_RE = re.compile(r"\.env(\.[\w-]+)*\.(example|sample|template|dist)$", re.I)
_SECRET_GLOB_CANDIDATES = (
    ".env", ".env.local", ".env.production", ".env.development",
    "x.pem", "x.key", "id_rsa", "keys.env", "secrets.json",
)
# CADDIS_GUARD_ALLOW_ENV=1 (owner final rule, 9 Dec 2026) lifts every env-file read/write deny: .env*, *.env and
# keys.env, for tools and shell. Staging or committing an env file stays denied (git_env_stage_reason). Secrets folders and key files (*.pem, *.key, ...) stay denied. Read from this hook's own
# environment only (Claude Code passes the settings `env` block; the model's shell cannot change it), like
# CADDIS_GUARD_DISABLED. It also works headless. The env names leave the Grep-glob candidates while it is on.
_ALLOW_ENV_VAR = f"{_ENV_PREFIX}_GUARD_ALLOW_ENV"
_ENV_GLOB_CANDIDATES = (".env", ".env.local", ".env.production", ".env.development", "keys.env")


def env_files_allowed() -> bool:
    """True when CADDIS_GUARD_ALLOW_ENV is 1/true/yes/on (stripped, any case): agents may use every env file."""
    return str(os.environ.get(_ALLOW_ENV_VAR, "")).strip().lower() in _TRUTHY


def _secret_env_path(p: str) -> bool:
    """`p` (slashes normalised) is a secret `.env*` file the guard denies now: not an example, switch off."""
    return bool(_ENV_RE.search(p)) and not _ENV_EXAMPLE_RE.search(p) and not env_files_allowed()

# Lockfiles are normally regenerated by the package manager, so a hand-edit is unusual enough to
# confirm. Routine manifests (package.json/tsconfig) are deliberately NOT gated — too frequent, not risky.
_ASK_BASENAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock",
                  "uv.lock", "composer.lock", "gemfile.lock"}
_CI_WORKFLOW_RE = re.compile(r"(^|/)(\.github|\.gitea)/workflows/", re.I)


# ── no temp files at a drive root (write -> deny) ────────────────────────────
# Agents leave temp files at a drive root (`E:/tmp_x.css`, `/tmp_x.py`). Claude Code then blocks the clean-up `rm` on
# a "critical path" and nothing can approve it. So the guard refuses the WRITE. It never touches `rm`.
_ROOT_DRIVE = re.compile(r"^[A-Za-z]:/([^/]+)$")        # E:/name
_ROOT_GITBASH = re.compile(r"^/[A-Za-z]/([^/]+)$")      # /e/name
_ROOT_POSIX = re.compile(r"^/([^/]+)$")                 # /name
# A bare `/tmp` is a folder, not a file: `cp a /tmp` and `mv a /tmp` name a folder.
_POSIX_ROOT_DIRS = frozenset({"tmp", "dev", "etc", "usr", "var", "home", "opt", "mnt", "bin", "sbin", "lib", "lib64",
                              "proc", "sys", "run", "root", "srv", "boot", "media", "snap", "cygdrive", "mingw64"})
_ROOT_ADVICE = ("Write temp files in your session scratchpad or E:\\Projects\\.worktrees, "
                "never at a drive root.")


def root_write_reason(path: str) -> str:
    """The deny reason when ``path`` is a file directly in a filesystem root (`E:/x`, `/x`, `/e/x`), else ''.
    The path is normalized first: mixed slashes and `..` resolve. A deeper path is fine."""
    raw = (path or "").strip().strip("'\"")
    if not raw or raw.endswith(("/", "\\")):  # a trailing separator names a folder
        return ""
    p = re.sub(r"/+", "/", raw.replace("\\", "/"))
    drive = re.match(r"^([A-Za-z]:)(/.*)?$", p)
    if drive:
        p = drive.group(1) + posixpath.normpath(drive.group(2) or "/")
        hit = _ROOT_DRIVE.match(p)
    elif p.startswith("/"):
        p = posixpath.normpath(p)
        hit = _ROOT_GITBASH.match(p)
        if not hit:
            hit = _ROOT_POSIX.match(p)
            if hit and hit.group(1).lower() in _POSIX_ROOT_DIRS:
                hit = None
    else:
        return ""
    if not hit or hit.group(1) in (".", ".."):
        return ""
    return f"writes a file at a drive root ({raw}). {_ROOT_ADVICE}"


# Only tools whose -o / -O / --output names an output FILE. `grep -o` and `rg -o` print only the match, so they
# are not here.
_OUTPUT_FLAG_TOOLS = frozenset({"curl", "wget", "gcc", "g++", "cc", "c++", "clang", "clang++", "sort", "go"})
_OUTPUT_FLAGS = ("-o", "-O", "--output", "--output-file")


def _output_flag_targets(args: list[str]) -> list[str]:
    """The values of -o / -O / --output / --output-file (also `--output=x`) in one tool call."""
    out = []
    for i, word in enumerate(args):
        if word in _OUTPUT_FLAGS and i + 1 < len(args):
            out.append(args[i + 1])
        elif word.startswith(("--output=", "--output-file=")):
            out.append(word.split("=", 1)[1])
    return out


def _root_write_targets(command: str) -> list[str]:
    """Paths a shell command writes through `touch` and the output flags of the tools above. The redirects, `tee`,
    `cp`/`mv` and the PowerShell writers come from _shell_write_targets. Best-effort: a miss allows the call."""
    out: list[str] = []
    try:
        for name, _cwd, _sub, args in _tool_calls(command, None, _OUTPUT_FLAG_TOOLS | {"touch"}):
            out += [a for a in args if not a.startswith("-")] if name == "touch" else _output_flag_targets(args)
    except Exception:  # noqa: BLE001 - a tokenizer failure allows the call
        pass
    return out


def classify_write(file_path: str) -> tuple[str, str]:
    """Risk tier (deny|ask|allow) + reason for writing/editing ``file_path``."""
    p = file_path.replace("\\", "/").rstrip(". ")
    parts = [seg.lower() for seg in p.split("/") if seg]
    base = parts[-1] if parts else ""

    if any(seg in ("secrets", ".secrets") for seg in parts):
        return "deny", f"writes into a secrets directory ({base})"
    if ".git" in parts[:-1]:
        return "deny", "writes into the .git internal directory"
    if _secret_env_path(p):
        return "deny", f"writes an environment/secret file ({base})"
    if base in _SECRET_BASENAMES or any(base.endswith(s) for s in _SECRET_SUFFIXES):
        return "deny", f"writes a credential/key file ({base})"
    why = hub_dir_reason(file_path)
    if why:
        return "deny", why

    why = root_write_reason(file_path)
    if why:
        return "deny", why

    why = guard_config_reason(file_path)
    if why:
        return "ask", why
    if base in _ASK_BASENAMES:
        return "ask", f"edits a lockfile ({base})"
    if _CI_WORKFLOW_RE.search(p):
        return "ask", "edits a CI/CD workflow"
    return "allow", ""


# ── the guard's own config (robustness #13) ──────────────────────────────────
# `[guard]` settings relax the guard, and a model or a tracked file could write them. A write to any
# `.caddis/config.toml` or to `~/.caddis/*.toml` asks. guard_agy.py carries a copy; test_guard_agy.py checks it.
_WHY_CONFIG = "edits caddis config ({}); a guard setting there can relax the guard, so confirm the change is yours"


# The home folder as a shell spells it: PowerShell `$env:USERPROFILE` / `$env:HOME` / `$HOME`, bash `$HOME` /
# `${HOME}` / `$USERPROFILE` / `${USERPROFILE}`, cmd `%USERPROFILE%` / `%HOME%`; `~user` is out of scope. Each
# becomes `~`, which _home_path expands from os.path.expanduser("~") (os.path.expandvars knows neither `$env:` nor
# an unset HOME on Windows).
_HOME_VAR = re.compile(r"\$\{?env:(?:userprofile|home)\}?|\$\{(?:home|userprofile)\}|\$(?:home|userprofile)\b"
                       r"|%(?:userprofile|home)%", re.I)


def _home_path(raw: str) -> str:
    """``raw`` with a leading home spelling (`~`, `$HOME`, `$env:USERPROFILE`, `%USERPROFILE%`) made absolute."""
    raw = _HOME_VAR.sub("~", raw)
    if raw == "~" or raw[:2] in ("~/", "~\\"):
        raw = os.path.expanduser("~") + raw[1:]
    return raw


def guard_config_reason(path: str) -> str:
    """The ask reason when ``path`` is a `.caddis/config.toml` or a `~/.caddis/*.toml`, else ''."""
    if not isinstance(path, str):
        return ""
    raw = path.strip().strip("'\"")
    parts = [seg.lower() for seg in raw.replace("\\", "/").rstrip(". ").split("/") if seg]
    if not parts or not parts[-1].endswith(".toml"):
        return ""
    if len(parts) >= 2 and parts[-2] == _ARTIFACT_DIR and parts[-1] == "config.toml":
        return _WHY_CONFIG.format(parts[-1])
    full = os.path.abspath(os.path.normpath(_home_path(raw).replace("\\", "/")))
    home = os.path.join(os.path.expanduser("~"), _ARTIFACT_DIR)
    if os.path.normcase(os.path.realpath(os.path.dirname(full))) == os.path.normcase(os.path.realpath(home)):
        return _WHY_CONFIG.format(f"~/{_ARTIFACT_DIR}/{parts[-1]}")
    return ""


# ── guard switches (guard self-unlock, parking lot) ──────────────────────────
# The guard reads its switches only from its own process environment. Claude Code builds that from the `env` block
# of its settings files, a shell profile feeds a session started from that shell, and a user env var (setx) reaches
# every new process, agy and Codex too. An agent that adds, changes or removes a switch there sets the guard for the
# next session, so that agent write denies, by tool and through the shell. The owner edits these by hand. Reads,
# other keys, env files and keys.env stay free. guard_agy.py carries a copy; test_guard_agy.py checks it.
# The shell rules are simple text rules that lean to deny (review round 2): a false deny is fine, a bypass is not.
_GUARD_SWITCHES = (f"{_ENV_PREFIX}_GUARD_ALLOW_ENV", f"{_ENV_PREFIX}_GUARD_DISABLED", f"{_ENV_PREFIX}_GUARD_MODE",
                   f"{_ENV_PREFIX}_ALLOW_PUBLISH", "disableAllHooks")
_SWITCH_CANON = {name.upper(): name for name in _GUARD_SWITCHES}
_SWITCH_NAME = re.compile("|".join(_GUARD_SWITCHES), re.I)
# The env switch names, found again after the pieces a shell joins are put together (`'CADDIS_GUARD_' + 'MODE'`).
_SWITCH_ENV_NAME = re.compile("|".join(n for n in _GUARD_SWITCHES if n.startswith(_ENV_PREFIX)), re.I)
_SWITCH_JOIN = str.maketrans("", "", " \t\r\n\"'`\\^+")
_SWITCH_DROP = str.maketrans("", "", "\"'`\\^")  # quotes and the bash, PowerShell and cmd escape characters
# A switch and its value as JSON (`"K": "1"`), a shell (`K=1`, `$env:K = '1'`) or TOML spells it.
_SWITCH_PAIR = re.compile("(" + "|".join(_GUARD_SWITCHES) + ")"
                          r"[\"']?\s*[:=]?\s*(\"[^\"]*\"|'[^']*'|[^\s,;}\]\"')]*)", re.I)
_JSON_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")  # `"CADDIS_GUARD_\u0044ISABLED"` is the same key to a JSON reader
_HEX_ESCAPE = re.compile(r"\\x([0-9a-fA-F]{2})")  # `printf 'CADDIS_GUARD_\x44ISABLED'` writes the same name
_PROFILE_NAMES = frozenset({".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zshenv", ".zprofile",
                            ".zlogin"})
_SETTINGS_NAMES = ("settings.json", "settings.local.json")
_SWITCH_FILE_TEXT = re.compile(r"\.claude[\\/]+settings(?:\.local)?\.json|managed-settings\.json", re.I)
_SWITCH_INLINE = re.compile(r"\b(?:python\d?|py|node|ruby|perl|deno|bun)\b\s+(?:-c|-e)\b"
                            r"|\[(?:system\.)?io\.file\]\s*::", re.I)
# A write call in code. Anchored, so a message that says "rename" or prints with sys.stdout.write is not one.
_SWITCH_WRITE_HINT = re.compile(r"open\s*\([^)]*['\"][rbt]*[wax+][rwxabt+]*['\"]|(?<!stdout)(?<!stderr)\.write\s*\("
                                r"|write_?(?:all)?(?:text|lines|bytes)|writefile|append(?:all)?text|\bdump\s*\("
                                r"|set-content|add-content|out-file|\bsponge\b"
                                r"|\bos\.rename\b|\.rename\s*\(|\brename-item\b|\bmove-item\b|\bmv\b"
                                r"|os\.replace|copyfile|shutil\.(?:copy|move)", re.I)
# An env setter anywhere in the text: setx, SetEnvironmentVariable, reg add/import, Set-ItemProperty (alias sp),
# New-ItemProperty, launchctl setenv, systemctl set-environment, Registry SetValue / winreg SetValueEx, wmic.
_ENV_SETTER = re.compile(r"\bsetx\b|setenvironmentvariable|\breg(?:\.exe)?\s+(?:add|import)\b"
                         r"|\b(?:set|new)-itemproperty\b|\bsp\b|\blaunchctl\s+setenv\b|\bset-environment\b"
                         r"|\bsetvalue(?:ex)?\b|\bwmic\b", re.I)
_REG_IMPORT = re.compile(r"\breg(?:\.exe)?\s+import\b", re.I)
# The only shell commands an owner chat approval lifts: one `setx <SWITCH> <value>`, or one
# `[Environment]::SetEnvironmentVariable('<SWITCH>', '<value>', 'User')`, with a literal value and nothing else.
_APPROVABLE_SETTER = re.compile(
    r"setx\s+(?P<setx>" + "|".join(_GUARD_SWITCHES) + r")\s+(?:'[\w.:-]*'|\"[\w.:-]*\"|[\w.:][\w.:-]*)"
    r"|\[(?:system\.)?environment\]::setenvironmentvariable\(\s*'(?P<dotnet>" + "|".join(_GUARD_SWITCHES) + r")'"
    r"\s*,\s*'[\w.:-]*'\s*,\s*'user'\s*\)", re.I)
# One git or gh statement that carries a message: none of these anywhere (a separator, a pipe, a subshell or
# PowerShell sub-expression, a backtick, a redirection, a new line), so its text is a message, never a command.
_MESSAGE_BREAK = re.compile(r"[;&|<>()`\r\n]")
_MESSAGE_SUBCOMMANDS = {"git": ("commit", "tag", "notes", "merge"), "gh": ("pr", "issue", "release", "api")}
# PowerShell `$PROFILE` (and `$PROFILE.CurrentUserAllHosts`, ...). The tokenizer splits on `$`, so it becomes the
# marker first.
_PROFILE_VAR = re.compile(r"\$\{?profile\b[\w.]*\}?", re.I)
_PROFILE_MARK = "caddis-profile-var"
# Any other shell variable (`$CFG`, `${CFG}`, `$env:CFG`) becomes `%CFG%`: the tokenizer keeps it, and _UNEXPANDED sees it.
_SHELL_VAR = re.compile(r"\$\{?(?:env:)?([A-Za-z_]\w*)\}?", re.I)
# Programs that delete, move away or rewrite a file named as a plain argument (`jq ... | sponge settings.json`).
_SWITCH_REMOVERS = frozenset({"rm", "del", "erase", "unlink", "shred", "truncate", "remove-item", "ri", "sponge",
                              "clear-content", "clc", "mv", "move", "move-item", "mi", "rename-item", "rni", "ren"})
_SWITCH_REMOVER_WORD = re.compile(r"\b(?:" + "|".join(sorted(_SWITCH_REMOVERS)) + r")\b", re.I)
# A cheap first test on a path with quotes and escapes dropped: a word of every switch file name, a glob or a variable.
_SWITCH_FILE_HINT = re.compile(r"settings|profile|bash|zsh|login|[*?\[$%]")
_HINT_DROP = str.maketrans("", "", "\"'\\`")
_UNEXPANDED = re.compile(r"\$|%[^%/\\\s]+%")  # a shell variable the guard cannot expand (the home ones are expanded)
_ONLY_WILDCARDS = re.compile(r"[*?]+")
# Review round 3: a glob file name names managed-settings.json or a profile only in that file's own folder.
_MANAGED_DIRS = ("C:/ProgramData/ClaudeCode", "/etc/claude-code", "/Library/Application Support/ClaudeCode")
_PS_PROFILE_DIRS = ("documents/powershell", "documents/windowspowershell")
# Quotes and escapes dropped with `\` read as a space, so a folder never glues onto a command (`System32\reg.exe`).
_SWITCH_SPACE = str.maketrans({"\\": " ", '"': None, "'": None, "`": None, "^": None})
_LINE_JOIN = re.compile(r"[\\`]\r?\n")  # a bash `\` or PowerShell backtick line continuation
# A `cd` the tokenizer follows, and the ones it cannot (a stack: popd, Push-Location, Pop-Location).
_CD_HINT = re.compile(r"\b(?:cd|chdir|pushd|popd|set-location|push-location|pop-location|sl)\b", re.I)
_CD_UNREAD = re.compile(r"\b(?:popd|push-location|pop-location)\b", re.I)
_WHY_SWITCH = ("only the owner sets guard switches: by hand, or in Claude Code by an agent right after the owner "
               "picks a Yes answer that names the switch (\"Yes, set <SWITCH>\") to a question that names it")
_WHY_SETTINGS_SHELL = ("a shell write cannot be checked for guard switches, so an agent edits a settings file with the "
                       "Edit tool")


def _unescape_switch(text: str) -> str:
    """'text' with `\\uXXXX` (JSON) and `\\xHH` (printf, echo -e, sed) escapes decoded: a spelled-out switch
    name is seen."""
    if "\\" not in text:  # cheap test first: most commands hold no escape
        return text
    text = _JSON_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    return _HEX_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)


def _switch_found(text) -> set:
    """The guard switches (canonical names) 'text' names, however a shell spells them: `\\u` and `\\x` escapes decoded,
    quotes and escape characters dropped, and an env switch name joined across `+`, spaces and quotes."""
    if not isinstance(text, str):
        return set()
    text = _unescape_switch(text)
    joined = text.translate(_SWITCH_JOIN)
    low = joined.lower()
    if "caddis" not in low and "disableallhooks" not in low:  # cheap test first: most text names no switch
        return set()
    found = _SWITCH_NAME.findall(text) + _SWITCH_NAME.findall(text.translate(_SWITCH_DROP))
    found += _SWITCH_ENV_NAME.findall(joined)
    return {_SWITCH_CANON[m.upper()] for m in found}


def _message_only(command: str) -> bool:
    """'command' is ONE git or gh statement that carries a message (`git commit -m`, `gh pr create --body`): no
    separator, pipe, subshell, backtick, redirection or new line anywhere. The setter and reg import rules skip it."""
    c = command.strip()
    if _MESSAGE_BREAK.search(c):
        return False
    words = c.split(None, 2)
    return len(words) > 1 and words[1].lower() in _MESSAGE_SUBCOMMANDS.get(_ga_name(words[0]), ())


def _claude_dirs() -> set:
    """The real Claude Code config folders, normcased: ~/.claude and CLAUDE_CONFIG_DIR (a junction, another name)."""
    return {os.path.normcase(os.path.realpath(p))
            for p in (os.path.join(os.path.expanduser("~"), ".claude"), _claude_config_dir())}


def _switch_spellings(path: str, shell: bool) -> list:
    """The paths 'path' can open, spelled as _hub_clean spells them: quotes (and in a shell, escapes) removed, a home
    spelling made `~`, an NTFS stream (`::$DATA`) and trailing dots and spaces cut."""
    raw = path.strip().strip("'\"")
    return list(dict.fromkeys(_hub_clean(_HOME_VAR.sub("~", s)) for s in _hub_spellings(raw, shell)))


def _switch_abs(clean: str, root: str | None) -> str:
    """The absolute path of a _switch_spellings path: home expanded, Git Bash `/c/x` read as `C:/x`, relative to
    'root'."""
    p = _home_path(clean)
    if os.name == "nt" and re.match(r"^/[A-Za-z]/", p):  # Git Bash spells C:/x as /c/x
        p = p[1] + ":" + p[2:]
    return os.path.normpath(p if os.path.isabs(p) else os.path.join(root or os.getcwd(), p))


def _switch_bases(clean: str, root: str | None, cwds) -> list:
    """The folders a relative path resolves against: 'cwds' (the folders a shell command runs in, None for one the
    guard cannot tell), else 'root'. An absolute path needs no folder."""
    if not cwds or os.path.isabs(_home_path(clean)):
        return [root or os.getcwd()]
    return list(cwds)


def _switch_kind(path, shell: bool = False, root: str | None = None) -> str:
    """'settings' for a Claude Code settings file (`.claude/settings.json`, `.claude/settings.local.json`, those
    names in the real ~/.claude or CLAUDE_CONFIG_DIR, `managed-settings.json`), 'profile' for a shell profile, else ''.
    `.` and `..` segments apply. 'shell' is True for a path a shell reads: quotes, escapes and globs apply, and a
    settings name behind a variable the guard cannot expand counts."""
    return _switch_match(path, shell, root)[0]


def _switch_in_config(clean: str, parts: list, shell: bool, root: str | None, cwds) -> bool:
    """The folder of _switch_spellings path 'clean' is a `.claude` folder or a Claude Code config folder (~/.claude,
    CLAUDE_CONFIG_DIR), or in a shell one the guard cannot tell: a variable, a relative path after a `cd` it cannot
    follow, or a glob that matches a config folder."""
    if len(parts) >= 2 and _hub_seg_is(parts[-2], ".claude", shell):
        return True
    if shell and _UNEXPANDED.search(clean):
        return True  # `$X/settings.json`: the folder cannot be told
    if clean.startswith("//"):
        return False  # never resolve a UNC path (a network call)
    for base in _switch_bases(clean, root, cwds):
        if base is None:
            return True
        folder = os.path.dirname(_switch_abs(clean, base))
        if _hub_seg_is(os.path.basename(folder).lower(), ".claude", shell):
            return True  # `cd .claude && rm settings.json`
        if shell and _HUB_GLOB.search(folder):
            pattern = os.path.normcase(folder)
            plain = {os.path.normcase(os.path.abspath(p))
                     for p in (os.path.join(os.path.expanduser("~"), ".claude"), _claude_config_dir())}
            if any(fnmatch.fnmatchcase(d, pattern) for d in _claude_dirs() | plain):
                return True
        elif os.path.normcase(os.path.realpath(folder)) in _claude_dirs():
            return True
    return False


def _switch_match(path, shell: bool = False, root: str | None = None, cwds=None) -> tuple[str, str]:
    """(_switch_kind, the file name as the matching spelling opens it), or ('', ''). In a shell the file name is a
    case-insensitive glob: `settings.*`, `settings.jso?`, `set*s.json` name a settings file. A name of wildcards only
    (`*`, `?`) counts only in a config folder, so `build/settings/*` stays free. 'cwds' (a shell command's folders)
    resolve a relative path."""
    if not isinstance(path, str) or not _SWITCH_FILE_HINT.search(path.lower().translate(_HINT_DROP)):
        return "", ""  # cheap test first: most write targets name no switch file
    for clean in _switch_spellings(path, shell):
        parts = _hub_parts(clean)
        if not parts:
            continue
        base = parts[-1]
        glob = shell and bool(_HUB_GLOB.search(base))
        if glob and _ONLY_WILDCARDS.fullmatch(base):
            if _switch_in_config(clean, parts, shell, root, cwds):
                return "settings", base
            continue

        def names(name: str) -> bool:
            return base == name or (glob and fnmatch.fnmatchcase(name, base))

        def placed(kind: str) -> bool:  # a glob name counts only in the file's own folder (`rm build/*.json` is free)
            return not glob or _switch_glob_placed(clean, root, cwds, kind)
        if names("managed-settings.json") and placed("managed"):
            return "settings", base
        if any(names(name) for name in _PROFILE_NAMES) and placed("home"):
            return "profile", base
        if ((base.endswith("profile.ps1") or names("microsoft.powershell_profile.ps1") or names("profile.ps1"))
                and placed("ps")):
            return "profile", base
        if any(names(name) for name in _SETTINGS_NAMES) and _switch_in_config(clean, parts, shell, root, cwds):
            return "settings", base
    return "", ""


def _switch_glob_placed(clean: str, root: str | None, cwds, kind: str) -> bool:
    """The folder of glob path 'clean' (_switch_spellings) can be the folder of the switch file 'kind' names:
    'managed' a managed-settings folder, 'home' the home folder (bash and zsh profiles), 'ps' a PowerShell profile
    folder (Documents/PowerShell, Documents/WindowsPowerShell, the folder of $PROFILE). A folder the guard cannot tell
    (a variable, a `cd` it cannot follow) or a glob folder that can match one counts."""
    if _UNEXPANDED.search(clean):
        return True  # `$X/*.json`: the folder cannot be told
    if clean.startswith("//"):
        return False  # never resolve a UNC path (a network call)
    dirs = {"managed": _MANAGED_DIRS, "home": (os.path.expanduser("~"),),
            "ps": (os.path.dirname(os.environ.get("PROFILE") or ""),)}[kind]
    known = {os.path.normcase(f(d)).lower() for d in dirs if d for f in (os.path.abspath, os.path.realpath)}
    tails = {os.path.normcase(t) for t in _PS_PROFILE_DIRS} if kind == "ps" else set()
    for base in _switch_bases(clean, root, cwds):
        if base is None:
            return True
        folder = os.path.normcase(os.path.abspath(os.path.dirname(_switch_abs(clean, base)))).lower()
        tail = os.path.join(os.path.basename(os.path.dirname(folder)), os.path.basename(folder))
        if _HUB_GLOB.search(folder):
            if "**" in folder:  # a recursive glob matches zero or more folders: any known folder under its prefix
                segs = re.split(r"[\\/]", folder)
                cut = next(i for i, s in enumerate(segs) if _HUB_GLOB.search(s))
                prefix = os.sep.join(segs[:cut])  # the deepest folder before the first glob segment
                if not prefix.strip(os.sep) or prefix.endswith(":"):
                    return True  # a glob at the root or drive: the folder cannot be told
                home = os.path.normcase(os.path.expanduser("~")).lower()
                under = [d for d in known] + [os.path.join(home, os.path.normcase(t)) for t in tails]
                for pre in {prefix, os.path.normcase(os.path.realpath(prefix)).lower()}:  # a link to the folder
                    if any(d == pre or d.startswith(pre.rstrip(os.sep) + os.sep) for d in under):
                        return True
                    if any(pre == nt or pre.endswith(os.sep + nt) for nt in (os.path.normcase(t) for t in tails)):
                        return True  # a profile folder under another parent (OneDrive, another user)
            if any(fnmatch.fnmatchcase(d, folder) for d in known) or any(fnmatch.fnmatchcase(t, tail) for t in tails):
                return True
        elif folder in known or tail in tails or os.path.normcase(os.path.realpath(folder)).lower() in known:
            return True
    return False


def is_switch_file(path, shell: bool = False, root: str | None = None) -> bool:
    """True for a file that can set a guard switch for the next session: a Claude Code settings file or a shell
    profile (_switch_kind)."""
    return bool(_switch_kind(path, shell, root))


def _switch_file_text(path: str, root: str | None, shell: bool = False, cwds=None) -> str | None:
    """The text of switch file ``path`` ('' when it does not exist), or None when it exists but cannot be read, or
    when a shell path holds a glob, a variable the guard cannot expand, or a relative path after a `cd` it cannot
    follow. Every spelling the path can open is read, in every folder in 'cwds'."""
    texts = []
    for clean in _switch_spellings(path, shell):
        if shell and (_UNEXPANDED.search(clean) or _HUB_GLOB.search(clean)):
            return None
        for base in _switch_bases(clean, root, cwds):
            if base is None:
                return None
            try:
                with open(_switch_abs(clean, base), encoding="utf-8", errors="replace") as fh:
                    texts.append(fh.read(2_000_000))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                return None
    return "\n".join(texts)


def _switch_pairs(text) -> list:
    """Every guard switch in ``text`` with its value, in order: [(NAME, value), ...]. Case does not count."""
    if not isinstance(text, str):
        return []
    text = _JSON_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    return [(m.group(1).upper(), m.group(2).strip("\"'").strip().lower()) for m in _SWITCH_PAIR.finditer(text)]


def _profile_changes(before: str, after: str, pieces=()) -> set:
    """The switches (canonical names) a change of a shell profile touches. No comment parsing: an edit piece whose
    old or new text names a switch is a change, and so is a line naming a switch that differs between 'before' and
    'after' (a whole-file write). A `\\` or backtick line continuation joins lines first, and the switches the
    whole texts name are compared too (review round 3)."""
    names: set = set()
    for old, new in pieces:  # a `\\` or backtick continuation inside an edit piece joins first too
        names |= _switch_found(_LINE_JOIN.sub("", str(old))) | _switch_found(_LINE_JOIN.sub("", str(new)))
    before, after = _LINE_JOIN.sub("", str(before)), _LINE_JOIN.sub("", str(after))
    old_lines = [line.strip() for line in before.splitlines() if _switch_found(line)]
    new_lines = [line.strip() for line in after.splitlines() if _switch_found(line)]
    if old_lines != new_lines:
        for line in old_lines + new_lines:
            names |= _switch_found(line)
    return names | (_switch_found(before) ^ _switch_found(after))  # a name split across lines (`+`, quotes)


def _switch_names(*texts) -> str:
    names = set().union(*[_switch_found(t) for t in texts]) if texts else set()
    return ", ".join(sorted(names)) or "a guard switch"


def switch_change_reason(path: str, before: str, after: str, pieces=()) -> str:
    """The deny reason when the guard switches in ``after`` differ from ``before`` (added, changed, moved,
    removed), or when one (old, new) piece of an edit changes them. In a shell profile, any edit piece that names a
    switch, or any changed line that names one, is a change (_profile_changes)."""
    if _switch_kind(path) == "profile":
        changed = _profile_changes(before, after, pieces)
        if not changed:
            return ""
        names = ", ".join(sorted(changed))
    else:
        old, new = _switch_pairs(before), _switch_pairs(after)
        if old == new and all(_switch_pairs(o) == _switch_pairs(n) for o, n in pieces):
            return ""
        names = _switch_names(before, after, *[s for piece in pieces for s in piece])
    base = path.replace("\\", "/").rstrip("/").split("/")[-1]
    return f"changes a guard switch ({names}) in {base}; {_WHY_SWITCH}"


class _EveryProgram(frozenset):
    """A program set that holds every name, so _tool_calls yields every statement (with the folder it runs in)."""

    def __contains__(self, _name) -> bool:
        return True

    def __or__(self, _other):
        return self


def _switch_cwds(command: str, root: str | None) -> list:
    """The folders a shell command's relative paths can resolve against: the start folder and each folder a `cd` moves
    to (wrapped shells too). None stands for a folder the guard cannot tell (`cd $X`, `cd` alone, popd)."""
    start = root or os.getcwd()
    if not _CD_HINT.search(command):
        return [start]
    if _CD_UNREAD.search(command):
        return [start, None]
    marked = _SHELL_VAR.sub(lambda m: f"%{m.group(1)}%", _HOME_VAR.sub("~", command))  # `cd ~/$X`: a folder unknown
    calls = _tool_calls(marked, start, _EveryProgram())
    cwds = [start] + [cwd for _name, cwd, _sub, _args in calls]
    return list(dict.fromkeys(None if cwd is None or _UNEXPANDED.search(cwd) else cwd for cwd in cwds))


def _switch_targets(command: str, targets: list) -> list:
    """'targets' (the command's write targets), plus the targets read again with `$PROFILE` (as _PROFILE_MARK) and
    other variables kept (as `%NAME%`) and PowerShell backtick escapes dropped, and the files the command deletes,
    moves away or rewrites in place (rm, Remove-Item, mv, Rename-Item, sponge, truncate, ...)."""
    out = list(targets)
    marked = command
    if "$" in command or "`" in command:
        marked = _PROFILE_VAR.sub(_PROFILE_MARK, command)
        marked = _SHELL_VAR.sub(lambda m: f"%{m.group(1)}%", _HOME_VAR.sub("~", marked))
        marked = re.sub(r"`(?=\S)", "", marked)
        out += _shell_write_targets(marked)
    low = marked.lower().translate(_HINT_DROP)
    if _SWITCH_FILE_HINT.search(low) and (_SWITCH_REMOVER_WORD.search(low)
                                          or _SWITCH_REMOVER_WORD.search(marked.translate(_SWITCH_SPACE))):
        for _name, _cwd, _sub, args in _tool_calls(_HOME_VAR.sub("~", marked), None, _SWITCH_REMOVERS):
            out += [a for a in args if not a.startswith(("-", ">", "<"))]
    return out


def switch_shell_reason(command: str, targets: list, root: str | None = None) -> str:
    """The deny reason when a shell command sets a guard switch, else ''. ``command`` is the whole text (a heredoc
    body can carry the switch); ``targets`` are its write targets (_shell_write_targets of the heredoc-free text).
    Denies: a command that names a switch and holds an env setter anywhere (one git or gh message statement aside,
    _message_only); any write, delete or move of a Claude Code settings file (a shell write cannot be checked by
    value: the Edit tool can); a write to a shell profile when the command names a switch, the profile holds one, or
    the path cannot be read (a glob, a variable); a write to `$PROFILE`; a Claude Code settings file named with a write
    call in an interpreter one-liner or beside a switch name."""
    text = _unescape_switch(command)
    named = _switch_found(command)
    variants = (text, text.translate(_SWITCH_DROP), text.translate(_SWITCH_SPACE))
    if named and any(_ENV_SETTER.search(v) for v in variants) and not _message_only(command):
        return (f"shell command sets a guard switch ({', '.join(sorted(named))}) in the user environment; "
                f"{_WHY_SWITCH}")
    cwds = None
    for target in _switch_targets(command, targets):
        if _PROFILE_MARK in target.lower():
            return f"shell command writes the PowerShell profile ($PROFILE), a guard switch file; {_WHY_SWITCH}"
        if not _SWITCH_FILE_HINT.search(target.lower().translate(_HINT_DROP)):
            continue  # cheap test first: the folder list is read only for a target that can name a switch file
        if cwds is None:
            cwds = _switch_cwds(command, root)
        kind, base = _switch_match(target, True, root, cwds)
        if kind == "settings":
            return f"shell command writes {base}, a Claude Code settings file; {_WHY_SETTINGS_SHELL} ({_WHY_SWITCH})"
        if kind == "profile":
            held = _switch_file_text(target, root, True, cwds)
            if named or held is None or _switch_found(held):
                return (f"shell command writes {base}, which holds or would hold a guard switch; {_WHY_SWITCH} "
                        "(an agent edits other keys there with the Edit tool)")
    if (_SWITCH_FILE_TEXT.search(command) and _SWITCH_WRITE_HINT.search(command)
            and (named or _SWITCH_INLINE.search(command))):
        return f"shell command writes a Claude Code settings file; {_WHY_SETTINGS_SHELL} ({_WHY_SWITCH})"
    return ""


def _switch_shell_safe(command: str, targets: list, root: str | None) -> str:
    """switch_shell_reason; on an internal error it denies only a command that names a switch (fail closed for
    the switch keys, open for the rest: one rule must never switch off the others)."""
    try:
        return switch_shell_reason(command, targets, root)
    except Exception:  # noqa: BLE001
        if _SWITCH_NAME.search(_unescape_switch(command)):
            return f"guard error while checking a guard switch; {_WHY_SWITCH}"
        return ""


def _reg_import_safe(command: str) -> str:
    """The deny reason for `reg import` anywhere in the text (iex, cmd /c, a pipe into cmd, powershell -Command): a
    .reg file can set a guard switch in HKCU\\Environment with no name in the command. One git or gh message statement
    is free (_message_only). Always on (an owner chat approval never lifts it); an error is "no match"."""
    try:
        text = _unescape_switch(command)
        bare = text.translate(_SWITCH_DROP)
        if "import" not in bare.lower():  # cheap test first
            return ""
        spaced = text.translate(_SWITCH_SPACE)
        if any(_REG_IMPORT.search(v) for v in (text, bare, spaced)) and not _message_only(command):
            return ("shell command imports a registry file (reg import), which can set a guard switch with no "
                    "name in the command; only the owner imports registry files")
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""
    return ""


# True only while hook_decision checks a call again after an owner chat approval (owner_switch_approval).
_switch_rules_off = False


def switch_tool_reason(tool_name: str, path: str, tool_input: dict, root: str | None = None) -> str:
    """The deny reason when a Write, Edit or MultiEdit of switch file ``path`` changes a guard switch, else ''.
    The edit is applied to the file as it is on disk, so an edit of the value alone (`"0"` to `"1"`) is seen too,
    and each (old, new) piece is compared on its own as well. A file that exists but cannot be read denies (as the
    shell rule does): the edit cannot be checked against it."""
    texts = _switch_tool_texts(tool_name, path, tool_input, root)
    if texts is None:
        base = path.replace("\\", "/").rstrip("/").split("/")[-1]
        return f"cannot read {base} to check its guard switches; {_WHY_SWITCH}"
    return switch_change_reason(path, *texts)


def _switch_tool_texts(tool_name: str, path: str, tool_input: dict, root: str | None) -> tuple[str, str, list] | None:
    """(before, after, pieces) of a Write, Edit or MultiEdit of 'path': the file on disk, the file with the edit
    applied, and each (old, new) piece of the edit. None when the file exists but cannot be read."""
    before = _switch_file_text(path, root)
    if before is None:
        return None
    if tool_name == "Write":
        return before, str(tool_input.get("content") or ""), []
    edits = tool_input.get("edits") if tool_name == "MultiEdit" else [tool_input]
    after, pieces = before, []
    for edit in edits if isinstance(edits, list) else []:
        if not isinstance(edit, dict):
            continue
        old, new = str(edit.get("old_string") or ""), str(edit.get("new_string") or "")
        pieces.append((old, new))
        if old and old in after:
            after = after.replace(old, new) if edit.get("replace_all") else after.replace(old, new, 1)
    return before, after, pieces


def _patch_switch_reason(patch: str, root: str | None = None) -> str:
    """The deny reason when an apply_patch body changes a guard switch in a switch file, else ''. Its `-` and `+`
    lines are compared; a delete or a move of a switch file that holds a switch denies."""
    for head, path, move, plus, minus in _patch_sections(patch):
        if not (is_switch_file(path, root=root) or is_switch_file(move, root=root)):
            continue
        if head == "Delete" or move:
            texts = [_switch_file_text(p, root) for p in (path, move) if p]
            if any(t is None or _switch_found(t) for t in texts):
                base = path.replace("\\", "/").rstrip("/").split("/")[-1]
                return f"deletes or moves {base}, which holds a guard switch; {_WHY_SWITCH}"
        why = switch_change_reason(move or path, "\n".join(minus), "\n".join(plus))
        if why:
            return why
    return ""


def _patch_sections(patch: str) -> list:
    """The file sections of an apply_patch body: [[head, path, move_to, plus_lines, minus_lines], ...]."""
    sections, cur = [], None
    for line in patch.splitlines():
        head = next((k for k in ("Add", "Update", "Delete") if line.startswith(f"*** {k} File:")), "")
        if head:
            cur = [head, line[len(f"*** {head} File:"):].strip(), "", [], []]
            sections.append(cur)
        elif cur is None:
            continue
        elif line.startswith("*** Move to:"):
            cur[2] = line[len("*** Move to:"):].strip()
        elif line.startswith("+"):
            cur[3].append(line[1:])
        elif line.startswith("-"):
            cur[4].append(line[1:])
    return sections


def _changed_switches(before: str, after: str, pieces=(), profile: bool = False) -> set:
    """The switches (canonical names) whose values differ between 'before' and 'after', or in one (old, new) piece.
    'profile': a shell profile, judged by line (_profile_changes)."""
    if profile:
        return _profile_changes(before, after, pieces)

    def by_name(text) -> dict:
        out: dict = {}
        for name, value in _switch_pairs(text):
            out.setdefault(name, []).append(value)
        return out
    names: set = set()
    for old, new in ((before, after), *pieces):
        o, n = by_name(old), by_name(new)
        names |= {k for k in o.keys() | n.keys() if o.get(k) != n.get(k)}
    return {_SWITCH_CANON[k] for k in names}


def switch_change_names(tool_name: str, tool_input, root: str | None = None) -> set | None:
    """Every guard switch (canonical name) this call would add, change or remove, for owner_switch_approval; None
    when the set cannot be told or the call can never be approved. Write, Edit, MultiEdit and apply_patch are checked
    by value. A shell command is approved only when it is ONE literal setter of one switch (_APPROVABLE_SETTER:
    `setx <SWITCH> <value>` or `[Environment]::SetEnvironmentVariable('<SWITCH>', '<value>', 'User')`); any other
    shell command is None."""
    if not isinstance(tool_input, dict):
        return None
    names: set = set()
    if tool_name in ("Write", "Edit", "MultiEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "")
        texts = _switch_tool_texts(tool_name, path, tool_input, root) if path else ("", "", [])
        if texts is None:
            return None
        names = _changed_switches(*texts, profile=_switch_kind(path) == "profile")
    elif tool_name == "apply_patch":
        patch = tool_input.get("command")
        for head, path, move, plus, minus in _patch_sections(patch if isinstance(patch, str) else ""):
            if not (is_switch_file(path, root=root) or is_switch_file(move, root=root)):
                continue
            if head == "Delete" or move:
                for text in [_switch_file_text(p, root) for p in (path, move) if p]:
                    if text is None:
                        return None
                    names |= _switch_found(text)
            names |= _changed_switches("\n".join(minus), "\n".join(plus),
                                       profile=_switch_kind(move or path) == "profile")
    elif tool_name in ("Bash", "PowerShell"):
        match = _APPROVABLE_SETTER.fullmatch(str(tool_input.get("command", "")).strip())
        if not match:
            return None  # a shell write to a switch file, a wrapper or a second statement cannot be checked
        names = {_SWITCH_CANON[(match.group("setx") or match.group("dotnet")).upper()]}
    return names or None

# ── the hub folder (hub design 7a) ───────────────────────────────────────────
# `~/.caddis/hub/**` (and `$CADDIS_HOME/.caddis/hub/**` when CADDIS_HOME is set) holds the hub key, the repo registry,
# the owner requests and the audit log. An agent that writes there could forge an owner request, so a write by tool or
# through the shell (redirection, tee, cp/mv, Set-Content, Out-File, rm, Remove-Item, ...) denies. Reads stay free.
# A run of `python .../caddis_coordinate.py` stays free: the script writes, not a shell redirection. Known limits (it
# is not a boundary): an interpreter one-liner, a script that writes the file, a variable other than the home ones.
# guard_agy.py carries a copy; test_guard_agy.py checks it.
_WHY_HUB = "writes the caddis hub folder (~/.caddis/hub); only the hub and caddis_coordinate.py write there"
# CADDIS_HOME as a shell spells it. It becomes the marker below before the tokenizer splits the text on `$`.
_CADDIS_HOME_VAR = re.compile(r"\$\{?env:caddis_home\}?|\$\{caddis_home\}|\$caddis_home\b|%caddis_home%", re.I)
_CADDIS_HOME_MARK = "~caddis-home"
_HUB_DELETERS = frozenset({"rm", "del", "erase", "rmdir", "rd", "unlink", "shred", "truncate", "remove-item", "ri",
                           "clear-content", "clc"})


def _hub_dirs() -> list[str]:
    """The hub folders to protect: under the user home, and under CADDIS_HOME when it is set."""
    homes = [os.path.expanduser("~")]
    if os.environ.get("CADDIS_HOME"):
        homes.append(os.environ["CADDIS_HOME"])
    return [os.path.normcase(os.path.realpath(os.path.join(h, _ARTIFACT_DIR, "hub"))) for h in homes]


# A device prefix that Windows removes before it opens the path: `\\?\`, `\\.\`, `\\?\UNC\`, `\??\` (either slash).
_HUB_DEVICE_PREFIX = re.compile(r"^[\\/]{2}[?.][\\/](?:unc[\\/])?|^[\\/]\?\?[\\/]", re.I)
_HUB_GLOB = re.compile(r"[*?\[]")
# A `$` just before a separator is never a variable: an admin share (`\\localhost\c$\...`). The tokenizer
# splits on `$`, so the target finders drop it first.
_SHARE_DOLLAR = re.compile(r"\$(?=[\\/])")


def _hub_clean(raw: str) -> str:
    """``raw`` spelled the way Windows opens it, with `/` separators: no device prefix, each segment cut at its first
    `:` (an NTFS stream such as `::$DATA` or `::$INDEX_ALLOCATION`; a drive letter stays), and trailing dots and
    spaces removed from each segment (`hub.` and `hub ` open `hub`)."""
    raw = _HUB_DEVICE_PREFIX.sub("", raw)
    lead = re.match(r"[\\/]*", raw).group(0)
    segs = []
    for i, seg in enumerate(re.split(r"[\\/]+", raw[len(lead):])):
        drive = seg[:2] if i == 0 and not lead and re.match(r"[A-Za-z]:", seg) else ""
        seg = drive + seg[len(drive):].split(":", 1)[0]
        trimmed = seg.rstrip(" .")
        segs.append(trimmed if trimmed or seg.strip(" ") not in (".", "..") else seg.strip(" "))
    return lead.replace("\\", "/") + "/".join(segs)


def _hub_parts(clean: str) -> list[str]:
    """The lower-case segments of a _hub_clean path, with `.` and `..` applied the way Windows does (by text)."""
    out: list[str] = []
    for seg in clean.lower().split("/"):
        if seg == "..":
            out = out[:-1]
        elif seg and seg != ".":
            out.append(seg)
    return out


def _hub_seg_is(seg: str, name: str, shell: bool) -> bool:
    """``seg`` names ``name``. In a shell, a glob segment (`hu*`, `h?b`, `[h]ub`) names it when it matches; as in
    bash, only a glob that starts with `.` matches a dot name."""
    if seg == name:
        return True
    return (shell and bool(_HUB_GLOB.search(seg)) and (seg.startswith(".") or not name.startswith("."))
            and fnmatch.fnmatchcase(name, seg))


def _hub_spellings(raw: str, shell: bool) -> list[str]:
    """The paths a shell can open for ``raw``: quotes removed, then `\\` read as a separator (cmd, PowerShell) and
    `\\` or a backtick read as an escape (bash, PowerShell). A tool path is opened as it is."""
    if not shell:
        return [raw]
    unquoted = raw.replace('"', "").replace("'", "")
    return [unquoted, re.sub(r"[\\`](.)", r"\1", unquoted)]


def hub_dir_reason(path: str, shell: bool = False) -> str:
    """The deny reason when ``path`` is the hub folder or a file in it, else ''. ``shell`` is True for a path that a
    shell reads (quotes, escapes and globs apply). A path with a `.caddis` segment and then a `hub` segment denies
    whatever its root (a device prefix, an admin share such as `\\\\localhost\\c$`, another home): the backstop."""
    if not isinstance(path, str):
        return ""
    raw = _CADDIS_HOME_VAR.sub(_CADDIS_HOME_MARK, path.strip().strip("'\""))
    for spelling in _hub_spellings(raw, shell):
        clean = _hub_clean(_HOME_VAR.sub("~", spelling))
        parts = _hub_parts(clean)
        hubs = [i for i, seg in enumerate(parts) if _hub_seg_is(seg, "hub", shell)]
        if any(i and _hub_seg_is(parts[i - 1], _ARTIFACT_DIR, shell) for i in hubs):
            return _WHY_HUB
        if not hubs or clean.startswith("//"):  # cheap test first; never resolve a UNC path (a network call)
            continue
        if clean.lower().startswith(_CADDIS_HOME_MARK):
            clean = (os.environ.get("CADDIS_HOME") or "~") + clean[len(_CADDIS_HOME_MARK):]
        full = os.path.normcase(os.path.realpath(os.path.abspath(os.path.normpath(_home_path(clean)))))
        for hub in _hub_dirs():
            if full == hub or full.startswith(hub.rstrip(os.sep) + os.sep):
                return _WHY_HUB
    return ""


def _hub_delete_targets(command: str) -> list[str]:
    """The paths that rm / del / Remove-Item / Clear-Content name in ``command`` (their non-option words)."""
    command = _SHARE_DOLLAR.sub("", _CADDIS_HOME_VAR.sub(_CADDIS_HOME_MARK, _HOME_VAR.sub("~", command)))
    out: list[str] = []
    for _name, _cwd, _sub, args in _tool_calls(command, None, _HUB_DELETERS):
        out += [a for a in args if not a.startswith(("-", ">", "<"))]  # cmd flags (`/s`) never name the hub
    return out


# ── the session transcripts (owner chat approval evidence) ─────────────────
# owner_switch_approval reads the owner's answers from '<config>/projects/<slug>/<session_id>.jsonl' ('<config>' is
# CLAUDE_CONFIG_DIR or ~/.claude). An agent that wrote a transcript could forge a Yes, so an agent write there (by
# tool, or a shell redirection, tee, cp/mv, Set-Content, sed -i, rm, truncate, ...) denies; reads stay free. A path
# with a '.claude' segment and then a 'projects' segment denies whatever its root: the backstop. Known limits (it is
# not a boundary): an interpreter one-liner, a script that writes the file, a path built at run time. No caddis script
# writes these files; Claude Code writes them itself, not through a tool call.
_WHY_TRANSCRIPT = ("writes a Claude Code session transcript (<config>/projects/**/*.jsonl); "
                   "only Claude Code writes there")
_TRANSCRIPT_ODD = re.compile(r"[*?\[]|~\d")  # a glob, or an 8.3 short name (`0123AB~1.JSO`)
_CLAUDE_CONFIG_VAR = re.compile(r"\$\{?env:claude_config_dir\}?|\$\{claude_config_dir\}|\$claude_config_dir\b"
                                r"|%claude_config_dir%", re.I)


def _claude_config_dir() -> str:
    """Claude Code's config folder: CLAUDE_CONFIG_DIR, or ~/.claude."""
    raw = (os.environ.get("CLAUDE_CONFIG_DIR") or "").strip()
    return raw or os.path.join(os.path.expanduser("~"), ".claude")


def _transcript_flat(text: str, shell: bool) -> str:
    """'text' lower-cased, and for a shell with quotes and escapes removed: the text the cheap tests read."""
    low = text.lower()
    if not shell:
        return low
    low = low.replace('"', "").replace("'", "")
    return re.sub(r"[\\`](.)", r"\1", low) if "\\" in low or "`" in low else low


def _maybe_transcript(flat: str, shell: bool = False) -> bool:
    """The cheap test: 'flat' (_transcript_flat) names a .jsonl, or names `.claude`, `projects`, CLAUDE_CONFIG_DIR or
    an 8.3 short name (`PROJE~1`, `0123AB~1.JSO`), or in a shell holds a glob: a glob or a short name can open a
    transcript without the text `.jsonl` or `projects` (`~/*claude/project?/x/y.json?`), so the path test then runs."""
    return (".jsonl" in flat or ".claude" in flat or "projects" in flat or "claude_config_dir" in flat
            or bool(re.search(r"~\d", flat)) or (shell and bool(_HUB_GLOB.search(flat))))


def _transcript_name(seg: str, shell: bool) -> bool:
    """Segment 'seg' can open a .jsonl file: its name, an 8.3 short name, or (in a shell) a glob."""
    return seg.endswith(".jsonl") or bool(re.search(r"~\d", seg)) or (shell and bool(_HUB_GLOB.search(seg)))


def _transcript_seg(seg: str, name: str, shell: bool) -> bool:
    """Segment 'seg' can open folder 'name': its name, (in a shell) a glob that matches it (also `*claude` for
    `.claude`: PowerShell globs match a dot name), or any 8.3 short name."""
    return (_hub_seg_is(seg, name, shell) or bool(re.search(r"~\d", seg))
            or (shell and bool(_HUB_GLOB.search(seg)) and fnmatch.fnmatchcase(name, seg)))


def transcript_write_reason(path: str, shell: bool = False) -> str:
    """The deny reason when 'path' is a .jsonl file under the Claude Code projects folder, else ''. 'shell' is True
    for a path that a shell reads (quotes, escapes and globs apply)."""
    if not isinstance(path, str) or not _maybe_transcript(_transcript_flat(path, shell), shell):  # most writes stop here
        return ""
    config = _claude_config_dir().replace("\\", "/")
    raw = _CLAUDE_CONFIG_VAR.sub(lambda _m: config, path.strip().strip("'\""))
    projects = os.path.normcase(os.path.realpath(os.path.join(_claude_config_dir(), "projects")))
    for spelling in _hub_spellings(raw, shell):
        clean = _hub_clean(_HOME_VAR.sub("~", spelling))
        parts = _hub_parts(clean)
        if not parts or not _transcript_name(parts[-1], shell):
            continue
        if any(_transcript_seg(parts[i], ".claude", shell) and _transcript_seg(parts[i + 1], "projects", shell)
               for i in range(len(parts) - 2)):
            return _WHY_TRANSCRIPT
        if clean.startswith("//"):  # never resolve a UNC path (a network call)
            continue
        full = os.path.normcase(os.path.realpath(os.path.abspath(os.path.normpath(_home_path(clean)))))
        if full.startswith(projects.rstrip(os.sep) + os.sep):
            return _WHY_TRANSCRIPT
    return ""


def _transcript_shell_safe(text: str, targets: list) -> str:
    """The deny reason when a shell command writes or deletes a session transcript, else ''. 'targets' are the
    command's write targets; delete targets come from the hub rule's tokenizer. An error is "no match"."""
    try:
        low = text.lower()
        if not _maybe_transcript(_transcript_flat(text, True), True):  # cheap test first: the tokenizer runs only then
            return ""
        if "claude_config_dir" in low:  # the tokenizer splits on '$', so spell the folder out first
            config = _claude_config_dir().replace("\\", "/")
            text = _CLAUDE_CONFIG_VAR.sub(lambda _m: config, text)
            targets = list(targets) + _shell_write_targets(text)
        for target in list(targets) + _hub_delete_targets(text):
            if transcript_write_reason(target, shell=True):
                return f"shell command {_WHY_TRANSCRIPT}"
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""
    return ""


def classify_read(file_path: str) -> tuple[str, str]:
    """Risk tier (deny|allow) + reason for reading ``file_path`` via the Read tool.

    Mirrors classify_write's env, credential, and secrets-directory rules, minus .git internals
    and the lockfile/CI `ask` tier. Reading .git internals is normal. Never
    returns "ask": Read is either fine or a secret disclosure, there's no confirm-and-proceed tier
    for a read that already happened by the time the user could answer.

    ``.envrc`` (direnv) is NOT ``.env``: _ENV_RE requires the char right after ".env" to be "." or
    end-of-segment, and "rc" is neither, so `.envrc` falls through to allow — intentional, direnv
    files are config, not the secret-bearing `.env`/`.env.*` family."""
    p = file_path.replace("\\", "/").rstrip(". ")
    parts = [seg.lower() for seg in p.split("/") if seg]
    base = parts[-1] if parts else ""

    if any(seg in ("secrets", ".secrets") for seg in parts[:-1]):
        return "deny", f"reads from a secrets directory ({base})"
    if _secret_env_path(p):
        return "deny", "reads a secret env file"
    if base in _SECRET_BASENAMES or any(base.endswith(s) for s in _SECRET_SUFFIXES):
        return "deny", f"reads a credential/key file ({base})"
    if base == "keys.env" and not env_files_allowed():  # ~/.caddis/keys.env holds provider API keys; the switch lifts it
        return "deny", "reads the caddis provider keys file (keys.env)"
    return "allow", ""


# ── bash rules ───────────────────────────────────────────────────────────────
# Catastrophic delete targets: a filesystem/home root or a *bare* drive root (C:\ ), NOT a drive
# subpath (E:\proj\dist falls through to ask).
_CATASTROPHIC_TARGET = re.compile(
    r"--no-preserve-root"
    # A closing bracket also ends the target: `echo $(rm -rf ~)` was ask, not deny (review catch).
    r"|(?:^|\s)(?:/|/\*|~/|~|\$\{?HOME\}?)(?:\s|$|;|&|\||[)}])"
    r"|(?:^|\s)[A-Za-z]:[\\/]?(?:\s|$|;|&|\||[)}])",
    re.I,
)
_FORK_BOMB = re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")
# `git add` of everything. A tokenizer, not a regex: three regex rounds each opened a new gap, and one backtracked
# exponentially. Linear in the command length. guard_agy.py carries a copy; test_guard_agy.py checks they agree.
_GA_SEPARATORS = {";", "&", "&&", "|", "||", "(", ")", "{", "}", "$", "!", "\n"}
_GA_PUNCT = set(";&|(){}$!\n")  # a token made only of these is a separator (`$(`, `&&`, `);`, `|!`)
_GA_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until"}  # the next word starts a command
_GA_WRAPPERS = {"sudo", "command", "env", "exec", "nohup", "time", "timeout", "nice", "xargs", "call", "wsl",
                "busybox"}
_GA_SHELLS = {"bash", "sh", "zsh", "dash", "pwsh", "powershell", "cmd"}
_GA_JOINING_SHELLS = {"cmd", "pwsh", "powershell"}  # they run ALL the words after the flag; bash -c runs one
_GA_SHELL_RUN_FLAGS = {"-c", "/c", "/k", "-command", "-commandwithargs"}
_GA_GIT_VALUE_OPTS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
_GA_EVERYTHING = {"-A", "--all", ".", "./", ".\\", ":/", "*"}
_GA_CD = {"cd", "chdir", "pushd", "set-location", "sl"}  # change the cwd the next `git add <path>` resolves against
# `git commit` short options that take the REST of their bundle as a value (`-ma` is the message "a"). The
# first five also take the next word when they end the bundle (`-m msg`); -S and -u take an attached value only.
_GC_VALUE_SHORT = set("mFCct")
_GC_ATTACHED_SHORT = _GC_VALUE_SHORT | set("Su")
_GC_VALUE_LONG = {"--message", "--file", "--reuse-message", "--reedit-message", "--fixup", "--squash", "--author",
                  "--date", "--template", "--cleanup", "--trailer", "--pathspec-from-file"}
_SAFE_COMMIT = 'stage named files only: `git add <file> ...`, then `git commit -m "..." -- <files>`'
_WHY_EVERYTHING = f"git add of everything (-A, --all, . or :/): {_SAFE_COMMIT}"
_WHY_UPDATE = f"git add -u stages every tracked change, a peer's too: {_SAFE_COMMIT}"
_WHY_COMMIT_ALL = f"git commit -a commits every tracked change, a peer's too: {_SAFE_COMMIT}"
_GA_QUOTE_CHARS = set(" \t\"';&|(){}$!\n")  # a token holding one of these is quoted again for an inner pass


def _ga_sep(token: str) -> bool:
    """A command separator: one of _GA_SEPARATORS, or a token made only of their characters (`$(`, `|!`)."""
    return token in _GA_SEPARATORS or (bool(token) and set(token) <= _GA_PUNCT)


def _ga_name(token: str) -> str:
    """`/usr/bin/git`, `"C:\\Program Files\\Git\\cmd\\git.exe"`, `GIT` -> `git`."""
    base = re.split(r"[\\/]", token)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


def _ga_tokens(text: str) -> list[str]:
    """Shell tokens, quotes removed (also mid-token: --work-tree="my dir"), backslashes kept (Windows paths).
    ; & | ( ) { } $ ! and newlines become separator tokens.

    Known limits (the guard catches accidents; it is not a security boundary, see test_known_limits_not_caught):
    an escaped quote inside `bash -c "..."` (`\\"`), a PowerShell backtick escape (`` `-A ``, read as a line
    break), and a git alias (`git -c alias.x=add x -A`) are not read as `git add`."""
    def lex(quotes: str) -> list[str]:
        lexer = shlex.shlex(text.replace("`", "\n"), posix=True, punctuation_chars=";&|(){}$!\n")
        lexer.whitespace, lexer.whitespace_split, lexer.escape, lexer.quotes = " \t\r", True, "", quotes
        return list(lexer)
    try:
        return lex("'\"")
    except ValueError:  # unbalanced quotes: read it again without quote handling
        return lex("")


def _ga_quote(token: str) -> str:
    """`token` quoted so _ga_tokens reads it back as the same one token (a cmd/pwsh re-join keeps `"my dir"`)."""
    if token and not set(token) & _GA_QUOTE_CHARS:
        return token
    return f"'{token}'" if '"' in token else f'"{token}"'


def _ga_inside(path: str, folder: str) -> bool:
    """`path` is `folder` or below it (real paths, case-folded on Windows)."""
    inner, outer = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return inner == outer or inner.startswith(outer.rstrip("\\/") + os.sep)


def _ga_cd(cwd: str | None, path: str) -> str | None:
    """The cwd after `cd path` or `git -C path`; None (unknown) when either is unknown (a _VAR_MARK path too)."""
    if cwd is None or not path or _ga_sep(path) or _VAR_MARK in path or _CMD_VAR.search(path):
        return None
    return os.path.join(cwd, os.path.expanduser(path))


def _git_calls(command: str, cwd: str | None, depth: int = 0, *, git_opts: bool = False):
    """Yield `(cwd, subcommand, args)` (or `(cwd, global_opts, subcommand, args)` with `git_opts=True`) for every git
    run in `command`.
    `git` must start a command (after a separator, a shell keyword such as `do`, VAR=value, or a wrapper such as
    sudo, env, xargs, nice -n 10), with any path, case or .exe. `bash -c "..."`, `pwsh -Command ...` and
    `cmd /c ...` are read inside. Only git's global options may stand between `git` and its subcommand, so
    `git commit -m "add ."` and `printf "git add ."` hold no `add`. `cwd` follows `cd`/`Set-Location` and
    `git -C`; None means unknown (no directory checks). Linear in the command length.
    """
    for item in _tool_calls(command, cwd, frozenset({"git"}), depth, git_opts=git_opts):
        yield item[1:]


def _tool_calls(command: str, cwd: str | None, programs: frozenset, depth: int = 0, *, git_opts: bool = False):
    """Yield (program, cwd, subcommand, args) for every run of a program in `programs`, found as _git_calls finds
    git (separators, keywords, wrappers, wrapped shells, `cd`). For git, `subcommand` is the word after git's global
    options (or None when none follows); `git_opts=True` inserts `global_opts` before `subcommand`. For another program
    `subcommand` is None, and `args` holds every word up to the next separator."""
    if depth > 3:
        return
    text = re.sub(r"\\\r?\n|`\r?\n", " ", command)  # line continuations (bash \, PowerShell `)
    tokens = _ga_tokens(text)
    i, start = 0, True
    while i < len(tokens):
        tok = tokens[i]
        if _ga_sep(tok):
            i, start = i + 1, True
            continue
        if not start:
            i += 1
            continue
        if tok in _GA_KEYWORDS or re.match(r"^\w+=", tok):  # `do git ...`, VAR=value before the command
            i += 1
            continue
        name = _ga_name(tok)
        if name in _GA_WRAPPERS:  # skip the wrapper's own flags and values up to the real command
            i += 1
            while i < len(tokens) and not _ga_sep(tokens[i]) and _ga_name(tokens[i]) not in (programs | _GA_SHELLS):
                i += 1
            continue
        start = False
        if name in _GA_SHELLS:
            j = i + 1
            while j < len(tokens) and not _ga_sep(tokens[j]):
                if tokens[j].lower() in _GA_SHELL_RUN_FLAGS:
                    rest = tokens[j + 1:]
                    end = next((k for k, t in enumerate(rest) if _ga_sep(t)), len(rest))
                    if end == 0:  # `bash -c` with nothing after it
                        break
                    # cmd and pwsh run every word after the flag; quote each again so `"my dir"` stays one word.
                    joined = name in _GA_JOINING_SHELLS and end > 1
                    inner = " ".join(_ga_quote(t) for t in rest[:end]) if joined else rest[0]
                    yield from _tool_calls(inner, cwd, programs, depth + 1, git_opts=git_opts)
                    break
                j += 1
            i = j
            continue
        if name in _GA_CD:  # `cd dir`, `Set-Location -Path dir`, `cd /d dir` (cmd)
            k = i + 1
            while k < len(tokens) and (tokens[k].startswith("-") or tokens[k].lower() == "/d") and not _ga_sep(tokens[k]):
                k += 1
            cwd = _ga_cd(cwd, tokens[k] if k < len(tokens) else "")
            i = k
            continue
        if name not in programs:
            i += 1
            continue
        if name != "git":
            end = next((k for k in range(i + 1, len(tokens)) if _ga_sep(tokens[k])), len(tokens))
            yield (name, cwd, [], None, tokens[i + 1:end]) if git_opts else (name, cwd, None, tokens[i + 1:end])
            i += 1
            continue
        here, work_tree, j = cwd, "", i + 1
        while j < len(tokens) and tokens[j].startswith("-") and not _ga_sep(tokens[j]):
            opt, value = tokens[j], tokens[j + 1] if j + 1 < len(tokens) else ""
            if opt == "-C":
                here = _ga_cd(here, value)
            elif opt.startswith("-C"):  # `-Cdir`, `-C"my dir"`
                here = _ga_cd(here, opt[2:])
            elif opt == "--work-tree":
                work_tree = value
            elif opt.startswith("--work-tree="):
                work_tree = opt.split("=", 1)[1]
            j += 2 if opt in _GA_GIT_VALUE_OPTS else 1
        gopts = tokens[i + 1:j]
        if work_tree:  # outside the work tree, git reads paths from its top (--git-dir alone keeps the cwd)
            top = _ga_cd(here, work_tree)
            if top is None or here is None or not _ga_inside(here, top):
                here = top
        if j >= len(tokens) or _ga_sep(tokens[j]):
            i = j
            continue
        end = next((k for k in range(j + 1, len(tokens)) if _ga_sep(tokens[k])), len(tokens))
        if git_opts:
            yield "git", here, gopts, tokens[j], tokens[j + 1:end]
        else:
            yield "git", here, tokens[j], tokens[j + 1:end]
        i = j + 1


def _plain_directory(cwd: str | None, path: str) -> bool:
    """`path` names an existing directory that is not a nested repository (a submodule pointer is one path).
    The repository that holds `cwd` is never exempt: `git add ..` from a subfolder stages everything."""
    if cwd is None or not path or any(ch in path for ch in "*?[") or path.startswith(":"):
        return False
    full = os.path.join(cwd, os.path.expanduser(path))
    if not os.path.isdir(full):
        return False
    return not os.path.exists(os.path.join(full, ".git")) or _ga_inside(cwd, full)


def _ga_file(cwd: str | None, path: str) -> bool:
    """`path` is an existing file under `cwd` (an unknown cwd is never a file)."""
    return bool(cwd and path) and os.path.isfile(os.path.join(cwd, os.path.expanduser(path)))


def _magic_split(path: str) -> tuple[set[str], str]:
    """`:(top,glob)src` -> ({"top", "glob"}, "src"); `:/!src` -> ({"/", "!"}, "src"). Unclosed `:(` -> rest ''."""
    if path.startswith(":("):
        close = path.find(")")
        if close < 0:
            return {"unclosed"}, ""
        return {w.strip().lower().split(":")[0] for w in path[2:close].split(",")}, path[close + 1:]
    k = 1
    while k < len(path) and path[k] in "/!^":
        k += 1
    rest = path[k + 1:] if path[k:k + 1] == ":" else path[k:]
    return set(path[1:k]), rest


def _pathspec_reason(path: str, cwd: str | None, after_dashdash: bool) -> str:
    """Why one `git add` pathspec can stage more than one named file, or ''."""
    if path.startswith(":"):  # pathspec magic: everything, a folder or a pattern unless it is plainly one file
        magic, rest = _magic_split(path)
        if rest in ("", ".", "./", ".\\", "*") or magic & {"!", "^", "exclude", "unclosed"}:
            return _WHY_EVERYTHING
        if "glob" in magic or set(rest) & set("*?["):
            return _why_glob(path)
        if _ga_file(cwd, rest):
            return ""
        return f"git add of a pathspec ({path}) that is not one existing file: {_SAFE_COMMIT}"
    if set(path) & set("*?["):  # a glob stages files you did not name; `-- <file>` may name a real file like a[1].py
        return "" if after_dashdash and _ga_file(cwd, path) else _why_glob(path)
    if _plain_directory(cwd, path):
        return f"git add of a directory ({path}) stages every file under it: {_SAFE_COMMIT}"
    return ""


def _why_glob(path: str) -> str:
    return f"git add of a pattern ({path}) can stage files you did not change: name files, {_SAFE_COMMIT}"


def _add_reason(args: list[str], cwd: str | None) -> str:
    """Why this `git add <args>` stages more than named files, or ''."""
    after_dashdash, update, paths = False, False, []
    for arg in args:
        if arg == "--" and not after_dashdash:
            after_dashdash = True
            continue
        if arg.startswith("-") and not after_dashdash:
            long_name = arg[2:].split("=", 1)[0] if arg.startswith("--") else ""
            if (arg in _GA_EVERYTHING or re.fullmatch(r"-[a-zA-Z]*A[a-zA-Z]*", arg)
                    or (long_name and "all".startswith(long_name))
                    or (len(long_name) >= 4 and "no-ignore-removal".startswith(long_name))):
                return _WHY_EVERYTHING  # git takes any unique prefix of a long option: --al, --no-ignore-rem
            if re.fullmatch(r"-[a-zA-Z]*u[a-zA-Z]*", arg) or (long_name and "update".startswith(long_name)):
                update = True
            continue
        if arg in _GA_EVERYTHING and not arg.startswith("-"):  # `git add -- -A` names a file called -A
            return _WHY_EVERYTHING
        paths.append((arg, after_dashdash))
    if update and not paths:
        return _WHY_UPDATE
    for path, named in paths:
        why = _pathspec_reason(path, cwd, named)
        if why:
            return why
    return ""


def _commit_all(args: list[str]) -> bool:
    """True when `git commit <args>` carries -a / --all, also bundled (`-am`, `-qam`), not inside a value."""
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == "--":
            return False
        if arg == "--all":
            return True
        if arg.startswith("--"):
            skip = arg in _GC_VALUE_LONG
            continue
        if arg.startswith("-") and len(arg) > 1:
            for pos, ch in enumerate(arg[1:]):
                if ch == "a":
                    return True
                if ch in _GC_ATTACHED_SHORT:
                    skip = ch in _GC_VALUE_SHORT and pos == len(arg) - 2
                    break
    return False


def git_staging_reason(command: str, root: str | None = None) -> str:
    """The deny reason when `command` stages or commits more than named files, else ''.

    Denied: `git add` of everything (-A, --all and its prefixes, --no-ignore-removal, ., :/, *),
    `git add -u`/`--update` with no pathspec, `git commit -a`/`--all` (bundled too), a glob or a magic
    pathspec that is not plainly one existing file, and `git add <dir>` for an existing directory under `root`
    (the command's cwd; `cd`, `cd /d`, `git -C`, `-C<dir>` and `--work-tree` in the command are followed). In a shared checkout each of these
    sweeps in files a peer staged or changed (audit #3). Callers pass heredoc-free text and must treat an
    exception as "no match": this check must never stop the guard's other rules.
    """
    for cwd, sub, args in _git_calls(command, root):
        if sub == "add":
            why = _add_reason(args, cwd)
            if why:
                return why
        elif sub == "commit" and _commit_all(args):
            return _WHY_COMMIT_ALL
    return ""


def git_add_everything(command: str, depth: int = 0) -> bool:
    """True when `command` runs `git add` with -A/--all (also bundled, e.g. -Av), `.`, `./`, `:/` or `*`."""
    return any(sub == "add" and _add_reason(args, None) == _WHY_EVERYTHING
               for _cwd, sub, args in _git_calls(command, None, depth))


def _git_staging_safe(text: str, root: str | None) -> str:
    """git_staging_reason, but an error is "no match": one rule must never switch off the rest of the guard."""
    try:
        return git_staging_reason(text, root)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


# ── never stage or commit an env file, and never skip the push check (owner rule, 9 Dec 2026: on with the switch on or off) ──
# Env files here: .env, .env.<x>, <name>.env and keys.env; templates (.env.example, .env.sample, .env.template, .env.dist,
# multi-part such as .env.chat.example) stay allowed. Reads, writes and shell use are free with CADDIS_GUARD_ALLOW_ENV=1;
# only git is blocked, and the pre-push gate checks the pushed commits too (`git push --no-verify`,
# `git -c core.hooksPath=<x> push` and `git config` writes to `core.hooksPath` are denied so that check runs).
# Known limits (not a boundary): a glob or a directory that holds a .env, --pathspec-from-file, a git alias and a
# script that runs git.
_WHY_ENV_GIT = "env files never go into git; keep the file local (it is in .gitignore)"
_WHY_PUSH_NO_VERIFY = "git push --no-verify skips the env-file push check; push without it"
_WHY_HOOKS_PATH = "changing core.hooksPath skips the env-file push check; keep the default hooks path"
_GCFG_VALUE_OPTS = {"-f", "--file", "--blob", "-t", "--type", "--default", "--comment", "--value"}
_GCFG_READ_OPTS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool",
                   "-l", "--list"}
_GCFG_WRITE_KEY_ONLY = {"--unset", "--unset-all"}
_GCFG_EDIT_OPTS = {"-e", "--edit"}  # opens the config file in an editor: a write


def _gcfg_long_prefix(low: str, full: str, min_len: int) -> bool:
    """git accepts any unique prefix of a long option: `--edi` is `--edit`, `--unset-a` is `--unset-all`, `--fil` is
    `--file`. An ambiguous prefix (`--uns`) is matched too: git refuses it, so treating it as the option is safe."""
    return low.startswith("--") and "=" not in low and len(low) >= min_len and full.startswith(low)


def _is_env_file_name(path: str) -> bool:
    """`path` names an env file (not a template): .env, .env.<x>, <name>.env. Exclude pathspecs (`:(exclude)`, `:!`,
    `:^`) return False. Ignores CADDIS_GUARD_ALLOW_ENV."""
    if path.startswith(":"):  # pathspec magic: `:(top).env`, `:/.env`; exclude magic is NOT an add
        magic, path = _magic_split(path)
        if magic & {"!", "^", "exclude"}:
            return False
    p = path.replace("\\", "/").rstrip(". ")
    base = p.split("/")[-1].lower() if p else ""
    is_env = base.startswith(".env.") or base.endswith(".env")  # `.env` ends with .env; keys.env too
    return is_env and not _ENV_EXAMPLE_RE.search(base)


def _commit_pathspecs(args: list[str]) -> list[str]:
    """The pathspecs of `git commit <args>`: every word after `--`, and bare words that are not an option's value
    (`-m msg`, `--author x`, `-F file`; `-ma` and `--message=x` carry their value)."""
    out: list[str] = []
    skip, after_dashdash = False, False
    for arg in args:
        if after_dashdash:
            out.append(arg)
        elif skip:
            skip = False
        elif arg == "--":
            after_dashdash = True
        elif arg.startswith("--"):
            skip = arg in _GC_VALUE_LONG
        elif arg.startswith("-") and len(arg) > 1:
            for pos, ch in enumerate(arg[1:]):
                if ch in _GC_ATTACHED_SHORT:
                    skip = ch in _GC_VALUE_SHORT and pos == len(arg) - 2
                    break
        else:
            out.append(arg)
    return out


def _add_pathspecs(args: list[str]) -> list[str]:
    """The pathspecs of `git add <args>`: every word after `--`, and words that are not options before it."""
    if "--" in args:
        cut = args.index("--")
        return [a for a in args[:cut] if not a.startswith("-")] + args[cut + 1:]
    return [a for a in args if not a.startswith("-")]


def _update_index_paths(args: list[str]) -> list[str]:
    """Paths staged by `git update-index`: `--add` file operands and `--cacheinfo` (`<mode>,<sha>,<path>` or 3 words)."""
    opts = args[:args.index("--")] if "--" in args else args
    after = args[len(opts) + 1:]
    has_add = "--add" in opts
    out: list[str] = []
    i = 0
    while i < len(opts):
        arg = opts[i]
        if arg == "--cacheinfo" and i + 1 < len(opts):
            nxt = opts[i + 1]
            if "," in nxt:
                parts = nxt.split(",", 2)
                if len(parts) == 3:
                    out.append(parts[2])
                i += 2
            elif i + 3 < len(opts):
                out.append(opts[i + 3])
                i += 4
            else:
                i += 2
            continue
        if arg.startswith("--cacheinfo="):
            parts = arg.split("=", 1)[1].split(",", 2)
            if len(parts) == 3:
                out.append(parts[2])
            i += 1
            continue
        if arg == "--chmod" and i + 1 < len(opts):
            i += 2
            continue
        if has_add and not arg.startswith("-"):
            out.append(arg)
        i += 1
    if has_add:
        out.extend(after)
    return out


def _mv_dest_paths(args: list[str], cwd: str | None) -> list[str]:
    """Destination path(s) of `git mv [<opts>] <src>... <dest>`."""
    operands = _add_pathspecs(args)
    if len(operands) < 2:
        return []
    sources, dest = operands[:-1], operands[-1]
    if dest.endswith(("/", "\\")) or _plain_directory(cwd, dest):
        prefix = dest.rstrip("/\\")
        return [prefix + "/" + s.replace("\\", "/").rsplit("/", 1)[-1] for s in sources]
    return [dest]


def _push_no_verify(args: list[str]) -> bool:
    """True when `git push <args>` carries `--no-verify` (or an unambiguous `--no-veri*` prefix) in any position."""
    opts = args[:args.index("--")] if "--" in args else args
    return any(a == "--no-verify" or (a.startswith("--no-veri") and "--no-verify".startswith(a)) for a in opts)


def _is_hooks_path_key(spec: str) -> bool:
    """True when a `<name>[=<value>]` config entry names `core.hooksPath` (case-insensitive in git)."""
    return spec.split("=", 1)[0].strip().lower() == "core.hookspath"


def _git_opt_sets_hooks_path(gopts: list[str]) -> bool:
    """True when git global options carry `-c core.hooksPath=...` (also attached `-c...` or `--config-env`)."""
    i = 0
    while i < len(gopts):
        opt = gopts[i]
        if opt in ("-c", "--config-env"):
            if i + 1 < len(gopts) and _is_hooks_path_key(gopts[i + 1]):
                return True
            i += 2
            continue
        if opt.startswith("-c") and len(opt) > 2:
            if _is_hooks_path_key(opt[2:]):
                return True
        elif opt.lower().startswith("--config-env="):
            if _is_hooks_path_key(opt.split("=", 1)[1]):
                return True
        elif opt in _GA_GIT_VALUE_OPTS:
            i += 2
            continue
        i += 1
    return False


def _config_writes_hooks_path(args: list[str]) -> bool:
    """True when `git config <args>` sets or unsets `core.hooksPath` (reads stay False)."""
    positional: list[str] = []
    read_flag = False
    write_key_only = False
    edit_flag = False
    after_dashdash = False
    i = 0
    while i < len(args):
        arg = args[i]
        if after_dashdash:
            positional.append(arg)
            i += 1
            continue
        if arg == "--":
            after_dashdash = True
            i += 1
            continue
        low = arg.lower()
        if low in _GCFG_READ_OPTS:
            read_flag = True
        elif low in _GCFG_EDIT_OPTS or _gcfg_long_prefix(low, "--edit", 3):
            edit_flag = True
        elif low in _GCFG_WRITE_KEY_ONLY or _gcfg_long_prefix(low, "--unset-all", 4):
            write_key_only = True
        elif low in _GCFG_VALUE_OPTS or any(_gcfg_long_prefix(low, opt, 3) for opt in _GCFG_VALUE_OPTS if opt[1] == "-"):
            i += 2
            continue
        elif arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            # Bundled short flags (`-ze`). `-f` and `-t` take the rest of the token as their value, or the next token
            # when they end the bundle (`-zf <file>`).
            value_next = False
            for j, ch in enumerate(arg[1:], 1):
                if ch in "ft":
                    value_next = j == len(arg) - 1
                    break
                if ch == "e":
                    edit_flag = True
                    break
            if value_next:
                i += 2
                continue
        elif not arg.startswith("-"):
            positional.append(arg)
        i += 1
    if edit_flag:
        return True
    if read_flag or not positional:
        return False
    first = positional[0].strip().lower()
    if first == "edit":
        return True
    if first in ("get", "list"):
        return False
    if first == "set":
        return len(positional) >= 3 and _is_hooks_path_key(positional[1])
    if first == "unset":
        return len(positional) >= 2 and _is_hooks_path_key(positional[1])
    if first == "core.hookspath":
        return len(positional) >= 2 or write_key_only
    return False


def git_env_stage_reason(command: str, root: str | None = None) -> str:
    """The deny reason when `command` stages/commits/moves an env file into git or skips the push check
    (`git push --no-verify`, `git -c core.hooksPath=<x> push`, `git config ... core.hooksPath <x>`), else ''.
    On with or without CADDIS_GUARD_ALLOW_ENV. Callers pass heredoc-free text and must treat an exception as "no match"."""
    for cwd, gopts, sub, args in _git_calls(command, root, git_opts=True):
        verb = (sub or "").lower()
        if not verb:
            continue
        if verb == "push" and _push_no_verify(args):
            return _WHY_PUSH_NO_VERIFY
        if (verb in ("push", "send-pack", "http-push")
                or (verb == "subtree" and "push" in (a.lower() for a in args))) and _git_opt_sets_hooks_path(gopts):
            return _WHY_HOOKS_PATH
        if verb == "config" and _config_writes_hooks_path(args):
            return _WHY_HOOKS_PATH
        if verb in ("add", "stage"):
            paths = _add_pathspecs(args)
        elif verb == "commit":
            paths = _commit_pathspecs(args)
        elif verb == "update-index":
            paths = _update_index_paths(args)
        elif verb == "mv":
            paths = _mv_dest_paths(args, cwd)
        else:
            continue
        if any(_is_env_file_name(path) for path in paths):
            return _WHY_ENV_GIT
    return ""


def _git_env_stage_safe(text: str, root: str | None) -> str:
    """git_env_stage_reason, but an error is "no match": one rule must never switch off the rest of the guard."""
    try:
        return git_env_stage_reason(text, root)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


# ── headless sessions cannot publish (robustness #4) ──
# A runner session (CADDIS_HEADLESS=1) can be prompt-injected through a plan or a diff. The runner pushes, opens the
# PR and merges by itself; a session never needs to. The real boundary is the credential: the runner gives its
# sessions no GH_TOKEN or NPM_TOKEN. This rule covers the machine's own gh keyring and git credential logins, which
# a session can still reach. Like the staging rule it uses the tokenizer, so wrapped shells, `cd` and `git -C`
# count. Known limits (it is not a boundary): a git or gh alias, a script file that pushes, a program it does not name.
_WHY_HEADLESS = "headless sessions cannot publish; the runner does that"
_PUBLISH_TOOLS = frozenset({"git", "gh", "npm", "pnpm", "yarn", "npx", "twine", "cargo", "python", "python3",
                            "py"})
_GH_VALUE_FLAGS = {"-R", "--repo", "-H", "--header", "-q", "--jq", "-t", "--template", "-p", "--preview",
                   "--hostname", "--cache"}
_GH_FIELD_FLAGS = {"-f", "-F", "--field", "--raw-field", "--input"}
_GH_BOOL_SHORT = "i"  # gh api's one boolean short flag (--include); pflag lets it lead a bundle: `-iX PUT`, `-iF k=v`
_GIT_PUSHES = {"push", "send-pack", "http-push"}  # `git subtree push` is checked on its own
_GH_WRITES = [["pr", "merge"], ["pr", "create"], ["pr", "comment"], ["issue", "create"], ["issue", "comment"],
              ["repo", "create"], ["repo", "delete"], ["repo", "edit"], ["repo", "rename"], ["repo", "archive"],
              ["secret", "set"], ["secret", "delete"], ["variable", "set"], ["variable", "delete"]]
_NPM_WRITES = {"publish", "unpublish", "deprecate", "dist-tag", "dist-tags", "owner", "access"}
_NPM_VALUE_FLAGS = {"--registry", "--userconfig", "--prefix", "-w", "--workspace", "--otp", "--tag", "--access",
                    "--cache", "-C", "--cwd", "--dir"}


def _headless() -> bool:
    """A headless session: CADDIS_HEADLESS set, not empty, not 0. The hook reads the marker from its own
    environment: Claude Code and agy start hooks with the session's env, which the model's shell cannot change."""
    return str(os.environ.get(f"{_ENV_PREFIX}_HEADLESS", "")).strip() not in ("", "0")


def _publish_allowed_headless() -> bool:
    """False only in a headless session without CADDIS_ALLOW_PUBLISH=1."""
    if not _headless():
        return True
    return str(os.environ.get(f"{_ENV_PREFIX}_ALLOW_PUBLISH", "")).strip() == "1"


def _gh_args(args: list[str]) -> tuple[list[str], str, list[tuple[str, str]]]:
    """A gh call's arguments read once: (words, method, fields). `words` are the arguments that are neither a flag
    nor a flag value, in lower case (`api`, the endpoint); `method` is the -X/--method value ('' when none, '?' when
    the flag has no value); `fields` holds each -f/-F/--field/--raw-field/--input as (flag, value)."""
    words, method, fields, i = [], "", [], 0
    while i < len(args):
        arg = args[i]
        if len(arg) > 2 and arg[0] == "-" and arg[1] in _GH_BOOL_SHORT:  # a short-flag bundle: read what follows -i
            arg = "-" + arg[1:].lstrip(_GH_BOOL_SHORT)
            if arg == "-":
                i += 1
                continue
        if arg in ("-X", "--method"):
            method, i = (args[i + 1] if i + 1 < len(args) else "?"), i + 2
            continue
        if arg in _GH_FIELD_FLAGS:
            fields.append((arg, args[i + 1] if i + 1 < len(args) else ""))
            i += 2
            continue
        if arg in _GH_VALUE_FLAGS:
            i += 2
            continue
        if arg.startswith("--method="):
            method = arg.split("=", 1)[1]
        elif arg.startswith("-X"):
            method = arg[2:]
        elif arg.startswith(("--field=", "--raw-field=", "--input=")):
            fields.append(tuple(arg.split("=", 1)))
        elif arg[:2] in ("-f", "-F"):
            fields.append((arg[:2], arg[2:]))
        elif not arg.startswith("-"):
            words.append(arg.lower())
        i += 1
    return words, method, fields


def _gh_publish(args: list[str]) -> str:
    """The gh call that publishes, or '': pr merge/create, release, workflow run, and a write through gh api."""
    words, method, fields = _gh_args(args)
    if words[:2] in _GH_WRITES:
        return f"gh {words[0]} {words[1]}"
    if words[:1] == ["release"]:
        return "gh release"
    if words[:2] == ["workflow", "run"]:
        return "gh workflow run"
    if words[:1] == ["api"]:
        verb = method.strip().upper()
        if verb and verb != "GET":
            return f"gh api -X {verb}"
        if fields and verb != "GET":
            return "gh api with fields (a POST)"
        if words[1:2] == ["graphql"]:
            return "gh api graphql"
    return ""


def _package_publish(name: str, args: list[str]) -> str:
    """The package-registry call that publishes, or ''. `npx npm publish` and `python -m twine upload` count."""
    if name in ("python", "python3", "py"):
        at = args.index("-m") if "-m" in args[:-1] else -1
        return _package_publish("twine", args[at + 2:]) if at >= 0 and args[at + 1].lower() == "twine" else ""
    words, i = [], 0
    while i < len(args):
        if args[i] in _NPM_VALUE_FLAGS:
            i += 2
            continue
        if not args[i].startswith("-"):
            words.append(args[i].lower())
        i += 1
    if name == "npx":
        tool = words[0] if words[:1] in (["npm"], ["pnpm"], ["yarn"]) else ""
        return _package_publish(tool, args[[a.lower() for a in args].index(tool) + 1:]) if tool else ""
    if name in ("npm", "pnpm", "yarn") and words[:1] and words[0] in _NPM_WRITES:
        return f"{name} {words[0]}"
    if name == "yarn" and words[:2] == ["npm", "publish"]:
        return "yarn npm publish"
    if (name, words[:1]) in (("twine", ["upload"]), ("cargo", ["publish"])):
        return f"{name} {words[0]}"
    return ""


def headless_publish_reason(command: str) -> str:
    """The deny reason when `command` pushes, merges or publishes, else ''. It does not read the environment:
    callers check _publish_allowed_headless() first, and pass heredoc-free text."""
    for name, _cwd, sub, args in _tool_calls(command, None, _PUBLISH_TOOLS):
        if name == "git":
            verb = (sub or "").lower()
            if verb in _GIT_PUSHES:
                what = f"git {verb}"
            elif verb == "subtree" and "push" in (a.lower() for a in args):
                what = "git subtree push"
            else:
                what = ""
        elif name == "gh":
            what = _gh_publish(args)
        else:
            what = _package_publish(name, args)
        if what:
            return f"{_WHY_HEADLESS} ({what})"
    return ""


def _headless_publish_safe(text: str) -> str:
    """headless_publish_reason in a headless session, else ''. An error is "no match", as for staging: one rule must
    never switch off the rest of the guard (the credential, not this rule, is the boundary)."""
    if _publish_allowed_headless():
        return ""
    try:
        return headless_publish_reason(text)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


# ── no agent writes to rulesets, branch protection or environments ──
# Agents use an org-admin GitHub login, so an agent could change the `main` ruleset, the merge queue or a `production`
# environment that are meant to control it. This rule denies an agent `gh api` WRITE to those objects, in every
# session (interactive and headless; CADDIS_ALLOW_PUBLISH does not lift it). Reads stay free, and so do
# `gh ruleset list/view/check`. A planned change goes through scripts/caddis_protect.py, after the owner clicked Approve
# in the chat, or the owner runs it in their own shell (`! <command>` in Claude Code), which the guard does not see.
# A write is -X/--method with any value but GET or, with no method, a field or --input (gh then sends POST).
# Paths: repos/<o>/<r>/rulesets, orgs/<o>/rulesets, repos/<o>/<r>/branches/<b>/protection and
# repos/<o>/<r>/environments, each with every sub-path, with or without a leading `/`, as a full URL, or with the gh
# placeholders {owner}/{repo}/{branch} or a shell variable in place of a segment; dot segments are resolved and a
# `-i` short-flag bundle (`-iX PUT`) is read. `gh api graphql` denies when its query names a mutation on these
# objects; a query in a file (`-F query=@path`, the `query` string of an `--input` JSON body) is read, and a file the
# guard cannot read denies (fail closed): missing, too big, not JSON, or behind a shell variable or a `cd $VAR`.
# The gh reading (_gh_args) and the tokenizer (_tool_calls) are the ones the publish rule uses. Known limits (it
# catches accidents; a limited agent token is the boundary): a gh alias, curl or a script that calls the API, a query
# in a shell variable, `repositories/<id>/...` paths and a URL-encoded path are not read.
_WHY_RULE_WRITE = ("{what} changes a ruleset, branch protection or an environment; that needs the owner. For one repo, run "
                   "`caddis_protect.py prepare`, ask the owner its question, then run `apply`: only the owner's click on "
                   "Approve makes it work. Or the owner runs it in their own shell: `! <command>`")
# caddis_protect.py trusts the environment and the history of the main session, so two plain ways round it deny here.
# Read after quotes and escapes are gone. `$HOME/x` is a plain read and stays free; every other use of HOME is a change.
_HOME_READ = re.compile(r"\$\{?(?:env:)?(?:home|userprofile)\b\}?(?![},\s]*[-+*/%?:]{0,2}=)|%(?:home|userprofile)%")
_PROTECT_ENV = re.compile(r"\b(?:claude_config_dir|claude_code_session_id|claude_code_entrypoint|claudecode|caddis_headless"
                          r"|homedrive|homepath|pythonpath|pythonhome)\b|(?<![${])\benv:|(?<![\w-])path\}?\s*\+?="
                          r"|-u(?:home|userprofile)\b"
                          r"|(?<![/\\\w.~-])(?:home|userprofile)\b(?![/\\.])")
_RULE_PATH = re.compile(r"(?:repos/[^/]+/[^/]+/(?:rulesets|environments)|orgs/[^/]+/rulesets"
                        r"|repos/[^/]+/[^/]+/branches/.+/protection)(?:/|$)")
_RULE_MUTATION_NAMED = re.compile(r"\b(?:create|update|delete)(?:BranchProtectionRule|RepositoryRuleset|Environment)\b",
                                  re.I)
_RULE_WORD = re.compile(r"\b\w*(?:ruleset|branchprotection|environment)\w*", re.I)
_GQL_GAP = re.compile(r"[\s,]*(\(|#|\Z)")  # what follows a name on its line: "(", a comment or the line end
_GQL_MUTATION = re.compile(r"\bmutation\b", re.I)
_GH_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_API_HOST = re.compile(r"^[a-z][a-z0-9+.-]*://[^/]+/")
_GHES_PREFIX = re.compile(r"^api/v3(?:/|$)")  # a GitHub Enterprise Server REST URL, read after normpath
_GQL_ENDPOINTS = ("graphql", "api/graphql")  # api/graphql: a GitHub Enterprise Server URL
_GQL_FILE_MAX = 1_000_000
# A shell variable (`$X`, `${X}`, `$env:X`) becomes this mark + its name before the tokenizer runs, so `repos/$O/...`
# stays one word. A cd target or a query file path with the mark is unknown: cwd None, and the file denies.
_VAR_MARK = "\u2063"
_CMD_VAR = re.compile(r"%\w+%")  # a cmd variable in a file path: unknown too


def _gh_endpoint(word: str) -> str:
    """The REST path of a `gh api` endpoint: no scheme or host, no query, dot segments resolved, no `/` at either end
    (words are lower)."""
    path, url = _API_HOST.subn("", word.strip())
    path = path.split("?", 1)[0].split("#", 1)[0].strip("/")
    path = re.sub(r"^(?:\.\.?(?:/|$))+", "", posixpath.normpath(path) if path else "").strip("/")
    return _GHES_PREFIX.sub("", path) if url else path


def _rule_mutation(query: str) -> str:
    """The first name with Ruleset, BranchProtection or Environment that has arguments: a "(" after it, with only
    spaces, commas and comments between. Else ''. Read from the last line up, so a long text takes linear time."""
    found, opens = "", False  # opens: the text below starts with "(", spaces, commas and comments aside
    for line in reversed(re.split(r"[\r\n]", query)):
        for word in _RULE_WORD.finditer(line):
            gap = _GQL_GAP.match(line, word.end())
            if gap and (gap.group(1) == "(" or opens):
                found = word.group(0)
                break
        lead = _GQL_GAP.match(line)
        opens = bool(lead) and (lead.group(1) == "(" or opens)
    return found


def _gql_file(path: str, cwd: str | None) -> str | None:
    """The text of a GraphQL query file, or None when the guard cannot read it all (stdin, a shell variable, an
    unknown cwd, no file, anything but a regular file, a file over _GQL_FILE_MAX)."""
    if not path or path == "-" or _VAR_MARK in path or _CMD_VAR.search(path):
        return None
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        if cwd is None:
            return None
        path = os.path.join(cwd, path)
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):  # a folder, FIFO or device (CON, /dev/stdin) could hang the hook
            return None
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(_GQL_FILE_MAX + 1)
    except (OSError, ValueError):
        return None
    return text if len(text) <= _GQL_FILE_MAX else None


def _gql_body(path: str, cwd: str | None) -> str | None:
    r"""The `query` string of an `--input` JSON body, or None when the file cannot be read, is not JSON, or its
    `query` is not a string. Decoded, so a JSON escape (`\nmutation`, `\u0028`) cannot hide a mutation."""
    text = _gql_file(path, cwd)
    try:
        body = json.loads(text) if text is not None else None
    except ValueError:
        return None
    query = body.get("query") if isinstance(body, dict) else None
    return query if isinstance(query, str) else None


def _gql_texts(fields: list[tuple[str, str]], cwd: str | None) -> list[str] | None:
    """The GraphQL text a `gh api graphql` call sends: each `query` field (gh sends every other field as a variable),
    a `-F query=@file` file (`-f` sends `@file` as text) and an `--input` body. None when a file cannot be read."""
    texts = []
    for flag, value in fields:
        if flag == "--input":
            text = _gql_body(value, cwd)
        else:
            key, _sep, text = value.partition("=")
            if key.strip().lower() != "query":
                continue
            if flag in ("-F", "--field") and text.startswith("@"):
                text = _gql_file(text[1:], cwd)
        if text is None:
            return None
        texts.append(text)
    return texts


def gh_rule_write_reason(command: str, root: str | None = None) -> str:
    """The deny reason when `command` holds a `gh api` write to a ruleset, branch protection or an environment, else
    ''. `root` is the cwd the command runs in; a relative query file resolves against it (after any `cd`)."""
    # `{owner}` and `$O` would end a token: placeholders lose their braces, variables become _VAR_MARK + name.
    text = _SHELL_VAR.sub(lambda m: _VAR_MARK + m.group(1), _GH_PLACEHOLDER.sub(r"\1", command))
    for _name, cwd, _sub, args in _tool_calls(text, root, frozenset({"gh"})):
        words, method, fields = _gh_args(args)
        if words[:1] != ["api"] or len(words) < 2:
            continue
        path = _gh_endpoint(words[1]).replace(_VAR_MARK, "$")
        if path in _GQL_ENDPOINTS:
            texts = _gql_texts(fields, cwd)
            if texts is None:
                return _WHY_RULE_WRITE.format(what="`gh api graphql` with a query file the guard cannot read")
            for query in texts:
                if not _GQL_MUTATION.search(query):
                    continue
                named = _RULE_MUTATION_NAMED.search(query)
                name = named.group(0) if named else _rule_mutation(query)
                if name:
                    return _WHY_RULE_WRITE.format(what=f"`gh api graphql` mutation {name}")
            continue
        verb = method.strip().lstrip("=").upper() or ("POST" if fields else "GET")
        if verb != "GET" and _RULE_PATH.match(path):
            return _WHY_RULE_WRITE.format(what=f"`gh api -X {verb} {path}`")
    return ""


def _gh_rule_write_safe(text: str, root: str | None) -> str:
    """gh_rule_write_reason, or '' on an internal error: as for staging and publish, one rule must never switch off
    the rest of the guard (an unreadable query file is not an error; it denies)."""
    try:
        return gh_rule_write_reason(text, root)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


# ── no tree moves in a shared checkout (robustness #11) ──
# A checkout whose AGENTS.md says `Shared checkout: yes` has a dev service serving from it, and often a peer's
# uncommitted edits. `git switch`, `checkout <branch>`, `rebase`, `pull`, `merge`, `reset --hard` and `stash` move
# or discard its files. Interactive: ask. Headless (CADDIS_HEADLESS=1): deny, because deny-only mode turns every ask
# into a silent allow and a runner session has no one to ask. `restore`/`checkout` of `.` or a folder discard a
# peer's edits too; `reset --keep`/`--merge` count as `--hard`; `stash apply`/`pop` count. Free: `switch -c <new>` and
# `checkout -b <new>` with NO start point (a start point checks that commit out), `checkout [-- ] <file>`,
# `git worktree add`, `pull --dry-run`, and the recovery verbs (`rebase`/`merge` `--abort`/`--continue`/`--skip`/
# `--quit`), so a headless runner can always finish or undo a stopped operation. `checkout <name>` where <name> is
# both a path and a ref is a branch switch (one `git rev-parse`, run only then). The checkout is the one the command acts on (`cd`, `git -C`, as for staging). A
# linked worktree is never shared: AGENTS.md is tracked, so the worktree has the line too, but it is the safe place.
# Known limits (it catches accidents, it is not a boundary): a cwd from a variable (`cd $X`) is not followed, and a
# git alias is not read. The regex is the one in scripts/caddis_checkout_guard.py (SHARED_RE); guard_agy.py carries
# a copy, and test_guard_agy.py checks they agree.
_SHARED_RE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?Shared checkout:[ \t]*yes(?:\*\*)?[ \t]*(?:$|[(\-–—.:,;#])",
                        re.IGNORECASE | re.MULTILINE)
_SWITCH_CREATE = {"-c", "-C", "--create", "--force-create"}
_CHECKOUT_CREATE = {"-b", "-B", "--orphan"}
_GIT_RECOVERY = {"--abort", "--continue", "--skip", "--quit"}  # a stopped rebase/merge must be finishable headless
_RESET_MOVES = {"--hard", "--keep", "--merge"}
_FORCE = {"-f", "--force", "--discard-changes"}  # `switch -f -c x` / `checkout -f -b x` throw changes away


def _options(args: list[str]) -> list[str]:
    """The words before `--`. After `--` every word is a pathspec, even `-b` or `--staged`."""
    return args[:args.index("--")] if "--" in args else args


def _create_flag(word: str, creates: set[str]) -> bool:
    """`word` makes a branch: `-c`, attached `-cfoo`, or `--create=foo`."""
    return word in creates or any(word.startswith(c + "=") if c.startswith("--") else
                                  (word.startswith(c) and len(word) > len(c)) for c in creates)


def _create_moves(args: list[str], creates: set[str]) -> bool:
    """`switch -c <new> [<start>]` / `checkout -b <new> [<start>]`: True when a start point follows the new name, or
    `-f`/`--force`/`--discard-changes` throws the tree's changes away. The bare form starts from HEAD and keeps
    the tree; a start point checks that commit out."""
    opts = _options(args)
    if any(a in _FORCE for a in opts):
        return True
    named, skip = [], False
    for a in opts:
        if skip:
            skip = False
        elif a in creates:
            skip = True  # the next word is the new branch name (`-cfoo` / `--create=foo` carry it)
        elif not a.startswith("-"):
            named.append(a)
    return bool(named)


def _broad_path(path: str, cwd: str) -> bool:
    """A pathspec that can hold files other than the one named: `.`, a folder, a glob or pathspec magic (`:/`)."""
    if path.startswith(":") or any(c in path for c in "*?["):
        return True
    return os.path.isdir(os.path.join(cwd, path))


# No console window for the git call (a hook in a console-less session would flash one).
_NO_WINDOW_KW = {"creationflags": 0x08000000} if os.name == "nt" else {}


def _is_ref(name: str, cwd: str) -> bool:
    """True when `name` resolves as a commit in the repo at `cwd`. Git cannot run (missing, hung): True, so the
    caller asks. Called only when `name` is also a path, so most checkouts never pay for the git call. The wait is
    10 s: at 5 s a slow windows-latest runner timed out, `git checkout <file>` counted as a branch switch, and the
    guard tests flaked (.caddis/kb/ci-speed-and-test-rules.md § 23). The outer hook timeout is 30 s."""
    try:
        r = subprocess.run(["git", "-C", cwd, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
                           **_NO_WINDOW_KW)
    except (OSError, subprocess.SubprocessError):
        return True
    return r.returncode == 0


def _from_file(opts: list[str]) -> bool:
    """`--pathspec-from-file`: the paths are in a file the guard does not read, so assume they are broad."""
    return any(a == "--pathspec-from-file" or a.startswith("--pathspec-from-file=") for a in opts)


def _checkout_moves(args: list[str], cwd: str) -> bool:
    opts = _options(args)
    if _from_file(opts):
        return True
    if any(_create_flag(a, _CHECKOUT_CREATE) for a in opts):
        paths = args[len(opts) + 1:]
        return _create_moves(args, _CHECKOUT_CREATE) or any(_broad_path(p, cwd) for p in paths)
    if "--" in args:  # `checkout [<tree-ish>] -- <paths>`: only a broad pathspec discards more than the named file
        paths = args[args.index("--") + 1:]
        return not paths or any(_broad_path(p, cwd) for p in paths)
    named = [a for a in args if not a.startswith("-")]
    if not named or not all(os.path.exists(os.path.join(cwd, a)) for a in named):
        return True  # `checkout <branch>`, `checkout -`
    if _is_ref(named[0], cwd):  # a branch and a path share the name: git takes the branch
        return len(named) == 1 or any(_broad_path(p, cwd) for p in named[1:])
    return any(_broad_path(p, cwd) for p in named)


def _restore_moves(args: list[str], cwd: str) -> bool:
    opts = _options(args)
    staged = any(a in ("-S", "--staged") for a in opts)
    if staged and not any(a in ("-W", "--worktree") for a in opts):
        return False  # `restore --staged` changes the index only
    if _from_file(opts):
        return True
    paths, skip = list(args[len(opts) + 1:]), False
    for a in opts:
        if skip:
            skip = False
        elif a in ("-s", "--source"):
            skip = True
        elif not a.startswith("-"):
            paths.append(a)
    return any(_broad_path(p, cwd) for p in paths)


def _moves_tree(sub: str, args: list[str], cwd: str) -> bool:
    """True when `git <sub> <args>` moves or discards the work tree (see the block note)."""
    verb = sub.lower()
    if verb == "switch":
        if any(_create_flag(a, _SWITCH_CREATE) for a in _options(args)):
            return _create_moves(args, _SWITCH_CREATE)
        return True
    if verb == "checkout":
        return _checkout_moves(args, cwd)
    if verb == "restore":
        return _restore_moves(args, cwd)
    if verb in ("rebase", "merge"):
        return not any(a in _GIT_RECOVERY for a in args)
    if verb == "pull":
        return "--dry-run" not in args
    if verb == "reset":
        return any(a in _RESET_MOVES for a in args)
    if verb == "stash":
        return not (args[:1] and args[0].lower() in ("list", "show"))
    return False


def _declares_shared(cwd: str) -> bool:
    """The repo that holds `cwd` says `Shared checkout: yes` in its top AGENTS.md, and is not a linked worktree."""
    here = os.path.abspath(cwd)
    top = here
    while True:
        if os.path.exists(os.path.join(top, ".git")):
            break
        parent = os.path.dirname(top)
        if parent == top:
            top = here
            break
        top = parent
    gitfile = os.path.join(top, ".git")
    if os.path.isfile(gitfile):
        try:
            with open(gitfile, encoding="utf-8", errors="replace") as fh:
                line = fh.read().strip()
        except OSError:
            line = ""
        if line.lower().startswith("gitdir:") and "/worktrees/" in line.replace("\\", "/").lower():
            return False
    try:
        with open(os.path.join(top, "AGENTS.md"), encoding="utf-8", errors="replace") as fh:
            return bool(_SHARED_RE.search(fh.read()))
    except OSError:
        return False


def shared_checkout_reason(command: str, root: str | None) -> str:
    """The reason when `command` moves the tree of a checkout that says `Shared checkout: yes`, else ''.
    Callers pass heredoc-free text and treat an exception as "no match"."""
    for cwd, sub, args in _git_calls(command, root):
        if not sub or cwd is None or "$" in cwd or "%" in cwd or not os.path.isdir(cwd):
            continue
        if _moves_tree(sub, args, cwd) and _declares_shared(cwd):
            return (f"`git {sub.lower()}` moves the tree of a shared checkout (AGENTS.md says Shared checkout: yes; "
                    "a dev service or a peer uses it). Work in your own worktree instead: "
                    "`git worktree add <worktree root>/<repo>/<name> -b <branch> origin/<default>` (never under %TEMP%: "
                    "`caddis_worktree_root.py <name>` prints the path), and remove it when done")
    return ""


def _shared_checkout_safe(text: str, root: str | None) -> str:
    """shared_checkout_reason, but an error is "no match": one rule must never switch off the rest of the guard."""
    try:
        return shared_checkout_reason(text, root)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


def _strip_quotes(s: str) -> str:
    """Drop quotes so quoted flags/targets still match (rm '-rf' \"/\" → rm -rf /)."""
    return s.replace('"', "").replace("'", "")


def _has_flag(cmd: str, letter: str, longname: str) -> bool:
    """True if `cmd` carries the short flag (e.g. -rf / -r) or the long flag (--recursive)."""
    return bool(re.search(rf"(?:^|\s)-\w*{letter}\w*\b", cmd, re.I)) or longname in cmd.lower()


def _is_rm_recursive_force(cmd: str) -> bool:
    if not re.search(r"\brm\b", cmd):
        return False
    return _has_flag(cmd, "r", "--recursive") and _has_flag(cmd, "f", "--force")


def _is_win_recursive_delete(cmd: str) -> bool:
    """Native Windows recursive delete — the POSIX ``rm`` path is handled by _is_rm_recursive_force.

    Catches PowerShell ``Remove-Item -Recurse -Force`` (and the Remove-Item aliases ri/rmdir/rd/del/
    erase) plus cmd.exe ``rmdir``/``rd``/``del``/``erase`` with the ``/s`` recurse-subdirectories switch.
    This is a Windows-primary environment, so these are the real footguns the POSIX rules miss."""
    if not re.search(r"(?:^|[\s;&|(])(?:remove-item|ri|rmdir|rd|del|erase)\b", cmd, re.I):
        return False
    ps_recurse_force = bool(re.search(r"(?:^|\s)-rec\w*", cmd, re.I)) and bool(re.search(r"(?:^|\s)-for\w*", cmd, re.I))
    cmd_slash_s = bool(re.search(r"(?:^|\s)/s\b", cmd, re.I))
    return ps_recurse_force or cmd_slash_s


_FIND_DELETE = r"\bfind\b.*?(?:-delete\b|-exec\s+rm\b)"
# Line continuations join a statement across physical lines: bash `\` and PowerShell backtick.
_CONTINUATION = re.compile(r"[\\`]\r?\n")


def _statements(c: str) -> list[str]:
    """Split a command on `;`, `&&`, `||` and newlines — ONLY at the top level.

    A separator inside quotes (`bash -c 'cd ~; rm -rf .'`), inside a subshell or block
    (`(cd ~; rm -rf .)`), or after a line continuation does not end a statement. The first version
    split on every one, and turned those real root deletes from deny into ask — a silent allow
    under deny-only. An unclosed quote or bracket keeps the rest as one statement, which errs
    toward deny. A pipe is never a separator: `find / | xargs rm -rf` is one statement. Quotes are
    stripped per statement afterwards, as the whole-command rules do.
    """
    c = _CONTINUATION.sub(" ", c)
    out: list[str] = []
    cur: list[str] = []
    quote, depth, i = "", 0, 0
    while i < len(c):
        ch = c[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "({":
            depth += 1
        elif ch in ")}" and depth:
            depth -= 1
        elif depth == 0 and (ch in ";\n" or c[i:i + 2] in ("&&", "||")):
            out.append("".join(cur))
            cur = []
            i += 1 if ch in ";\n" else 2
            continue
        cur.append(ch)
        i += 1
    out.append("".join(cur))
    return [_strip_quotes(s) for s in out]


def _catastrophic_statement(c: str) -> str:
    """The deny reason when ONE statement both destroys recursively and names a root, else ''.

    Tested per statement, not per command. Testing "is there a recursive delete" and "is there a
    root-looking token" each across the whole command denied a scratchpad cleanup because an
    unrelated `~` or `C:` sat on another line (found 2026-09-10). The agent then ran the same
    delete inside the projects directory instead, where a junction is actually dangerous."""
    for seg in _statements(c):
        if not _CATASTROPHIC_TARGET.search(seg):
            continue
        sl = seg.lower()
        if _is_rm_recursive_force(seg):
            return "recursive force-delete of a root/home path (rm -rf)"
        if re.search(_FIND_DELETE, sl):
            return "find -delete from a root/home path"
        if _is_win_recursive_delete(seg):
            return "recursive force-delete of a root/home path (Windows Remove-Item/rmdir)"
        if (re.search(r"\bchmod\b", sl) and _has_flag(seg, "r", "--recursive")
                and re.search(r"\b0?777\b", sl)):
            return "recursive chmod 777 on a root path"
    return ""


# Shell constructs that WRITE to a named target: redirections, and the usual suspects that take
# a path argument. Matching the target lets classify_write judge it, so the shell path and the
# Write/Edit path can never disagree about what counts as a secret.
_SHELL_WRITE_TARGET = re.compile(
    r"""(?:
          >>?\s*(?P<redir>(?:"[^"]+"|'[^']+'|[^\s|;&<>]+))                      # > file   >> file
        | \|\s*tee\s+(?:-a\s+)?(?P<tee>(?:"[^"]+"|'[^']+'|[^\s|;&<>]+))          # | tee file
        | -(?:Path|FilePath|LiteralPath)\s+(?P<ps>[^\s|;&]+) # Set-Content -Path file
        | \bOut-File\s+(?P<outfile>(?:"[^"]+"|'[^']+'|[^\s|;&]+))                # Out-File file
    )""",
    re.IGNORECASE | re.VERBOSE,
)


def _shell_write_targets(command: str) -> list[str]:
    """Every path this command appears to write to, quotes removed: a redirection, `| tee`, `| Out-File`, and the
    targets of the writer programs the config rule knows (cp, mv, Copy-Item, Set-Content, New-Item, Tee-Object, sed -i,
    ...). Not the regex's `-Path` group: `Get-Content -Path x` reads. Best-effort by design: a miss degrades to the old
    behaviour, it never invents a denial. guard_agy.py carries a copy; test_guard_agy.py checks they agree."""
    # The tokenizer splits on `$`, so in `$HOME/x` the home part would be lost.
    command = _SHARE_DOLLAR.sub("", _CADDIS_HOME_VAR.sub(_CADDIS_HOME_MARK, _HOME_VAR.sub("~", command)))
    out = [m.group(g).strip("'\"") for m in _SHELL_WRITE_TARGET.finditer(command)
           for g in ("redir", "tee", "outfile") if m.group(g)]
    try:
        for name, _cwd, _sub, args in _tool_calls(command, None, _CONFIG_WRITERS):
            if name == "sed":
                if any(a.startswith(("-i", "--in-place")) for a in args):
                    out += [a for a in args if not a.startswith("-")]
            elif name == "tee":
                out += [a for a in args if not a.startswith(("-", "<", ">"))]
            elif name in _CONFIG_SETTERS:
                out += _setter_targets(args)
            else:
                out += _copier_targets(args)
    except Exception:  # noqa: BLE001 - a tokenizer failure keeps the regex targets; it never switches the rule off
        pass
    return out


# Shell writes onto the guard's config: redirections and `| tee` / `| Out-File` (the regex above, not its -Path
# group: Get-Content -Path reads), then the programs below, found with the tokenizer (wrapped shells and `cd` count).
# Known limits: an interpreter one-liner (`python -c "open(...,'w')"`), a script that writes the file, a variable
# other than the home folder (_HOME_VAR), a symlink or glob that points at the file.
_CONFIG_COPIERS = frozenset({"cp", "copy", "mv", "move", "copy-item", "move-item", "cpi", "mi", "install"})
_CONFIG_SETTERS = frozenset({"set-content", "sc", "add-content", "ac", "out-file", "new-item", "ni", "tee-object"})
_CONFIG_WRITERS = _CONFIG_COPIERS | _CONFIG_SETTERS | {"tee", "sed"}
_PS_PATH_PARAMS = {"-path", "-literalpath", "-filepath", "-pspath"}
_PS_VALUE_PARAMS = {"-value", "-encoding", "-inputobject", "-width", "-stream", "-delimiter", "-itemtype",
                    "-filter", "-include", "-exclude", "-credential", "-variable"}


def _setter_targets(args: list[str]) -> list[str]:
    """Set-Content / Out-File / New-Item: the -Path value, else the first positional word (+ New-Item -Name)."""
    path, name, positional, i = "", "", [], 0
    while i < len(args):
        word = args[i].lower()
        if word in _PS_PATH_PARAMS and i + 1 < len(args):
            path, i = args[i + 1], i + 2
        elif word == "-name" and i + 1 < len(args):
            name, i = args[i + 1], i + 2
        elif word in _PS_VALUE_PARAMS:
            i += 2
        else:
            if not word.startswith(("-", ">", "<")):
                positional.append(args[i])
            i += 1
    path = path or (positional[0] if positional else "")
    return [os.path.join(path or ".", name) if name else path] if (path or name) else []


def _copier_targets(args: list[str]) -> list[str]:
    """cp / mv / Copy-Item / Move-Item: the destination, and destination/<source name> for a folder destination."""
    sources, dest, i = [], "", 0
    while i < len(args):
        word = args[i].lower()
        if word in ("-destination", "-t", "--target-directory") and i + 1 < len(args):
            dest, i = args[i + 1], i + 2
            continue
        if word.startswith("--target-directory="):
            dest = args[i].split("=", 1)[1]
        elif word in ("-path", "-literalpath") and i + 1 < len(args):
            sources.append(args[i + 1])
            i += 1
        elif not word.startswith(("-", ">", "<")):
            sources.append(args[i])
        i += 1
    if not dest and len(sources) >= 2:
        dest = sources.pop()
    if not dest:
        return []
    return [dest] + [os.path.join(dest, os.path.basename(src.replace("\\", "/"))) for src in sources]


def _hub_delete_safe(text: str) -> str:
    """The deny reason when a delete command (rm, Remove-Item, ...) names the hub folder, else ''. An error is
    "no match": one rule must never switch off the rest."""
    try:
        for target in _hub_delete_targets(text):
            if hub_dir_reason(target, shell=True):
                return f"shell command deletes in the caddis hub folder (~/.caddis/hub); {_WHY_HUB.split('; ', 1)[1]}"
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""
    return ""


def guard_config_shell_reason(command: str) -> str:
    """The ask reason when a shell command writes a `.caddis/config.toml` or `~/.caddis/*.toml`, else ''.
    Callers pass heredoc-free text and treat an exception as "no match"."""
    targets = _shell_write_targets(command)
    for target in targets:
        why = guard_config_reason(target)
        if why:
            return f"shell command {why}"
    return ""


def _config_shell_safe(text: str) -> str:
    """guard_config_shell_reason, but an error is "no match": one rule must never switch off the rest."""
    try:
        return guard_config_shell_reason(text)
    except Exception:  # noqa: BLE001 - fail open for this rule only; the other rules still run
        return ""


_HEREDOC_MARKER = re.compile(
    r"<<(-?)[ \t]*(?:'([A-Za-z_][A-Za-z_0-9]*)'|\"([A-Za-z_][A-Za-z_0-9]*)\"|([A-Za-z_][A-Za-z_0-9]*))"
)
_HEREDOC_INTERPRETER = re.compile(
    r"^\s*(?:\S*/)?(?:bash|sh|zsh|dash|python|python3|py|node|ruby|perl|pwsh|powershell)\b",
    re.I,
)


def _unquoted_at(line: str, position: int) -> bool:
    """Whether a token at position is outside single and double quotes on this line."""
    quote = ""
    escaped = False
    for char in line[:position]:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
    return not quote and not escaped


def _without_heredoc_bodies(command: str) -> str:
    """Skip complete data-only heredocs; preserve executable and incomplete bodies."""
    lines = command.splitlines(keepends=True)
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        markers = []
        executable = False
        for marker in _HEREDOC_MARKER.finditer(line):
            pos = marker.start()
            if (pos and not (line[pos - 1].isspace() or line[pos - 1] in ";&|")
                    or not _unquoted_at(line, pos)):
                continue
            markers.append((next(group for group in marker.groups()[1:] if group is not None),
                            marker.group(1) == "-"))
            owner = re.split(r"[;&|]", line[:pos])[-1]
            executable |= bool(_HEREDOC_INTERPRETER.match(owner))
        if not markers:
            kept.append(line)
            i += 1
            continue
        end = i
        for tag, strip_tabs in markers:
            end += 1
            while end < len(lines):
                candidate = lines[end].rstrip("\r\n")
                if (candidate.lstrip("\t") if strip_tabs else candidate) == tag:
                    break
                end += 1
            if end == len(lines):
                return command
        kept.extend(lines[i:end + 1] if executable else [line])
        i = end + 1
    return "".join(kept)


# ── Phase 6: reading or copying onto a secret env file through the shell ─────
# Match copy/move verbs as whole tokens. Source and destination paths are checked below with the
# same path classifiers used by Read and Write.
_COPY_DEST = re.compile(r"(?i)(?:cp|mv|copy|move|copy-item|move-item)\Z")

# These verbs take file operands. Pattern tools (select-string/sls, grep/rg/findstr/awk/sed) take
# search patterns too, so matching an env-looking argument would block ordinary searches.
# Known limits: free text containing both a verb and `.env` (for example a commit message saying
# `never cat .env`) is denied; `git diff .env`, `git log -p .env`, bare `tee .env`, and
# `docker --env-file` are not blocked. Command substitution
# (`cat $(echo .env)`), PowerShell .NET file calls
# (`[IO.File]::ReadAllText`), and scripts that open the file themselves are not parsed here.
_ENV_READ = re.compile(
    r"(?i)(?:cat|type|more|less|head|tail|get-content|gc|base64|xxd|od|strings|hexdump|sort|nl|tac|source|\.)\Z"
)
_INPUT_REDIRECT = re.compile(r"(?<!<)<(?!<)\s*([^\s|;&<>]+)")

# python/node/etc. run inline with -c/-e that touches a `.env*` file, e.g. `open('.env')`.
# The mandatory [\s'"/\\] immediately before "\.env" is load-bearing: without it, `.env` would
# match inside `process.env.HOME` (preceded by "s" from "process") and deny an ordinary command
# that merely mentions an environment VARIABLE, not the FILE. Found while testing this phase.
_INLINE_ENV = re.compile(
    r"(?i)\b(python\d?|py|node|ruby|perl)\b\s+(-c|-e)\s+.*[\s'\"/\\]\.env"
    r"(?!\.(example|sample|template|dist))\b",
    re.DOTALL,
)


def _copy_segments(c: str) -> list[str]:
    """Segments of ``c`` split on ``;``, ``&&``, a bare newline and a bare ``|`` (quote/paren-aware).

    Unlike ``_statements`` (used for the catastrophic-delete check), a pipe IS a boundary here:
    `some_cmd | cp x .env` still has `cp x .env` naming its own destination at the end of ITS
    segment, and `_COPY_DEST`'s trailing `$` anchor needs that segment on its own to match."""
    c = _CONTINUATION.sub(" ", c)
    out: list[str] = []
    cur: list[str] = []
    quote, depth, i = "", 0, 0
    while i < len(c):
        ch = c[i]
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "({":
            depth += 1
        elif ch in ")}" and depth:
            depth -= 1
        elif depth == 0 and (ch in ";\n|" or c[i:i + 2] == "&&"):
            out.append("".join(cur))
            cur = []
            i += 2 if c[i:i + 2] == "&&" else 1
            continue
        cur.append(ch)
        i += 1
    out.append("".join(cur))
    return [_strip_quotes(s).strip() for s in out]


def _shell_env_access(command: str) -> tuple[str, str]:
    """Check simple shell file operands in one pass per command segment."""
    for seg in _copy_segments(command):
        # Redirection can precede or follow the command: `< .env cat` and `cat < .env`.
        for match in _INPUT_REDIRECT.finditer(seg):
            if classify_read(match.group(1))[0] == "deny":
                return "deny", "shell command reads a secret env file"

        words = seg.split()
        for index, word in enumerate(words):
            if word.lower() == "dd":
                for arg in words[index + 1:]:
                    if arg.startswith("if=") and classify_read(arg[3:])[0] == "deny":
                        return "deny", "shell command reads a secret env file"
                break

            if word.lower() == "git" and index + 1 < len(words) and words[index + 1].lower() == "show":
                for arg in words[index + 2:]:
                    if ":" in arg and classify_read(arg.split(":", 1)[1])[0] == "deny":
                        return "deny", "shell command reads a secret env file"
                break

            if _COPY_DEST.fullmatch(word):
                operands: list[str] = []
                destination = ""
                i = index + 1
                while i < len(words):
                    arg = words[i]
                    if arg.lower() in ("-path", "-literalpath", "-source", "-destination") and i + 1 < len(words):
                        if arg.lower() == "-destination":
                            destination = words[i + 1]
                        else:
                            operands.append(words[i + 1])
                        i += 2
                    elif not arg.startswith("-"):
                        operands.append(arg)
                        i += 1
                    else:
                        i += 1
                if not destination and len(operands) >= 2:
                    destination = operands.pop()
                if destination and classify_write(destination)[0] == "deny":
                    if root_write_reason(destination):  # a root write has its own reason (and advice)
                        return "deny", f"shell command {root_write_reason(destination)}"
                    return "deny", f"shell command copies onto a secret file ({destination})"
                if any(classify_read(source)[0] == "deny" for source in operands):
                    return "deny", "shell command copies a secret env file"
                break

            if _ENV_READ.fullmatch(word):
                if any(classify_read(path)[0] == "deny" for path in words[index + 1:]):
                    return "deny", "shell command reads a secret env file"
                break
    return "allow", ""


def classify_bash(command: str, root: str | None = None) -> tuple[str, str]:
    """Risk tier (deny|ask|allow) + reason for a shell command. ``root`` is the cwd the command runs in
    (default: this process's cwd); `git add <dir>` resolves against it."""
    c = command.strip()
    data_free = _without_heredoc_bodies(c)
    cl = c.lower()
    n = _strip_quotes(c)          # quote-normalized: defeats `rm '-rf' "/"` evasion
    nl = n.lower()

    # ── deny: copying or reading a secret env file through the shell ──
    # First, so `cp .env /tmp/x` keeps its "copies a secret env file" reason (the write rule below would also
    # deny it, through the `/tmp/x/.env` folder-destination target). guard_agy.py classifies no read tool.
    _tier, _reason = _shell_env_access(_strip_quotes(data_free))
    if _tier == "deny":
        return _tier, _reason

    # ── deny: writing a secret through the shell ──
    # classify_write denied `.env` and credential files; classify_bash had no equivalent, so the
    # SAME file was denied via Edit and waved through via `echo ... > .env`. Observed live: a phase
    # blocked on Edit, then written by a shell command minutes later. Delegating to classify_write
    # rather than restating its patterns is the point — two copies of a secret list would drift.
    _targets = _shell_write_targets(data_free)
    for _target in _targets:
        if hub_dir_reason(_target, shell=True):  # the shell reads quotes, escapes and globs; a tool path does not
            return "deny", f"shell command {_WHY_HUB}"
        _tier, _why = classify_write(_target)
        if _tier == "deny":
            return "deny", f"shell command {_why}"
    for _target in _root_write_targets(data_free):
        _why = root_write_reason(_target)
        if _why:
            return "deny", f"shell command {_why}"
    _hub = _hub_delete_safe(data_free)
    if _hub:
        return "deny", _hub
    _transcript = _transcript_shell_safe(data_free, _targets)
    if _transcript:
        return "deny", _transcript
    # Whole text: a heredoc body can carry the switch. Off only while an owner chat approval is checked again.
    _switch = "" if _switch_rules_off else _switch_shell_safe(c, _targets, root)
    if _switch:
        return "deny", _switch
    _reg = _reg_import_safe(c)  # always on: a .reg file can set a switch with no name in the command
    if _reg:
        return "deny", _reg

    # ── deny: an inline python/node/etc. one-liner that touches a secret env file ──
    if _INLINE_ENV.search(c) and not env_files_allowed():
        return "deny", "inline interpreter touches a secret env file"

    rm_rf = _is_rm_recursive_force(n)
    find_delete = bool(re.search(_FIND_DELETE, nl))
    win_del = _is_win_recursive_delete(n)

    # ── deny: catastrophic ──
    why = _catastrophic_statement(c)
    if why:
        return "deny", why
    if re.search(r"\brmtree\s*\(\s*['\"]?(?:/|~|[A-Za-z]:\\?)['\"]?\s*\)", c, re.I):
        return "deny", "recursive tree delete of a root/home path (rmtree)"
    if _FORK_BOMB.search(c):
        return "deny", "fork bomb"
    if re.search(r"\bdd\b.*\bof=/dev/", nl) or re.search(r"\bmkfs", nl) or re.search(r">\s*/dev/sd[a-z]", nl):
        return "deny", "writes directly to a disk device"
    _env_stage = _git_env_stage_safe(data_free, os.getcwd() if root is None else root)
    if _env_stage:  # always on: CADDIS_GUARD_ALLOW_ENV never lifts it
        return "deny", _env_stage
    _staging = _git_staging_safe(data_free, os.getcwd() if root is None else root)
    if _staging:
        return "deny", _staging
    _rule_write = _gh_rule_write_safe(data_free, os.getcwd() if root is None else root)
    if _rule_write:  # every session: the runner's CADDIS_ALLOW_PUBLISH does not lift it
        return "deny", _rule_write
    _publish = _headless_publish_safe(data_free)
    if _publish:
        return "deny", _publish
    _shared = _shared_checkout_safe(data_free, os.getcwd() if root is None else root)
    if _shared and _headless():
        return "deny", f"headless session: {_shared}"

    # ── ask: destructive-but-legit ──
    _config = _config_shell_safe(data_free)
    if _config:
        return "ask", _config
    if _shared:
        return "ask", _shared
    if rm_rf:
        return "ask", "recursive force-delete (rm -rf)"
    if find_delete:
        return "ask", "find with -delete / -exec rm"
    if win_del:
        return "ask", "recursive delete (Windows Remove-Item -Recurse / rmdir /s)"
    # git rules tolerate intervening options (e.g. `git -c k=v push --force`) but stay within one
    # command segment (the [^;&|]* won't cross a ; && || into an unrelated command). The trailing
    # `+\S` catches a force-push via refspec (`git push origin +main`), not just the --force flags.
    if re.search(r"\bgit\b[^;&|]*\bpush\b[^;&|]*(--force\b|--force-with-lease\b|(?:^|\s)-f\b|(?:^|\s)\+\S)", c):
        return "ask", "git force-push"
    if re.search(r"\bgit\b[^;&|]*\breset\s+--hard\b", c):
        return "ask", "git reset --hard"
    if re.search(r"\bgit\b[^;&|]*\bclean\b[^;&|]*(?:^|\s)-\w*f", c):
        return "ask", "git clean (force)"
    if re.search(r"\bgit\b[^;&|]*\bfilter-(repo|branch)\b", c):
        return "ask", "git history rewrite"
    if re.search(r"\b(drop\s+(table|database|schema)|truncate\s+table)\b", cl):
        return "ask", "destructive SQL (drop/truncate)"
    if re.search(r"\b(npm|yarn|pnpm)\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b", cl):
        return "ask", "publishing a package"
    if re.search(r"\b(curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(sudo\s+)?(sh|bash|zsh|iex|python)\b", cl):
        return "ask", "piping a download into a shell"
    return "allow", ""


def decide(tool_name: str, tool_input, allow_patterns: list[str], root: str | None = None) -> tuple[str, str]:
    """Top-level decision. Classify FIRST; the allow escape hatch may only DOWNGRADE an `ask` to
    `allow` (never override a `deny`), and it matches the command/path value — not the JSON envelope —
    so a key name like "command" can't disable the guard. Never raises on a malformed payload."""
    if not isinstance(tool_input, dict):
        return "allow", ""

    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        target = str(tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or "")
        tier, reason = classify_write(target) if target else ("allow", "")
        if tier != "deny" and transcript_write_reason(target):
            return "deny", _WHY_TRANSCRIPT
        if tier != "deny" and is_switch_file(target, root=root) and not _switch_rules_off:
            why = switch_tool_reason(tool_name, target, tool_input, root)
            if why:
                return "deny", why
    elif tool_name == "apply_patch":
        raw_cmd = tool_input.get("command")
        paths: list[str] = []
        if isinstance(raw_cmd, str):
            markers = ("*** Add File:", "*** Update File:", "*** Delete File:", "*** Move to:")
            for line in raw_cmd.splitlines():
                for marker in markers:
                    if line.startswith(marker):
                        p = line[len(marker):].strip()
                        if p:
                            paths.append(p)
                        break
        # Every file in the patch: a deny wins, else the first ask file the allow-list does not cover asks.
        # (Matching only the first ask file let an allow-listed lockfile carry `.caddis/config.toml` through.)
        tiers = [(p, *classify_write(p)) for p in paths]
        deny = next(((t, r) for _p, t, r in tiers if t == "deny"), None)
        if deny:
            return deny
        if any(transcript_write_reason(p) for p in paths):
            return "deny", _WHY_TRANSCRIPT
        why = _patch_switch_reason(raw_cmd, root) if isinstance(raw_cmd, str) and not _switch_rules_off else ""
        if why:
            return "deny", why
        return next(((t, r) for p, t, r in tiers if t == "ask" and not _allow_listed(p, allow_patterns)),
                    ("allow", ""))
    elif tool_name in ("Bash", "PowerShell"):
        # PowerShell is a DISTINCT tool on Windows-primary hosts. Classifying only "Bash" meant
        # `Remove-Item -Recurse -Force <root>` bypassed every tier — while _is_win_recursive_delete
        # below exists for precisely those commands. The rule could never fire on the tool that
        # actually issues them. Verified live before fixing.
        target = str(tool_input.get("command", ""))
        tier, reason = classify_bash(target, root)
    elif tool_name == "Read":
        # Read never writes, so it only ever needs classify_read's deny/allow — no ask tier, no
        # lockfile/CI rules (reading a lockfile isn't consequential; writing one is).
        target = str(tool_input.get("file_path") or tool_input.get("path") or "")
        tier, reason = classify_read(target) if target else ("allow", "")
    elif tool_name == "Grep":
        target = tool_input.get("path") or tool_input.get("glob") or ""
        if not isinstance(target, str):
            return "allow", ""
        if tool_input.get("path"):
            base = target.replace("\\", "/").rstrip("/ .").split("/")[-1].lower()
            tier, reason = (("deny", "searches a secrets directory") if base in ("secrets", ".secrets")
                            else classify_read(target))
        elif any(char in target for char in "*?[]{}!"):
            pattern = target.replace("\\", "/").split("/")[-1].lower()
            allow_env = env_files_allowed()
            names = [n for n in _SECRET_GLOB_CANDIDATES if not (allow_env and n in _ENV_GLOB_CANDIDATES)]
            tier, reason = (("deny", "search glob can match a secret file")
                            if any(fnmatch.fnmatchcase(name, pattern) for name in names)
                            else ("allow", ""))
        else:
            tier, reason = classify_read(target) if target else ("allow", "")
    else:
        return "allow", ""

    if tier == "ask" and _allow_listed(target, allow_patterns):
        return "allow", ""
    return tier, reason


def _allow_listed(target: str, allow_patterns: list[str]) -> bool:
    """The `[guard] allow` escape hatch: a substring of ``target``, case-insensitive."""
    return any(pat and pat.lower() in target.lower() for pat in allow_patterns)


# ── the shared-tree lock during a spawn-session handover ─────────────────────
# `spawn-session.md` told the child not to move the shared checkout while both sessions are live.
# The parent pasted it verbatim and the successor switched branches within the hour (2026-09-10);
# four files the parent had corrected reverted under it. A rule that has to be remembered is not a
# gate, so while a handshake is open the guard refuses the git commands that move or discard the
# tree. DENY, not ask: deny-only mode turns every ask into a silent allow, and that is the mode the
# failure happened in.
#
# The verb must be git's SUBCOMMAND (first word after global options), so `git commit -m "reset x"`
# and `git worktree add ... -b feat` pass. `stash list` / `stash show` only read.
_TREE_MOVING_GIT = re.compile(
    r"\bgit(?:\s+-[Cc]\s+\S+|\s+--?[\w-]+(?:=\S+)?)*\s+"
    r"(?:switch|checkout|restore|rebase|reset|clean|stash(?!\s+(?:list|show)\b))(?=\s|$|[;&|])",
    re.I,
)
# Older than this is an abandoned handshake, not a live one — two REJECTs end a handshake that
# `close` can never accept, and it must not lock the tree forever.
_HANDSHAKE_LIVE_S = 24 * 3600


def _open_handshake(start: str) -> str:
    """Id of a spawn-session handshake still open in the repo holding ``start``, or ''."""
    here = os.path.abspath(start)
    while True:
        d = os.path.join(here, _ARTIFACT_DIR, "spawn-session")
        if os.path.isdir(d):
            now = time.time()
            try:
                names = sorted(os.listdir(d))
            except FileNotFoundError:  # gone since isdir: no handshake. Any other OSError reaches tree_lock_check.
                return ""
            for name in names:
                if not name.endswith("-handshake.json"):
                    continue
                # A file that is not a lock (unreadable, not an object, no `tree_lock: true`) is skipped. It must
                # never raise: the hook would fail closed and deny every tree-moving git command.
                try:
                    with open(os.path.join(d, name), encoding="utf-8") as fh:
                        st = json.load(fh)
                except Exception:
                    continue
                # `tree_lock` is written by handshakes opened since the lock existed. Older files
                # never stamped `closed_at`, so without this opt-in a handshake finished under the
                # old code would lock a live session's tree — measured on a real one, 11h old.
                if not isinstance(st, dict) or st.get("tree_lock") is not True or st.get("closed_at"):
                    continue
                # An explicit open lock fails closed: a missing or bad `opened_at` is live, never abandoned.
                try:
                    opened = float(st["opened_at"])
                except (KeyError, TypeError, ValueError):
                    opened = now
                if math.isfinite(opened) and now - opened > _HANDSHAKE_LIVE_S:
                    continue
                return str(st.get("id") or name[: -len("-handshake.json")])
            return ""
        parent = os.path.dirname(here)
        if parent == here:
            return ""
        here = parent


def tree_lock_check(command: str, root: str) -> tuple[str, str]:
    """("deny", why) when ``command`` would move a checkout a live handshake shares; ("ask", why) when the handshake
    folder cannot be read, so a live lock may be hidden; else ("", "")."""
    m = _TREE_MOVING_GIT.search(command)
    if not m:
        return "", ""
    # `git -C <path>` acts on <path>, not on the checkout the command was issued from.
    target = re.search(r"\s-C\s+(\S+)", m.group(0))
    if target:
        root = os.path.join(root, target.group(1).strip("'\""))
    try:
        hs = _open_handshake(root)
    except OSError as exc:
        return "ask", (f"cannot read the spawn-session handshakes ({type(exc).__name__}), so another session may "
                       "share this checkout; confirm that no handshake is open before you move the tree")
    if not hs:
        return "", ""
    return "deny", _tree_lock_why(hs)


def tree_lock_reason(command: str, root: str) -> str:
    """The deny reason when ``command`` would move a checkout a live handshake shares, else ''."""
    tier, why = tree_lock_check(command, root)
    return why if tier == "deny" else ""


def _tree_lock_why(hs: str) -> str:
    return (f"spawn-session handshake `{hs}` is open, so two sessions share this checkout. Moving or "
            "discarding the tree here carries or destroys the other session's uncommitted work. "
            "Work in your own tree instead: `git worktree add <scratch>/<name> -b <branch> "
            "origin/main`, and remove it when the work lands. The lock lifts at `handshake close`")


# ── hook I/O glue ────────────────────────────────────────────────────────────
_TRUTHY = {"1", "true", "yes", "on"}


def _config_path(root: str) -> str | None:
    """The repo's ``.caddis/config.toml``, or ``None`` if it doesn't exist."""
    cfg = os.path.join(root, _ARTIFACT_DIR, "config.toml")
    return cfg if os.path.isfile(cfg) else None


def _load_guard_config(root: str) -> dict:
    """Parse the ``[guard]`` table from the repo's ``config.toml``; {} on any problem."""
    cfg = _config_path(root)
    if cfg is None:
        return {}
    try:
        import tomllib
        with open(cfg, "rb") as fh:
            data = tomllib.load(fh)
        section = data.get("guard", {})
        return section if isinstance(section, dict) else {}
    except Exception:
        return {}


def _load_allow(root: str) -> list[str]:
    allow = _load_guard_config(root).get("allow", [])
    return [str(x) for x in allow] if isinstance(allow, list) else []


def _env_off() -> bool:
    return os.environ.get(f"{_ENV_PREFIX}_GUARD_DISABLED", "").strip().lower() in _TRUTHY


def _config_off(section: dict) -> bool:
    """A config off switch in the ``[guard]`` table: ``enabled = false`` or ``mode = "off"``."""
    return section.get("enabled") is False or str(section.get("mode", "")).strip().lower() == "off"


def guard_disabled(root: str | None = None) -> bool:
    """True when the guard is turned off entirely (all tiers bypassed): env CADDIS_GUARD_DISABLED, interactively.

    Robustness #13: the config file cannot do this any more (a model can write it; see ``deny_only``), and a
    headless session ignores the env var too. ``root`` is kept for callers; the answer no longer reads it."""
    return _env_off() and not _headless()


def deny_only(root: str) -> bool:
    """True when the guard keeps DENY (silent hard-block of catastrophes) but suppresses the ASK tier
    (downgrades ask -> allow), so it NEVER prompts. For autonomous / no-prompt workflows that still
    want a catastrophe net: a big plan runs uninterrupted, only a truly destructive call is blocked.

    On: env ``CADDIS_GUARD_MODE=deny-only``; config ``[guard] mode = "deny-only"``; a config off switch
    (``enabled = false`` / ``mode = "off"``); the env off switch in a headless session. Read silently."""
    _mode = os.environ.get(f"{_ENV_PREFIX}_GUARD_MODE", "")
    if _mode.strip().lower() == "deny-only" or (_env_off() and _headless()):
        return True
    section = _load_guard_config(root)
    return _config_off(section) or str(section.get("mode", "")).strip().lower() == "deny-only"


# A shell or write call is denied when the guard itself fails; a read stays open (robustness #13).
_FAIL_CLOSED_TOOLS = frozenset({"Bash", "PowerShell", "Monitor", "Write", "Edit", "MultiEdit", "NotebookEdit",
                                "apply_patch"})
_HOOK_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")


def _note(feature: str, exc: BaseException, root=None) -> None:
    """Log a guard failure: one stderr line, and the caddis hook ledger when it can be loaded. Never raises."""
    try:
        sys.stderr.write(f"[caddis guard] {feature}: {type(exc).__name__}: {str(exc)[:200]}\n")
    except Exception:
        pass
    try:
        if _HOOK_SCRIPTS not in sys.path:
            sys.path.insert(0, _HOOK_SCRIPTS)
        import hook_log
        hook_log.record("guard", feature, exc, root if isinstance(root, str) else None)
    except Exception:
        pass  # the ledger must never block the tool call


# ── owner chat approval of a guard switch (owner decision, 13 Dec 2026) ─────
# An agent may change a guard switch only right after the owner picked a Yes answer that names the switch ("Yes, set
# CADDIS_GUARD_MODE") to an interactive question (AskUserQuestion) that names it too, in that session: interactive Claude Code only, never headless, never a
# subagent. The answer is read from the transcript the payload names (not from env). Only a switch deny pays for the
# read. The parser is a minimal copy of scripts/caddis_roadmap.py _owner_chat_candidate (this hook imports nothing
# from scripts/): non-sidechain lines, tool_use ids mapped to names from assistant lines, a user line with a parseable
# timestamp, a non-error tool_result for AskUserQuestion and a non-empty dict[str, str] toolUseResult.answers; the
# newest by timestamp, then order. guard_agy.py has no such path: agy has no AskUserQuestion.
_CHAT_MAX_AGE_S = 30 * 60
_CHAT_MAX_FUTURE_S = 2 * 60
_CHAT_SID = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_SUBAGENT_KEYS = ("agent_id", "agent_type")  # Claude Code hooks docs: set in a subagent (agent_type also with --agent)


def _newest_owner_answer(path: str):
    """(timestamp, ((question, answer), ...)) of the newest real AskUserQuestion answer in transcript 'path',
    or None."""
    import datetime
    tool_names: dict = {}
    multi: dict = {}  # tool_use id -> {question: labels} for each multiSelect question it asked
    best = None
    order = 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"tool_use' not in line and "toolUseResult" not in line:  # cheap test: every line that counts has one
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue  # a torn line
            if not isinstance(obj, dict) or bool(obj.get("isSidechain")):
                continue
            msg = obj.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if not isinstance(content, list):
                continue
            if obj.get("type") == "assistant":
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "tool_use":
                        tid, name = item.get("id"), item.get("name")
                        if isinstance(tid, str) and tid and isinstance(name, str):
                            tool_names[tid] = name
                            if name == "AskUserQuestion":
                                multi[tid] = _multi_select_labels(item.get("input"))
                continue
            if obj.get("type") != "user" or not isinstance(obj.get("timestamp"), str):
                continue
            try:
                ts = datetime.datetime.fromisoformat(obj["timestamp"].replace("Z", "+00:00"))
            except ValueError:
                continue
            ts = ts if ts.tzinfo else ts.replace(tzinfo=datetime.timezone.utc)
            asked = next((item["tool_use_id"] for item in content if isinstance(item, dict)
                          and item.get("type") == "tool_result" and isinstance(item.get("tool_use_id"), str)
                          and tool_names.get(item["tool_use_id"]) == "AskUserQuestion"
                          and not bool(item.get("is_error"))), None)
            if asked is None:
                continue
            result = obj.get("toolUseResult")
            answers = result.get("answers") if isinstance(result, dict) else None
            if (not isinstance(answers, dict) or not answers
                    or not all(isinstance(k, str) and isinstance(v, str) for k, v in answers.items())):
                continue
            order += 1
            if best is None or (ts, order) >= (best[0], best[1]):
                labels = multi.get(asked) or {}
                # An answer that holds two or more labels of a multiSelect question ("Yes, No") is no answer.
                best = (ts, order, tuple((q, "" if _label_count(a, labels.get(q, ())) > 1 else a)
                                         for q, a in answers.items()))
    return None if best is None else (best[0], best[2])


def _multi_select_labels(tool_input) -> dict:
    """{question: (label, ...)} for each multiSelect question in an AskUserQuestion input."""
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    out: dict = {}
    for q in questions if isinstance(questions, list) else []:
        if isinstance(q, dict) and q.get("multiSelect") is True and isinstance(q.get("question"), str):
            options = q.get("options") if isinstance(q.get("options"), list) else []
            out[q["question"]] = tuple(o["label"] for o in options
                                       if isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"])
    return out


def _label_count(answer: str, labels) -> int:
    """How many of 'labels' the comma-joined multiSelect 'answer' holds, each as a whole item."""
    return sum(bool(re.search(r"(?:^|,)\s*" + re.escape(label) + r"\s*(?:,|$)", answer)) for label in labels)


def _owner_switch_approval(data: dict, names) -> bool:
    import datetime
    if not names or _headless() or f"{_ENV_PREFIX}_HEADLESS" in os.environ:
        return False
    if not os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT") != "cli":
        return False
    if any(data.get(key) not in (None, "") for key in _SUBAGENT_KEYS):
        return False
    sid, path = data.get("session_id"), data.get("transcript_path")
    if not (isinstance(sid, str) and _CHAT_SID.match(sid) and isinstance(path, str) and path):
        return False
    full = os.path.realpath(path)
    projects = os.path.realpath(os.path.join(_claude_config_dir(), "projects"))
    if (os.path.normcase(os.path.dirname(os.path.dirname(full))) != os.path.normcase(projects)
            or os.path.basename(full) != f"{sid}.jsonl"):
        return False  # only '<config>/projects/<slug>/<session_id>.jsonl'
    newest = _newest_owner_answer(full)
    if newest is None:
        return False
    ts, pairs = newest
    age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
    if age > _CHAT_MAX_AGE_S or age < -_CHAT_MAX_FUTURE_S:
        return False
    return all(any(name.lower() in q.lower() and re.match(r"yes\b", a.strip(), re.I) and name.lower() in a.lower()
                   for q, a in pairs) for name in names)


def owner_switch_approval(data: dict, names) -> bool:
    """True only when the owner picked a Yes answer, in this interactive main session within the last 30 minutes, and
    for every switch in 'names' both the question and the chosen answer name it ("Yes, set CADDIS_GUARD_MODE"). Any error is False: the check never opens the guard on error."""
    try:
        return _owner_switch_approval(data, names) is True
    except Exception:  # noqa: BLE001 - the switch deny stands
        return False


def _owner_switch_recheck(data: dict, tool_name: str, tool_input, allow: list, root: str,
                          tier: str, reason: str) -> tuple[str, str]:
    """A switch deny, checked again with the switch rules off when the owner approved every switch the call changes.
    Every other rule still runs in that second pass: a call that also does something else that denies still denies."""
    global _switch_rules_off
    try:
        names = switch_change_names(tool_name, tool_input, root)
    except Exception:  # noqa: BLE001 - no names, no approval
        names = None
    if not names or not owner_switch_approval(data, names):
        return tier, reason
    _switch_rules_off = True
    try:
        return decide(tool_name, tool_input, allow, root)
    finally:
        _switch_rules_off = False


_CONTINUED = re.compile(r"[\\`^]\r?\n|\$(?=[\"'])|\^")  # a line continuation, the $ of $'...', a cmd escape


def _protect_apply_texts(command: str) -> list[str]:
    """The lower-case spellings of a command that names `caddis_protect` and its approval flag, with quotes and escapes
    removed. Else []."""
    texts = [t.lower() for t in _hub_spellings(_CONTINUED.sub("", command), True)]
    return texts if any("caddis_protect" in t for t in texts) and any("--owner-approved-in-chat" in t for t in texts) else []


def protect_apply_reason(data: dict, command: str) -> str:
    """The deny reason when `caddis_protect.py apply` runs in a subagent, or in a command that also names a variable the
    approval check reads. Else ''. A script or an alias that hides the call is not read (a known limit)."""
    texts = _protect_apply_texts(command)
    if not texts:
        return ""
    if any(data.get(key) not in (None, "") for key in _SUBAGENT_KEYS):
        return "caddis_protect.py apply runs only in the main session, where the owner clicked Approve; not in a subagent"
    if any(_PROTECT_ENV.search(_HOME_READ.sub("", text)) for text in texts):
        return "caddis_protect.py apply must run with the session's own environment, in a command that changes none of it"
    return ""


def hook_decision(data: dict) -> tuple[str, str]:
    """The tier and reason for one PreToolUse payload. Raises on an internal error; main() decides what then."""
    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {})
    if tool_name == "Monitor":  # its `command` runs in the same shell as Bash
        tool_name = "Bash"
    root = data.get("cwd") or os.getcwd()
    if guard_disabled(root):
        return "allow", ""  # interactive env kill switch: bypass every tier, defer to normal permission handling
    allow = _load_allow(root)
    tier, reason = decide(tool_name, tool_input, allow, root)
    if tier == "deny" and _WHY_SWITCH in reason and not reason.startswith("guard error"):
        tier, reason = _owner_switch_recheck(data, tool_name, tool_input, allow, root, tier, reason)
    if tier != "deny" and tool_name in ("Bash", "PowerShell") and isinstance(tool_input, dict):
        protect = protect_apply_reason(data, str(tool_input.get("command", "")))
        if protect:
            return "deny", protect
        lock_tier, lock = tree_lock_check(str(tool_input.get("command", "")), root)
        if lock_tier == "deny" or (lock_tier == "ask" and tier == "allow"):
            tier, reason = lock_tier, lock
    if tier == "ask" and deny_only(root):
        tier = "allow"  # deny-only: keep catastrophe blocks, never prompt (no plan interruption)
    return tier, reason


def main() -> None:
    _reconfig = getattr(sys.stdout, "reconfigure", None)
    if _reconfig:
        try:
            _reconfig(encoding="utf-8")
        except Exception:
            pass
    # Open ONLY for a payload that is not a JSON object: there is no call to judge, and a crash here would block
    # every call (hooks.json sets onFailure: "block"). JSONDecodeError and UnicodeDecodeError are ValueErrors.
    try:
        data = json.load(sys.stdin)
    except ValueError as exc:
        _note("unparseable payload", exc)
        sys.exit(0)
    if not isinstance(data, dict):
        _note("payload is not an object", TypeError(type(data).__name__))
        sys.exit(0)

    try:
        tier, reason = hook_decision(data)
    except Exception as exc:  # noqa: BLE001 - fail CLOSED for a shell or write call, open for a read
        _note("decision", exc, data.get("cwd"))
        if str(data.get("tool_name") or "") not in _FAIL_CLOSED_TOOLS:  # str(): a list name is unhashable
            sys.exit(0)
        tier, reason = "deny", f"guard error: {type(exc).__name__}: {str(exc)[:120]}"

    if tier in ("deny", "ask"):
        tail = (" Blocked as too dangerous to run automatically — do it by hand if you are certain."
                if tier == "deny" else " Confirm only if this is intended.")
        out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": tier,
                "permissionDecisionReason": f"[caddis guard] {reason}.{tail}",
            }
        }
        print(json.dumps(out))
    sys.exit(0)


if __name__ == "__main__":
    main()
