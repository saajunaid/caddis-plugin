#!/usr/bin/env python3
"""One list of what waits for the owner, from all repos. No AI, and it writes no file.

Repos: the hub registry (~/.caddis/hub) and the repo of the current folder, without temporary folders and worktrees. Sources: open parking-lot files
`*owner-question*` / `*owner-ask*`; open PRs that are ready and green with no auto-merge; runs that wait at
approve_prod; sessions that wait for the owner. It never approves anything.

`--json` prints this (the hub reads it; unknown values are null, readers accept extra keys):
{"schema":1,"generated_at":"<UTC ISO>",
 "items":[{"id":"<stable>","kind":"question|pr|prod|session|gate","repo":"<owner/name or folder name>","title":"",
   "why":"","recommendation":null,"answers":["short option"],"url":null,"since":null,"run_id":null,"head_sha":null,
   "uat":null}],
 "errors":[{"source":"","repo":null,"message":"could not check: ..."}]}
For kind "prod": run_id, head_sha and uat ("passed"|"skipped"|"none") are set.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path += [str(_HERE), str(_HERE.parent / "claude-harness" / "scripts")]  # the second: a source checkout

import caddis_frontmatter  # noqa: E402
import caddis_heartbeat as heartbeat  # noqa: E402
import caddis_hub_collect as hub  # noqa: E402
import no_window  # noqa: E402


def _call(tool: str, *args: str, env: dict | None = None, check: bool = True) -> str:
    """The stdout of a tool. OSError with one line when it cannot be read; with check=False, all it printed."""
    try:
        done = no_window.run([shutil.which(tool) or tool, *args], capture_output=True, encoding="utf-8",
                             errors="replace", timeout=30, env=env)
    except subprocess.TimeoutExpired:
        raise OSError(f"{tool} timed out") from None
    if not check:
        return done.stdout + done.stderr
    if done.returncode:
        raise OSError((done.stderr.strip() or f"{tool} exit {done.returncode}").splitlines()[0])
    return done.stdout


def _hub_json(name: str) -> dict:
    home = Path(os.environ.get("CADDIS_HOME") or Path.home())
    try:
        return json.loads((home / ".caddis" / "hub" / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _root(path: str) -> Path | None:
    """The main checkout of the repo that holds `path`, also from a worktree."""
    top = heartbeat.repo_top(path)
    common = hub.git_common_dir(Path(top)) if top else None
    if common is None:
        return None
    common = common.resolve()
    return common.parent if common.name == ".git" else Path(top)


def _owner_repo(repo: Path, temp: str | None = None) -> bool:
    """A repo of the owner: a folder that is there, not temporary, not a worktree and not made by a test.
    The hub has the same rule (`isOwnerRepo` in cli/src/hub/config.ts)."""
    if any(part.lower() == ".worktrees" or part.lower().startswith("pytest-of-")
           for part in (*repo.parts, *repo.resolve().parts)):
        return False
    root = Path(temp or tempfile.gettempdir()).resolve()
    if root.name.isdigit():  # Windows can give each session its own Temp\\<number>
        root = root.parent
    return repo.is_dir() and not repo.resolve().is_relative_to(root)


def _utc(seconds: float | None = None) -> str:
    moment = datetime.fromtimestamp(time.time() if seconds is None else seconds, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _item(kind: str, repo: str, key, title: str, why: str, **extra) -> dict:
    return {"id": f"{kind}:{repo}:{key}", "kind": kind, "repo": repo, "title": title, "why": why,
            "recommendation": None, "answers": [], "url": None, "since": None, "run_id": None, "head_sha": None,
            "uat": None, **extra}


def _error(source: str, repo: str | None, why) -> dict:
    return {"source": source, "repo": repo, "message": f"could not check: {source}: {why}"}


def _origin(repo: Path) -> tuple[str, str | None]:
    """(origin URL, "owner/name" when it is on GitHub). ("", None) for a repo with no origin."""
    try:
        url = _call("git", "-C", str(repo), "remote", "get-url", "origin").strip()
    except OSError:
        return "", None
    slug = re.search(r"^(?:https?://(?:[^/@]+@)?|ssh://git@|git@)github\.com[/:]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url)
    return url, slug[1] if slug else None


def questions(repo: Path, name: str) -> list[dict]:
    """The numbered items of the open owner-question files. An item that starts "(Answered" is over."""
    found = []
    for path in sorted((repo / ".caddis" / "parking-lot").glob("*.md")):
        if not re.search(r"owner-(question|ask)", path.name):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        meta = caddis_frontmatter.parse(text)
        if str(meta.get("status", "")).lower() in ("done", "closed", "resolved", "promoted"):
            continue
        body = re.split(r"(?m)^## (?:Decided|Answered|Done)\b", re.sub(r"(?ms)^```.*?^```", "", text))[0]
        for number, line in re.findall(r"(?m)^(\d+)\.\s+(.+)$", body):
            title = line.replace("**", "").strip()
            if not title.lower().startswith(("(answered", "~~")):
                key = f"{path.name}:{hashlib.sha256(line.encode()).hexdigest()[:8]}"  # two lists may both have a "1."
                found.append(_item("question", name, key, title[:200],
                                   f"parked in .caddis/parking-lot/{path.name} item {number}",
                                   since=meta.get("found")))
    return found


def _gh(slug: str, *args: str):
    """gh's JSON with the first account that can see the repo: the hub's override or the active one, then the others."""
    accounts = _hub_json("config.json").get("accounts") or {}
    queue, first = [accounts.get(slug) or accounts.get(slug.split("/")[0])], None
    for account in queue:
        try:
            env = {**os.environ, "GH_TOKEN": _call("gh", "auth", "token", "-u", account).strip()} if account else None
            return json.loads(_call("gh", *args, env=env))
        except OSError as exc:
            if first is None:
                first = exc
                # gh exits 1 here when any one account has a bad token, so read what it prints anyway.
                status = _call("gh", "auth", "status", "-h", "github.com", check=False)
                others = re.findall(r"Logged in to github\.com (?:account|as) (\S+)", status)
                queue += [other for other in dict.fromkeys(others) if other not in queue]
    raise first


def pull_requests(slug: str) -> list[dict]:
    prs = _gh(slug, "pr", "list", "-R", slug, "--limit", "50", "--json",
              "number,title,url,isDraft,autoMergeRequest,statusCheckRollup,createdAt,headRefOid,reviewDecision,mergeable")
    green = ("SUCCESS", "NEUTRAL", "SKIPPED")
    return [_item("pr", slug, pr["number"], f"#{pr['number']} {pr['title']}", "ready and green, no auto-merge",
                  answers=["Merge", "Not now"], url=pr["url"], since=pr["createdAt"], head_sha=pr["headRefOid"])
            for pr in prs if not pr["isDraft"] and not pr["autoMergeRequest"] and pr["statusCheckRollup"]
            and pr.get("reviewDecision") != "CHANGES_REQUESTED" and pr.get("mergeable") != "CONFLICTING"
            and all((c.get("conclusion") or c.get("state")) in green for c in pr["statusCheckRollup"])]


def prod_runs(slug: str) -> list[dict]:
    """Runs that wait at approve_prod. "why" says what is wrong when a run is not clean to approve."""
    found = []
    for run in _gh(slug, "run", "list", "-R", slug, "--status", "waiting", "--json",
                   "databaseId,url,displayTitle,headBranch,headSha,createdAt,workflowDatabaseId"):
        jobs = _gh(slug, "run", "view", str(run["databaseId"]), "-R", slug, "--json", "jobs")["jobs"]
        gate = [j for j in jobs if j["name"].endswith("approve_prod") and j["status"] == "waiting"]
        if not gate:
            continue
        wrong = [f"job {j['name']} is {j['conclusion'] or j['status']}" for j in jobs
                 if j not in gate and j["conclusion"] not in ("success", "skipped", "neutral")]
        newest = _gh(slug, "run", "list", "-R", slug, "--branch", "main", "--workflow",
                     str(run["workflowDatabaseId"]), "--limit", "1", "--json", "databaseId")
        if run["headBranch"] != "main" or [n["databaseId"] for n in newest] != [run["databaseId"]]:
            wrong.append("it is not the newest run on main")
        uat = next((j["conclusion"] for j in jobs if j["name"].endswith("deploy_uat")), None)
        why = "; ".join(wrong) or "waits only at approve_prod, newest run on main, earlier jobs green"
        found.append(_item(
            "prod", slug, run["databaseId"], run["displayTitle"],
            f"UAT was skipped; {why}" if uat == "skipped" else why, answers=[] if wrong else ["Approve", "Not now"], url=run["url"], since=run["createdAt"],
            run_id=run["databaseId"], head_sha=run["headSha"],
            uat={"success": "passed", "skipped": "skipped"}.get(uat, "none")))
    return found


def sessions() -> tuple[list[dict], list[dict]]:
    """Waiting sessions: `claude agents` for Claude, the hub's status files for the others (same rules as the hub)."""
    found, errors = [], []

    def add(sid, name, cwd, why, since=None):
        root = _root(cwd) if cwd else None
        if cwd and not _owner_repo(root or Path(cwd)):  # no root: no git repo, or a folder that is gone
            return
        repo = (_origin(root)[1] or root.name) if root else "-"
        found.append(_item("session", repo, sid, str(name or sid), why, since=since))

    try:
        for s in json.loads(_call("claude", "agents", "--json")):
            why = str(s.get("waitingFor") or "")
            if s.get("status") == "waiting" and (why in ("permission prompt", "input needed") or "question" in why.lower()):
                add(s.get("sessionId"), s.get("name"), s.get("cwd"), why)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        errors.append(_error("Claude sessions", None, exc))
    for path in sorted(heartbeat.sessions_dir().glob("*.json")):
        try:
            s = json.loads(path.read_text(encoding="utf-8"))
            if s.get("harness") == "claude" or s.get("status") != "waiting":
                continue
            age, pid = time.time() - float(s.get("last_seen") or 0), s.get("pid")
            # The hub's rules: gone after a day, or when its process is; with no pid, after 10 quiet minutes.
            if age >= heartbeat.NO_PID_STALE_AFTER_S or not (heartbeat.pid_alive(pid) if pid else age < 600):
                continue
            since = s.get("status_since")  # caddis_heartbeat writes only reasons that are for the owner
            add(s.get("session_id"), s.get("name"), s.get("cwd"), s.get("waiting_for") or "input needed",
                _utc(since) if since else None)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            errors.append(_error(f"session file {path.name}", None, exc))
    return found, errors


def _repo_items(repo: Path) -> tuple[list[dict], list[dict]]:
    url, slug = _origin(repo)
    name, items, errors = slug or repo.name, [], []
    sources = [("parked questions", lambda: questions(repo, name))]
    if slug:
        sources += [("PRs", lambda: pull_requests(slug)), ("PROD runs", lambda: prod_runs(slug))]
    elif url:
        errors.append(_error("PRs and runs", name, "origin is not on GitHub"))
    for source, read in sources:
        try:
            items += read()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            errors.append(_error(source, name, exc))
    return items, errors


def collect() -> dict:
    """The contract object of the module docstring. PROD first."""
    roots, hidden, errors, items = [os.getcwd()], set(), [], []
    try:
        roots = [r["path"] for r in _hub_json("repos.json").get("repos", [])] + roots  # first: config may be broken
        config = _hub_json("config.json")
        hidden = {_root(str(p)) for p in config.get("hidden") or []}
        roots += config.get("pinned") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(_error("the hub repo list", None, exc))
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(sessions)]
        jobs += [pool.submit(_repo_items, r) for r in dict.fromkeys(map(_root, map(str, roots)))
                 if r and r not in hidden and _owner_repo(r)]
        for job in jobs:
            more, failed = job.result()
            items += more
            errors += failed
    items.sort(key=lambda i: ("prod", "session", "pr", "question").index(i["kind"]))
    return {"schema": 1, "generated_at": _utc(),
            "items": items, "errors": errors}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    data = collect()
    if "--json" in sys.argv[1:]:
        print(json.dumps(data, ensure_ascii=False))
        sys.exit(0)
    print(f"Waits for you: {len(data['items'])}")
    for number, item in enumerate(data["items"], 1):
        print(f"{number}. [{item['kind']}] {item['repo']}: {item['title']}  ({item['why']})  {item['url'] or ''}".rstrip())
    for error in data["errors"]:
        print(error["message"])
