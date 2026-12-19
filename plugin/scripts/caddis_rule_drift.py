#!/usr/bin/env python3
"""caddis_rule_drift.py: compare the live GitHub rules with the JSON copy in git, and mail the owner on a difference.

Plan: .caddis/plans/setup-simplification.md, task 3.6 (b) (decision 14, fix 3). No LLM. A scheduled task runs it once a
day on the owner's machine with the OWNER's gh login. The limited agent token cannot read rulesets (403), so the
check never uses it: it drops GH_TOKEN and GITHUB_TOKEN from the environment it inherits, and sets GH_TOKEN only from
`gh auth token -u <login>` when --gh-user is given (else the active gh login is used).

What it reads (GET only):
  repos/<o>/<r>/rulesets?includes_parents=false, then each ruleset by id (the full body)
  orgs/<org>/rulesets, then each ruleset by id
  repos/<o>/<r>/environments (protection rules and deployment branch policy), and for an environment with custom
  branch policies, repos/<o>/<r>/environments/<name>/deployment-branch-policies

The copy: one file per scope in the --copy / --out folder (in the caddis repo: .github/rulesets/):
  <repo-name>.rulesets.json, org-<org>.rulesets.json, <repo-name>.environments.json
Volatile and viewer-dependent fields are dropped (created_at, updated_at, node_id, _links, url, html_url,
current_user_can_bypass, total_count). Keys are sorted, rulesets by id, environments by name; 2-space JSON, LF, a
trailing newline.

Commands:
  snapshot --repo <o/r> [--org <o>] --out <dir> [--gh-user <login>]
  check --repo <o/r> [--org <o>] --copy <dir> [--copy-ref <ref>] [--gh-user <login>] [--to <address>] [--no-mail]
        [--log-file <path>]
  install-task --repo <o/r> [--org <o>] --copy <dir> [--copy-ref <ref>] --to <address> --gh-user <login> [--at HH:MM]
        [--dry-run]

--copy-ref <ref> reads the copy from GitHub at that branch or tag (contents API), and --copy is then the path inside
the repo (.github/rulesets). Use it for the daily task: a local checkout can be stale or on another branch, and a
stale copy sends a false alarm.

--org defaults to the repo owner. The mail recipient is --to, else CADDIS_OWNER_EMAIL. Mail goes through the
send-email skill script (send_email.py; settings in ~/.caddis/email.toml). CADDIS_SEND_EMAIL_SCRIPT overrides its path.

Output and exit codes (the caddis scale, caddis_exit.py):
  0  RULE-DRIFT: none (no mail)
  1  RULE-DRIFT: <n> difference(s), then the list and a unified diff; the owner gets a mail with the diff attached
  3  RULE-DRIFT-ERROR: <reason>. The check could not run (gh, parse, copy or mail error), or the drift mail failed.
     The script tries to mail "rule-drift check could not run". It never passes silently.
  4  bad usage

Standard library only. Every gh call goes through one runner seam; mail goes through one sender seam.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

try:
    import caddis_exit
    import no_window
except ModuleNotFoundError as exc:
    if exc.name not in ("caddis_exit", "no_window"):
        raise
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "claude-harness" / "scripts"))
    import caddis_exit
    import no_window

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
Sender = Callable[[str, str, str, dict], None]

VOLATILE = frozenset({"created_at", "updated_at", "node_id", "_links", "url", "html_url",
                      "current_user_can_bypass", "total_count"})
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
GH_TIMEOUT_S = 120.0
MAIL_TIMEOUT_S = 180.0
TASK_NAME = "caddis-rule-drift"
SCRIPT_NAME = "caddis_rule_drift.py"

# A name segment starts with a letter or digit: no "-" (read as a flag) and no "." or ".." (a path step).
_SEGMENT = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_REPO_RE = re.compile(rf"^{_SEGMENT}/{_SEGMENT}$")
_NAME_RE = re.compile(rf"^{_SEGMENT}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}$")
_AT_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# --copy-ref: a branch or tag name; --copy is then a path inside the repo (no "..", no leading "/").
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_REPO_PATH_RE = re.compile(r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")


class DriftError(Exception):
    """The check could not run: a gh, parse or copy error. The message never holds a token."""


class MailError(Exception):
    """The mail could not be sent."""


class UsageError(Exception):
    """A bad flag value."""


# ---------------------------------------------------------------- seams

def run(argv: Sequence[str], env: dict | None = None) -> "subprocess.CompletedProcess[str]":
    """The one subprocess seam: no console window, captured text output, a time limit."""
    is_gh = bool(argv) and argv[0] == "gh"
    try:
        return no_window.run(list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=GH_TIMEOUT_S if is_gh else MAIL_TIMEOUT_S, env=env)
    except FileNotFoundError as exc:
        raise DriftError(f"{argv[0]} not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise DriftError(f"{argv[0]} {' '.join(argv[1:3])} timed out") from exc
    except OSError as exc:
        raise DriftError(f"{argv[0]} could not start: {type(exc).__name__}") from exc


def find_send_email_script() -> Path | None:
    """send_email.py of the send-email skill: CADDIS_SEND_EMAIL_SCRIPT, else the plugin bundle layout
    (<install>/scripts/ next to <install>/skills/send-email/), else the source tree (.github/skills/devops/)."""
    override = os.environ.get("CADDIS_SEND_EMAIL_SCRIPT")
    if override:
        return Path(override)
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "skills" / "send-email" / "scripts" / "send_email.py",
                      here.parent / ".github" / "skills" / "devops" / "send-email" / "scripts" / "send_email.py"):
        if candidate.is_file():
            return candidate
    return None


def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:300]
    return ""


def send_mail(to: str, subject: str, body_md: str, attachments: dict, runner: Runner | None = None) -> None:
    """The default sender: run send_email.py with a Markdown body and text attachments. Raises MailError."""
    script = find_send_email_script()
    if script is None:
        raise MailError("send_email.py not found (send-email skill not installed; set CADDIS_SEND_EMAIL_SCRIPT)")
    runner = runner or run
    with tempfile.TemporaryDirectory(prefix="rule-drift-mail-") as tmp:
        body = Path(tmp) / "rule-drift.md"
        body.write_text(body_md, encoding="utf-8", newline="\n")
        argv = [sys.executable, "-I", str(script), "--to", to, "--subject", subject, "--body-file", str(body)]
        for name, text in attachments.items():
            path = Path(tmp) / name
            path.write_text(text, encoding="utf-8", newline="\n")
            argv += ["--attach", str(path)]
        try:
            proc = runner(argv)
        except DriftError as exc:
            raise MailError(str(exc)) from exc
    if proc.returncode != 0:
        raise MailError(f"send_email.py exit {proc.returncode}: {_first_line(proc.stderr) or _first_line(proc.stdout)}")


# ---------------------------------------------------------------- gh

class GH:
    """gh api reads through the runner seam, as the chosen login."""

    def __init__(self, runner: Runner, gh_user: str | None):
        self.runner = runner
        self.env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
        self.env["GH_PROMPT_DISABLED"] = "1"
        if gh_user:
            proc = self.runner(["gh", "auth", "token", "-u", gh_user], env=self.env)
            token = (proc.stdout or "").strip()
            if proc.returncode != 0 or not token:
                raise DriftError(f"gh auth token -u {gh_user} failed: {_first_line(proc.stderr) or 'no token'}")
            self.env["GH_TOKEN"] = token

    def get(self, path: str, paginate: bool = False):
        argv = ["gh", "api", "-H", "Accept: application/vnd.github+json", path]
        if paginate:
            argv += ["--paginate", "--slurp"]
        proc = self.runner(argv, env=self.env)
        if proc.returncode != 0:
            raise DriftError(f"gh api {path} failed: {_first_line(proc.stderr) or _first_line(proc.stdout)}")
        try:
            return json.loads(proc.stdout)
        except ValueError as exc:
            raise DriftError(f"gh api {path} returned invalid JSON") from exc

    def raw(self, path: str) -> str:
        """A file body from the contents API (raw media type)."""
        proc = self.runner(["gh", "api", "-H", "Accept: application/vnd.github.raw", path], env=self.env)
        if proc.returncode != 0:
            raise DriftError(f"gh api {path} failed: {_first_line(proc.stderr) or _first_line(proc.stdout)}")
        return proc.stdout or ""

    def pages(self, path: str) -> list:
        data = self.get(path, paginate=True)
        if not isinstance(data, list):
            raise DriftError(f"gh api {path} --slurp did not return a list of pages")
        return data


def _items(pages: list, key: str | None, path: str) -> list[dict]:
    out: list[dict] = []
    for page in pages:
        items = page if key is None else (page.get(key) if isinstance(page, dict) else None)
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise DriftError(f"gh api {path}: unexpected page shape")
        out.extend(items)
    return out


def _rulesets(gh: GH, list_path: str, item_prefix: str) -> list[dict]:
    full = []
    for summary in _items(gh.pages(list_path), None, list_path):
        rid = summary.get("id")
        if not isinstance(rid, int) or isinstance(rid, bool):
            raise DriftError(f"gh api {list_path}: a ruleset has no integer id")
        body = gh.get(f"{item_prefix}/{rid}")
        if not isinstance(body, dict) or body.get("id") != rid:
            raise DriftError(f"gh api {item_prefix}/{rid}: unexpected body")
        full.append(body)
    return full


def _environments(gh: GH, repo: str) -> list[dict]:
    path = f"repos/{repo}/environments"
    envs = _items(gh.pages(path), "environments", path)
    for env in envs:
        name = env.get("name")
        if not isinstance(name, str) or not name:
            raise DriftError(f"gh api {path}: an environment has no name")
        if (env.get("deployment_branch_policy") or {}).get("custom_branch_policies"):
            pol_path = f"repos/{repo}/environments/{urllib.parse.quote(name, safe='')}/deployment-branch-policies"
            env["deployment_branch_policies"] = _items(gh.pages(pol_path), "branch_policies", pol_path)
    return envs


def file_names(repo: str, org: str) -> dict[str, str]:
    name = repo.split("/", 1)[1]
    return {"repo": f"{name}.rulesets.json", "org": f"org-{org}.rulesets.json", "env": f"{name}.environments.json"}


def kind_of(file_name: str) -> str:
    """The list a copy file holds: "environments" for <repo>.environments.json, else "rulesets"."""
    return "environments" if file_name.endswith(".environments.json") else "rulesets"


def validate_doc(doc, kind: str, where: str) -> dict:
    """Check the shape before normalise() or compare() touch it. Raises DriftError on any mismatch.

    A document is an object with a string "scope" and a list under `kind` (and no list of the other kind). Each item
    is an object; a ruleset has a unique integer "id", an environment a unique non-empty string "name"."""
    if not isinstance(doc, dict):
        raise DriftError(f"{where}: not a JSON object")
    if not isinstance(doc.get("scope"), str):
        raise DriftError(f"{where}: no string 'scope'")
    other = "rulesets" if kind == "environments" else "environments"
    if other in doc:
        raise DriftError(f"{where}: holds '{other}', expected '{kind}'")
    items = doc.get(kind)
    if not isinstance(items, list):
        raise DriftError(f"{where}: '{kind}' is not a list")
    key = "id" if kind == "rulesets" else "name"
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            raise DriftError(f"{where}: an item of '{kind}' is not an object")
        value = item.get(key)
        ok = (isinstance(value, int) and not isinstance(value, bool)) if key == "id"             else (isinstance(value, str) and bool(value))
        if not ok:
            raise DriftError(f"{where}: an item of '{kind}' has a bad '{key}'")
        if value in seen:
            raise DriftError(f"{where}: '{kind}' holds {key} {value!r} twice")
        seen.add(value)
    return doc


def fetch_live(gh: GH, repo: str, org: str) -> dict[str, dict]:
    """The live rules as {file name: normalised document}."""
    names = file_names(repo, org)
    docs = {
        names["repo"]: {"scope": f"repo {repo}",
                        "rulesets": _rulesets(gh, f"repos/{repo}/rulesets?includes_parents=false",
                                              f"repos/{repo}/rulesets")},
        names["org"]: {"scope": f"org {org}", "rulesets": _rulesets(gh, f"orgs/{org}/rulesets", f"orgs/{org}/rulesets")},
        names["env"]: {"scope": f"repo {repo}", "environments": _environments(gh, repo)},
    }
    return {k: normalise(validate_doc(v, kind_of(k), f"live {k}")) for k, v in docs.items()}


# ---------------------------------------------------------------- normalise and compare

def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def normalise(doc: dict) -> dict:
    doc = _strip(doc)
    if isinstance(doc.get("rulesets"), list):
        doc["rulesets"] = sorted(doc["rulesets"], key=lambda r: (r.get("id") or 0))
    if isinstance(doc.get("environments"), list):
        doc["environments"] = sorted(doc["environments"], key=lambda e: str(e.get("name")))
        for env in doc["environments"]:
            if isinstance(env.get("deployment_branch_policies"), list):
                env["deployment_branch_policies"] = sorted(
                    env["deployment_branch_policies"], key=lambda p: (str(p.get("type")), str(p.get("name"))))
    return doc


def render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def write_copy(out_dir: Path, docs: dict[str, dict]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, doc in sorted(docs.items()):
        path = out_dir / name
        path.write_bytes(render(doc).encode("utf-8"))
        written.append(path)
    return written


def read_copy(copy_dir: Path, names: Sequence[str]) -> dict[str, dict]:
    docs = {}
    for name in names:
        path = copy_dir / name
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise DriftError(f"copy file missing: {path} (run snapshot)") from exc
        except (OSError, ValueError) as exc:
            raise DriftError(f"copy file unreadable: {path}: {type(exc).__name__}") from exc
        docs[name] = normalise(validate_doc(raw, kind_of(name), f"copy file {path}"))
    return docs


def read_copy_at_ref(gh: GH, repo: str, copy_dir: str, ref: str, names: Sequence[str]) -> dict[str, dict]:
    """The copy as it is on GitHub at <ref>, so a stale local checkout cannot raise a false alarm."""
    docs = {}
    for name in names:
        rel = f"{copy_dir}/{name}"
        where = f"{repo}@{ref}:{rel}"
        text = gh.raw(f"repos/{repo}/contents/{urllib.parse.quote(rel)}?ref={urllib.parse.quote(ref, safe='')}")
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise DriftError(f"copy file unreadable: {where}: {type(exc).__name__}") from exc
        docs[name] = normalise(validate_doc(raw, kind_of(name), f"copy file {where}"))
    return docs


def _label(kind: str, item: dict, scope: str) -> str:
    if kind == "rulesets":
        return f"ruleset {item.get('id')} {json.dumps(item.get('name'))} ({scope})"
    return f"environment {json.dumps(item.get('name'))} ({scope})"


def compare(copy_docs: dict[str, dict], live_docs: dict[str, dict]) -> tuple[list[str], str]:
    """(summary lines, unified diff). No summary lines means no drift."""
    summary: list[str] = []
    diff: list[str] = []
    for name in sorted(live_docs):
        old, new = copy_docs[name], live_docs[name]
        old_text, new_text = render(old), render(new)
        if old_text == new_text:
            continue
        found = len(summary)
        diff.extend(difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
                                         fromfile=f"copy/{name}", tofile=f"live/{name}"))
        kind = "rulesets" if "rulesets" in new else "environments"
        key = "id" if kind == "rulesets" else "name"
        scope = str(new.get("scope") or name)
        before = {i.get(key): i for i in old.get(kind) or [] if isinstance(i, dict)}
        after = {i.get(key): i for i in new.get(kind) or [] if isinstance(i, dict)}
        for k in sorted(set(before) | set(after), key=str):
            if k not in before:
                summary.append(f"added: {_label(kind, after[k], scope)}")
            elif k not in after:
                summary.append(f"removed: {_label(kind, before[k], scope)}")
            elif render(before[k]) != render(after[k]):
                summary.append(f"changed: {_label(kind, after[k], scope)}")
        rest_old = {k: v for k, v in old.items() if k != kind}
        rest_new = {k: v for k, v in new.items() if k != kind}
        if render(rest_old) != render(rest_new):
            summary.append(f"changed: {name} (outside the {kind} list)")
        if len(summary) == found:  # the text differs, so never report no drift (bad shape, duplicates, nulls)
            summary.append(f"changed: {name}")
    return summary, "".join(diff)


# ---------------------------------------------------------------- output, mail

class Out:
    """Print each line; append status lines to the log file when one is given."""

    def __init__(self, log_file: str | None):
        self.log_file = Path(log_file).expanduser() if log_file else None

    def say(self, text: str) -> None:
        try:
            print(text, flush=True)
        except (OSError, ValueError, AttributeError):
            pass  # pythonw: no stdout

    def status(self, line: str) -> None:
        self.say(line)
        if self.log_file:
            try:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                with self.log_file.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(f"[{stamp}] {line}\n")
            except OSError:
                self.say(f"RULE-DRIFT-ERROR: could not write the log file {self.log_file}")


def _recipient(flag: str | None) -> str:
    to = (flag or os.environ.get("CADDIS_OWNER_EMAIL", "")).strip()
    if not to:
        raise MailError("no mail recipient: pass --to or set CADDIS_OWNER_EMAIL")
    if not _EMAIL_RE.fullmatch(to):
        raise MailError("the mail recipient is not a valid address (check --to or CADDIS_OWNER_EMAIL)")
    return to


def _copy_label(a) -> str:
    return f"{a.repo}@{a.copy_ref}:{a.copy}" if getattr(a, "copy_ref", None) else a.copy


def _check_command(a) -> str:
    user = f" --gh-user {a.gh_user}" if a.gh_user else ""
    ref = f" --copy-ref {a.copy_ref}" if getattr(a, "copy_ref", None) else ""
    return f"python {SCRIPT_NAME} check --repo {a.repo} --org {a.org} --copy \"{a.copy}\"{ref}{user} --no-mail"


def drift_mail(a, summary: list[str]) -> tuple[str, str]:
    subject = f"caddis-rule-drift {a.repo}: {len(summary)} difference(s) in the GitHub rules"
    lines = [
        "Hi,", "",
        f"The daily rule-drift check found {len(summary)} difference(s) between the live GitHub rules and the copy in git.",
        "", f"- Repo: `{a.repo}`, org: `{a.org}`",
        f"- Copy: `{_copy_label(a)}`", "", "**Differences:**", "",
    ]
    lines += [f"- {s}" for s in summary]
    lines += ["", "The full diff is attached.", "",
              "If the change was planned, update the copy in the same PR with the snapshot command. "
              "If it was not planned, find who changed the rule and change it back.", ""]
    return subject, "\n".join(lines)


def error_mail(a, reason: str) -> tuple[str, str]:
    subject = f"caddis-rule-drift {a.repo}: rule-drift check could not run"
    body = "\n".join([
        "Hi,", "", f"The rule-drift check for `{a.repo}` could not run. The rules were not checked.", "",
        f"- Reason: {reason}", "", "Run the check by hand to see the full error:", "",
        f"- `{_check_command(a)}`", "",
    ])
    return subject, body


# ---------------------------------------------------------------- commands

def _validate(a) -> None:
    if not _REPO_RE.fullmatch(a.repo or ""):
        raise UsageError(f"--repo must be <owner>/<name>: {a.repo!r}")
    a.org = a.org or a.repo.split("/", 1)[0]
    if not _NAME_RE.fullmatch(a.org):
        raise UsageError(f"bad --org: {a.org!r}")
    if getattr(a, "gh_user", None) and not _LOGIN_RE.fullmatch(a.gh_user):
        raise UsageError(f"bad --gh-user: {a.gh_user!r}")
    if getattr(a, "to", None) and not _EMAIL_RE.fullmatch(a.to):
        raise UsageError(f"bad --to: {a.to!r}")
    if getattr(a, "copy_ref", None):
        if not _REF_RE.fullmatch(a.copy_ref) or ".." in a.copy_ref:
            raise UsageError(f"bad --copy-ref: {a.copy_ref!r}")
        a.copy = (a.copy or "").strip("/")
        if not _REPO_PATH_RE.fullmatch(a.copy) or ".." in a.copy.split("/"):
            raise UsageError(f"with --copy-ref, --copy is a path inside the repo, like .github/rulesets: {a.copy!r}")


def cmd_snapshot(a, runner: Runner) -> int:
    out = Out(None)
    try:
        docs = fetch_live(GH(runner, a.gh_user), a.repo, a.org)
    except DriftError as exc:
        out.status(f"RULE-DRIFT-ERROR: {exc}")
        return caddis_exit.NOT_RUN
    for path in write_copy(Path(a.out), docs):
        out.say(f"wrote {path.as_posix()}")
    return caddis_exit.CLEAN


def _could_not_run(a, out: Out, sender: Sender, reason: str) -> int:
    out.status(f"RULE-DRIFT-ERROR: {reason}")
    if not a.no_mail:
        try:
            subject, body = error_mail(a, reason)
            sender(_recipient(a.to), subject, body, {})
        except MailError as exc:
            out.status(f"RULE-DRIFT-ERROR: the error mail failed too: {exc}")
    return caddis_exit.NOT_RUN


def cmd_check(a, runner: Runner, sender: Sender) -> int:
    out = Out(a.log_file)
    try:
        gh = GH(runner, a.gh_user)
        live = fetch_live(gh, a.repo, a.org)
        if a.copy_ref:
            copy_docs = read_copy_at_ref(gh, a.repo, a.copy, a.copy_ref, list(live))
        else:
            copy_docs = read_copy(Path(a.copy), list(live))
    except DriftError as exc:
        return _could_not_run(a, out, sender, str(exc))
    summary, diff = compare(copy_docs, live)
    if not summary:
        out.status("RULE-DRIFT: none")
        return caddis_exit.CLEAN
    out.status(f"RULE-DRIFT: {len(summary)} difference(s)")
    for line in summary:
        out.say(f"  {line}")
    out.say(diff.rstrip("\n"))
    if a.no_mail:
        return caddis_exit.BLOCKED
    try:
        subject, body = drift_mail(a, summary)
        sender(_recipient(a.to), subject, body, {f"rule-drift-{a.repo.split('/', 1)[1]}.diff.txt": diff})
    except MailError as exc:
        out.status(f"RULE-DRIFT-ERROR: drift found but the mail failed: {exc}")
        return caddis_exit.NOT_RUN
    out.say("mail sent")
    return caddis_exit.BLOCKED


# ---------------------------------------------------------------- scheduled task (pattern: caddis_local_sync.py)

@dataclass(frozen=True)
class TaskSpec:
    name: str
    execute: str
    arguments: str
    at: str
    hidden: bool
    log_file: str
    description: str


def _home(home: Path | None) -> Path:
    return Path(home) if home else Path(os.environ.get("CADDIS_HOME") or Path.home())


def resolve_no_window_python(python_exe: Path | str | None = None) -> Path:
    """Prefer pythonw.exe next to python.exe, so Task Scheduler never shows a console window."""
    exe = Path(python_exe) if python_exe is not None else Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return exe
    pyw = exe.with_name("pythonw.exe")
    return pyw if pyw.is_file() else exe


def build_task_spec(*, repo: str, org: str, copy_dir: Path | str, to: str, gh_user: str, at: str = "07:00",
                    log_file: Path | str | None = None, task_name: str = TASK_NAME,
                    python_exe: Path | str | None = None, home: Path | None = None,
                    copy_ref: str | None = None) -> TaskSpec:
    """The daily task: pythonw runs the stable launcher, which runs this script from the installed plugin."""
    if not _AT_RE.fullmatch(at or ""):
        raise UsageError(f"--at must be HH:MM (24 h): {at!r}")
    if not _NAME_RE.fullmatch(task_name):
        raise UsageError(f"bad --task-name: {task_name!r}")
    # With copy_ref the copy is a path inside the repo on GitHub, not a local folder.
    copy_p = str(copy_dir) if copy_ref else Path(copy_dir).expanduser().resolve().as_posix()
    log_p = (Path(log_file).expanduser().resolve() if log_file
             else _home(home) / ".caddis" / "logs" / "rule-drift.log").as_posix()
    launcher = (_home(home) / ".caddis" / "bin" / "caddis_run.py").as_posix()
    for value in (copy_p, log_p, launcher):
        if '"' in value:
            raise UsageError(f"a path holds a double quote: {value!r}")
    args = " ".join([f'"{launcher}"', SCRIPT_NAME, "check", "--repo", repo, "--org", org, "--copy", f'"{copy_p}"',
                     *(["--copy-ref", copy_ref] if copy_ref else []), "--gh-user", gh_user, "--to", to, "--log-file", f'"{log_p}"'])
    return TaskSpec(name=task_name, execute=str(resolve_no_window_python(python_exe)), arguments=args, at=at,
                    hidden=True, log_file=log_p, description=f"caddis rule-drift check for {repo}, daily at {at}")


def _ps_quote(text: str) -> str:
    for ch in ("'", "‘", "’", "‚", "‛"):
        text = text.replace(ch, ch + ch)
    return "'" + text + "'"


def render_register_ps(spec: TaskSpec) -> str:
    hidden = " -Hidden" if spec.hidden else ""
    return (
        f"$action = New-ScheduledTaskAction -Execute {_ps_quote(spec.execute)} -Argument {_ps_quote(spec.arguments)}; "
        f"$trigger = New-ScheduledTaskTrigger -Daily -At {_ps_quote(spec.at)}; "
        f"$settings = New-ScheduledTaskSettingsSet{hidden} -MultipleInstances IgnoreNew -StartWhenAvailable "
        f"-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30); "
        f"Register-ScheduledTask -TaskName {_ps_quote(spec.name)} -Action $action -Trigger $trigger "
        f"-Settings $settings -Description {_ps_quote(spec.description)} -Force | Out-Null"
    )


def _run_powershell(script: str, timeout: float = 30.0) -> "subprocess.CompletedProcess[str]":
    if os.name != "nt":
        raise UsageError("install-task works on Windows only")
    try:
        return no_window.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"powershell timed out after {timeout:g} s") from exc


def cmd_install_task(a) -> int:
    if not a.to or not _EMAIL_RE.fullmatch(a.to):
        raise UsageError("install-task needs --to <owner address>")
    if not a.gh_user:
        raise UsageError("install-task needs --gh-user <owner login> (never the limited agent token)")
    spec = build_task_spec(repo=a.repo, org=a.org, copy_dir=a.copy, to=a.to, gh_user=a.gh_user, at=a.at,
                           log_file=a.log_file, task_name=a.task_name, python_exe=a.python, copy_ref=a.copy_ref)
    script = render_register_ps(spec)
    if a.dry_run:
        print(f"WOULD_INSTALL {spec.name}: daily at {spec.at} -> {spec.log_file}")
        print(f"execute: {spec.execute}")
        print(f"arguments: {spec.arguments}")
        print(f"powershell: {script}")
        return caddis_exit.CLEAN
    proc = _run_powershell(script)
    if proc.returncode != 0:
        print(f"RULE-DRIFT-ERROR: Register-ScheduledTask failed: {_first_line(proc.stderr or proc.stdout)}")
        return caddis_exit.NOT_RUN
    print(f"INSTALLED {spec.name}: daily at {spec.at} -> {spec.log_file}")
    return caddis_exit.CLEAN


# ---------------------------------------------------------------- cli

class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # bad usage is 4 on the caddis scale, not argparse's 2
        self.print_usage(sys.stderr)
        self.exit(caddis_exit.ERROR, f"{self.prog}: error: {message}\n")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    common = _Parser(add_help=False)
    common.add_argument("--repo", required=True, help="<owner>/<name>")
    common.add_argument("--org", help="org whose rulesets are checked (default: the repo owner)")
    common.add_argument("--gh-user", help="gh login to read with (gh auth token -u); default: the active login")
    ap = _Parser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("snapshot", parents=[common], help="write the normalised copy of the live rules")
    p.add_argument("--out", required=True)
    p = sub.add_parser("check", parents=[common], help="compare the live rules with the copy")
    p.add_argument("--copy", required=True, help="the copy folder; with --copy-ref, its path inside the repo")
    p.add_argument("--copy-ref", help="read the copy from GitHub at this branch or tag (e.g. main), not from disk")
    p.add_argument("--to", help="mail recipient (default: CADDIS_OWNER_EMAIL)")
    p.add_argument("--no-mail", action="store_true", help="print only; never send a mail")
    p.add_argument("--log-file", help="append the status line to this file")
    p = sub.add_parser("install-task", parents=[common], help="register the daily Windows scheduled task")
    p.add_argument("--copy", required=True, help="the copy folder; with --copy-ref, its path inside the repo")
    p.add_argument("--copy-ref", help="the task reads the copy from GitHub at this branch or tag (e.g. main)")
    p.add_argument("--to")
    p.add_argument("--at", default="07:00", help="daily start time HH:MM (default 07:00)")
    p.add_argument("--log-file", help="default ~/.caddis/logs/rule-drift.log")
    p.add_argument("--task-name", default=TASK_NAME)
    p.add_argument("--python", help="python.exe to use (pythonw.exe next to it is preferred)")
    p.add_argument("--dry-run", action="store_true", help="print the task and the command; register nothing")
    return ap.parse_args(argv)


def main(argv: Sequence[str] | None = None, runner: Runner | None = None, sender: Sender | None = None) -> int:
    a = parse_args(argv)
    runner = runner or run
    if sender is None:
        def sender(to, subject, body, attachments):
            send_mail(to, subject, body, attachments, runner=runner)
    try:
        _validate(a)
        if a.cmd == "snapshot":
            return cmd_snapshot(a, runner)
        if a.cmd == "check":
            return cmd_check(a, runner, sender)
        return cmd_install_task(a)
    except UsageError as exc:
        print(f"{SCRIPT_NAME}: {exc}", file=sys.stderr)
        return caddis_exit.ERROR
    except OSError as exc:
        print(f"RULE-DRIFT-ERROR: {type(exc).__name__}: {exc}")
        return caddis_exit.NOT_RUN


if __name__ == "__main__":
    sys.exit(main())
