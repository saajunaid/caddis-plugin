#!/usr/bin/env python3
"""Decide whether a push to `main` can skip heavy CI jobs, and record passed PR trees.

Used by `.github/workflows/ci.yml`:
    python3 .github/tools/ci_same_tree.py decide --before "$BEFORE" --sha "$GITHUB_SHA"
    python3 .github/tools/ci_same_tree.py marker --python ... --flow-studio ... --docs-only ... --tree ... --out ...
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

WORKFLOW_PATH = ".github/workflows/ci.yml"
BUMP_FILES = frozenset({
    "cli/package.json",
    "cli/package-lock.json",
    ".github/runtime-targets.json",
})

# The issue that the daily-run-alert job in ci.yml opens. While it is open, main never skips: every push runs in full.
ALERT_ISSUE_TITLE = "main daily full CI run failed"
ALERT_ISSUES_PATH = "issues?state=open&per_page=100"

_TREE_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
_DIGITS_RE = re.compile(r"[0-9]+", re.ASCII)
_VERSION_LINE_RE = re.compile(
    r' *"version": "(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
    r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?",?',
    re.ASCII,
)
_REQUIRED_SUCCESS_JOBS = (
    "python-core",
    "test",
    "test-split-check",
    "cli",
    "cli-mirror",
)


def is_version_line(line: str) -> bool:
    """True only for a JSON `"version": "<semver>"` line with optional leading spaces and trailing comma."""
    if not isinstance(line, str):
        return False
    return _VERSION_LINE_RE.fullmatch(line) is not None


def is_version_bump(files: list[str], diff_text: str) -> bool:
    """True when `files` are all in `BUMP_FILES` and `git diff -U0` changes only balanced version lines."""
    if not files or not isinstance(diff_text, str):
        return False
    if not all(isinstance(f, str) and f in BUMP_FILES for f in files):
        return False

    added = 0
    removed = 0
    in_header = True  # the lines before the first @@ of a file are its header, never content
    for raw_line in diff_text.split("\n"):
        line = raw_line.rstrip("\r")
        if line.startswith("diff --git "):
            in_header = True
            continue
        if line.startswith("@@"):
            in_header = False
            continue
        if in_header:
            # A new or deleted file is never a version bump.
            if line.startswith(("new file mode", "deleted file mode")) or "/dev/null" in line:
                return False
            continue
        if line.startswith("+"):
            if not is_version_line(line[1:]):
                return False
            added += 1
        elif line.startswith("-"):
            if not is_version_line(line[1:]):
                return False
            removed += 1
        elif line.startswith("Binary files "):
            return False

    return added > 0 and added == removed


def find_passed_pr_run(
    tree: str,
    get_json: Callable[[str], Any],
    workflow_path: str = WORKFLOW_PATH,
) -> dict[str, Any] | None:
    """Return a completed, successful same-repo `pull_request` workflow run for `tree`, or `None`."""
    if not isinstance(tree, str) or not _TREE_RE.fullmatch(tree):
        return None

    found = get_json(f"actions/artifacts?name=tested-tree-{tree}&per_page=20")
    if not isinstance(found, dict):
        return None
    artifacts = found.get("artifacts")
    if not isinstance(artifacts, list):
        return None

    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        if artifact.get("expired", False) is not False:
            continue
        wf_run = artifact.get("workflow_run")
        if not isinstance(wf_run, dict):
            continue
        run_id = wf_run.get("id")
        if isinstance(run_id, bool) or run_id is None or not _DIGITS_RE.fullmatch(str(run_id)) or int(run_id) <= 0:
            continue

        run = get_json(f"actions/runs/{run_id}")
        if not isinstance(run, dict):
            continue
        if run.get("status") != "completed":
            continue
        if run.get("conclusion") != "success":
            continue
        if run.get("event") != "pull_request":
            continue
        run_path = run.get("path")
        if not isinstance(run_path, str) or run_path.split("@")[0] != workflow_path:
            continue

        head_repo = run.get("head_repository")
        base_repo = run.get("repository")
        if not isinstance(head_repo, dict) or not isinstance(base_repo, dict):
            continue
        head_repo_id = head_repo.get("id")
        base_repo_id = base_repo.get("id")
        if head_repo_id is None or isinstance(head_repo_id, bool) or isinstance(base_repo_id, bool):
            continue
        if head_repo_id != base_repo_id:
            continue

        return run

    return None


def tested_tree_ok(
    needs: dict[str, Any],
    python: str,
    flow_studio: str,
    docs_only: str,
) -> tuple[bool, str]:
    """Decide whether a PR workflow run ran and passed every heavy job needed to record its tree."""
    if not isinstance(needs, dict):
        return False, "needs is not a dict"
    if docs_only != "false":
        return False, f"docs_only is {docs_only!r}, expected 'false'"
    if python != "true":
        return False, f"python is {python!r}, expected 'true'"
    if flow_studio not in ("true", "false"):
        return False, f"flow_studio is {flow_studio!r}, expected 'true' or 'false'"

    for job in _REQUIRED_SUCCESS_JOBS:
        entry = needs.get(job)
        if not isinstance(entry, dict):
            return False, f"missing job {job}"
        result = entry.get("result")
        if result != "success":
            return False, f"job {job} result is {result!r}, expected 'success'"

    fs_entry = needs.get("flow-studio")
    if not isinstance(fs_entry, dict):
        return False, "missing job flow-studio"
    fs_result = fs_entry.get("result")
    if fs_result == "success":
        return True, "all heavy jobs succeeded"
    if fs_result == "skipped" and flow_studio == "false":
        return True, "all required heavy jobs succeeded (flow-studio not needed)"
    return False, f"job flow-studio result is {fs_result!r} with flow_studio={flow_studio!r}"


def decide(
    event: str,
    ref: str,
    tree: str,
    get_json: Callable[[str], Any],
    changed_files: list[str],
    diff_text: str,
) -> dict[str, Any]:
    """Return `{'same_tree': bool, 'bump_only': bool, 'reason': str, 'pr_run_id': int | None}` for a workflow run."""
    if event != "push" or ref != "refs/heads/main":
        return {
            "same_tree": False,
            "bump_only": False,
            "reason": f"event={event!r} ref={ref!r}: full run wanted",
            "pr_run_id": None,
        }

    matched_run: dict[str, Any] | None = None
    lookup_error: str | None = None
    try:
        matched_run = find_passed_pr_run(tree, get_json)
    except Exception as exc:
        lookup_error = str(exc) or repr(exc)

    same_tree = matched_run is not None
    bump_only = is_version_bump(changed_files, diff_text) and not same_tree

    # A failed daily run turns the skip off until its alert issue is closed. Unknown counts as open.
    if same_tree or bump_only:
        try:
            alert = open_alert_issue(get_json)
        except Exception as exc:
            alert_reason = f"alert issue lookup failed ({str(exc) or repr(exc)}); full run wanted"
        else:
            alert_reason = None if alert is None else f"daily-run alert issue #{alert} is open; full run until it is closed"
        if alert_reason is not None:
            return {"same_tree": False, "bump_only": False, "reason": alert_reason, "pr_run_id": None}

    pr_run_id = None
    if same_tree and matched_run is not None:
        pr_run_id = matched_run.get("id")
        reason = f"same tree {tree} already passed in pull_request run {pr_run_id}"
    elif lookup_error is not None:
        suffix = "version bump only" if bump_only else "full run wanted"
        reason = f"artifact lookup failed ({lookup_error}); {suffix}"
    elif bump_only:
        reason = f"no passed pull_request run for tree {tree}; version bump only"
    else:
        reason = f"no passed pull_request run for tree {tree}; full run wanted"

    return {
        "same_tree": same_tree,
        "bump_only": bump_only,
        "reason": reason,
        "pr_run_id": pr_run_id,
    }


def open_alert_issue(get_json: Callable[[str], Any]) -> int | None:
    """Return the number of the open daily-run alert issue, or None when there is none.

    Raises LookupError when the answer is unknown: an unexpected response, or a full page that may hide the issue.
    """
    found = get_json(ALERT_ISSUES_PATH)
    if not isinstance(found, list):
        raise LookupError("open issues: unexpected response")
    for issue in found:
        if not isinstance(issue, dict):
            raise LookupError("open issues: unexpected entry")
        if "pull_request" in issue or issue.get("title") != ALERT_ISSUE_TITLE:
            continue
        number = issue.get("number")
        if isinstance(number, bool) or not isinstance(number, int):
            raise LookupError("open alert issue without a number")
        return number
    if len(found) >= 100:
        raise LookupError("100 or more open issues: the alert issue may be on a later page")
    return None


def skip_summary(verdict: dict[str, Any], runs_url: str) -> str:
    """Markdown for the run summary when heavy jobs skip their tests; '' when the full suite runs.

    A skipped job still shows green, so the summary says plainly that no tests ran on this commit.
    """
    if verdict.get("same_tree"):
        run_id = verdict.get("pr_run_id")
        link = f" ({runs_url}/{run_id})" if run_id else ""
        return (
            "### Tests skipped on this commit\n"
            f"This tree already passed in a pull_request run{link}. The heavy jobs show green but ran no tests here. "
            "The daily scheduled run is the full check.\n"
        )
    if verdict.get("bump_only"):
        return (
            "### Some tests skipped on this commit\n"
            "Version bump only: the Windows tests, test-split-check and flow-studio show green but ran no tests here. "
            "The daily scheduled run is the full check.\n"
        )
    return ""


def _run_git(args: list[str]) -> str | None:
    """Run a git command without a shell and return stdout on exit 0, or `None` on failure."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout or ""


def _is_non_zero_ref(ref_value: str) -> bool:
    return (
        bool(ref_value)
        and not ref_value.startswith("-")
        and any(ch != "0" for ch in ref_value)
    )


def _make_github_get_json(repository: str, token: str) -> Callable[[str], Any]:
    base = f"https://api.github.com/repos/{repository.strip('/')}/"

    def get_json(path: str) -> Any:
        if not token or not repository:
            raise RuntimeError("no token or repository")
        url = base + path.lstrip("/")
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read().decode("utf-8")
        return json.loads(payload)

    return get_json


def _append_github_output(lines: Sequence[str]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT", "")
    if not output_path:
        return
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="ascii", newline="\n") as fh:
        for line in lines:
            fh.write(f"{line}\n")


def _append_step_summary(text: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not text or not summary_path:
        return
    with Path(summary_path).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _cmd_decide(args: argparse.Namespace) -> int:
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    ref = os.environ.get("GITHUB_REF", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GH_TOKEN", "")

    # The tree of the commit under test (--sha), not of whatever HEAD is.
    sha = "HEAD" if args.sha is None else args.sha
    raw_tree = ""
    if sha and not sha.startswith("-"):
        raw_tree = (_run_git(["git", "rev-parse", f"{sha}^{{tree}}"]) or "").strip()
    tree = raw_tree if _TREE_RE.fullmatch(raw_tree) else ""

    changed_files: list[str] = []
    diff_text = ""
    before = args.before or ""
    if (
        event == "push"
        and ref == "refs/heads/main"
        and _is_non_zero_ref(before)
        and sha
        and not sha.startswith("-")
    ):
        names_out = _run_git(["git", "diff", "--name-only", "--no-renames", before, sha])
        if names_out is not None:
            files = [line for line in (raw.rstrip("\r") for raw in names_out.split("\n")) if line]
            if files and all(f in BUMP_FILES for f in files):
                diff_out = _run_git(["git", "diff", "-U0", "--no-renames", before, sha, "--", *files])
                if diff_out is not None:
                    changed_files = files
                    diff_text = diff_out
            else:
                changed_files = files

    get_json = _make_github_get_json(repository, token)
    verdict = decide(
        event=event,
        ref=ref,
        tree=tree,
        get_json=get_json,
        changed_files=changed_files,
        diff_text=diff_text,
    )

    same_tree_str = "true" if verdict["same_tree"] else "false"
    bump_only_str = "true" if verdict["bump_only"] else "false"
    print(f"event={event} ref={ref}")
    print(f"tree={tree}")
    print(f"same_tree={same_tree_str} bump_only={bump_only_str}: {verdict['reason']}")

    _append_github_output([
        f"same_tree={same_tree_str}",
        f"bump_only={bump_only_str}",
        f"tree={tree}",
    ])
    server = (os.environ.get("GITHUB_SERVER_URL") or "https://github.com")
    _append_step_summary(skip_summary(verdict, f"{server}/{repository}/actions/runs"))
    return 0


def _cmd_marker(args: argparse.Namespace) -> int:
    raw_needs = os.environ.get("NEEDS_JSON", "")
    if not raw_needs:
        ok, reason = False, "NEEDS_JSON is missing or empty"
    else:
        try:
            needs = json.loads(raw_needs)
        except json.JSONDecodeError as exc:
            ok, reason = False, f"NEEDS_JSON is invalid JSON: {exc}"
        else:
            ok, reason = tested_tree_ok(
                needs=needs,
                python=args.python,
                flow_studio=args.flow_studio,
                docs_only=args.docs_only,
            )

    tree = args.tree or ""
    out_file = args.out or ""
    if ok and not _TREE_RE.fullmatch(tree):
        ok, reason = False, f"invalid tree SHA: {tree!r}"
    if ok and not out_file:
        ok, reason = False, "missing --out path"

    if ok:
        try:
            out_path = Path(out_file)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(f"{tree}\n".encode("ascii"))
        except OSError as exc:
            ok, reason = False, f"failed to write {out_file}: {exc}"

    print(reason)
    _append_github_output([f"record={'true' if ok else 'false'}"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Skip duplicate heavy CI runs on main and record tested PR trees.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_decide = subparsers.add_parser(
        "decide",
        help="Decide same_tree and bump_only outputs for the current workflow event.",
    )
    p_decide.add_argument("--before", default="", help="Previous commit SHA on the branch.")
    p_decide.add_argument("--sha", default=None, help="Current commit SHA under test.")
    p_decide.set_defaults(func=_cmd_decide)

    p_marker = subparsers.add_parser(
        "marker",
        help="Write the tested-tree marker file when all required PR jobs succeeded.",
    )
    p_marker.add_argument("--python", default="", help="changes.outputs.python value.")
    p_marker.add_argument("--flow-studio", default="", help="changes.outputs.flow_studio value.")
    p_marker.add_argument("--docs-only", default="", help="changes.outputs.docs_only value.")
    p_marker.add_argument("--tree", default="", help="40-char lowercase hex tree SHA.")
    p_marker.add_argument("--out", default="", help="Marker output file path.")
    p_marker.set_defaults(func=_cmd_marker)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        parser = build_parser()
        args = parser.parse_args(raw_argv)
        return args.func(args)
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code == 0:
            return 0
        print(f"ci_same_tree error: {exc}", file=sys.stderr)
        try:
            if raw_argv and raw_argv[0] == "marker":
                _append_github_output(["record=false"])
            else:
                _append_github_output(["same_tree=false", "bump_only=false", "tree="])
        except OSError:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
