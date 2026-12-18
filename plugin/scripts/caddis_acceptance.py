#!/usr/bin/env python3
"""Acceptance checker for the tool-removal test (plan: .caddis/plans/setup-simplification.md, Section C).

Read-only verification of a merged PR through one `gh` seam (`run_gh`) and one `git` seam (`run_git`):
  1. merge-queue    PR state MERGED through the merge queue (added_to_merge_queue with no later
                    removed_from_merge_queue before merged), within 60 minutes of PR creation
  2. checks         every required check green on the merged SHA, review-check green (success),
                    and Reviewed-head SHA of the review record equals the PR final headRefOid
  3. artifacts      merge commit holds Tracker row `done` for the phase and the expected handoff file
  4. comments       no PR comment from a bot account other than the review tool, and no merge-warning text
  5. local-cleanup  local worktree and branch for the PR are gone (unless --skip-local for CI)

Prints one `PASS <check>: <why>` or `FAIL <check>: <why>` line per check and exits 0 iff all checks pass.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass

_reconfig = getattr(sys.stdout, "reconfigure", None)
if _reconfig:
    with contextlib.suppress(OSError, ValueError):
        _reconfig(encoding="utf-8", errors="replace")

SUBPROCESS_TIMEOUT_S = 30.0
MAX_LEAD_SECONDS = 60 * 60
DEFAULT_REVIEW_BOT = "caddis-review[bot]"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")
_SHA40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_PLAN_LINE_RE = re.compile(r"^\s*(?:\*\*|#+\s*)?Plan:\*?\*?[ \t]*(.+?)\s*$", re.MULTILINE | re.IGNORECASE)
_PHASE_IN_LINE_RE = re.compile(r"\b(?:phase|p)\s*(\d+(?:\.\d+)*[a-z]?)\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_REVIEWED_HEAD_RE = re.compile(r"^\s*Reviewed-head:[ \t]*(\S+)\s*$", re.MULTILINE)
_MERGE_WARN_RE = re.compile(r"\b(?:merge[- ]warning|re-warn)\b", re.IGNORECASE)
_COORD_BOTS = frozenset(
    {
        "bot:core",
        "bot-core",
        "core[bot]",
        "caddis-coordinator[bot]",
        "bot:wave",
        "bot-wave",
        "wave[bot]",
    }
)
_GREEN_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})
_DONE_MARKS = ("✅", "☑", "✔", "✓")
_DONE_WORD_RE = re.compile(r"^(?:done|merged)\b")
_TABLE_RULE_RE = re.compile(r"^\|[\s:|=-]+\|$")


@dataclass(frozen=True)
class CmdResult:
    returncode: int
    stdout: str
    stderr: str = ""


@dataclass(frozen=True)
class CheckLine:
    name: str
    passed: bool
    reason: str

    def format(self) -> str:
        verdict = "PASS" if self.passed else "FAIL"
        return f"{verdict} {self.name}: {self.reason}"


GhRunner = Callable[[Sequence[str]], CmdResult]
GitRunner = Callable[[Sequence[str]], CmdResult]


# ── subprocess seams (one for gh, one for git; read-only, bounded, no shell) ─


def run_gh(args: Sequence[str]) -> CmdResult:
    """Execute a read-only `gh` command with a timeout and no shell."""
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_S,
            check=False,
            creationflags=_NO_WINDOW,
        )
        return CmdResult(proc.returncode, proc.stdout, proc.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        return CmdResult(1, "", f"{type(exc).__name__}: {exc}")


def run_git(args: Sequence[str]) -> CmdResult:
    """Execute a read-only `git` command with a timeout and no shell."""
    try:
        proc = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_S,
            check=False,
            creationflags=_NO_WINDOW,
        )
        return CmdResult(proc.returncode, proc.stdout, proc.stderr)
    except (OSError, subprocess.SubprocessError) as exc:
        return CmdResult(1, "", f"{type(exc).__name__}: {exc}")


# ── parsing helpers ──────────────────────────────────────────────────────────


def _valid_repo(repo: str) -> bool:
    if not _REPO_SLUG_RE.fullmatch(repo):
        return False
    owner, name = repo.split("/", 1)
    return owner not in {".", ".."} and name not in {".", ".."}


def _clean_slug(raw: str, *, strip_prefix: str = "") -> str | None:
    val = raw.strip().strip("`\"'").replace("\\", "/").strip("/")
    if strip_prefix and val.lower().startswith(strip_prefix.lower()):
        val = val[len(strip_prefix) :]
    elif "/plans/" in val:
        val = val.split("/plans/", 1)[1]
    elif "/handoffs/" in val:
        val = val.split("/handoffs/", 1)[1]
    if val.lower().endswith(".md"):
        val = val[:-3]
    if not _SAFE_SLUG_RE.fullmatch(val) or ".." in val:
        return None
    return val


def _strip_fences(text: str) -> str:
    kept: list[str] = []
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
        if not fence:
            kept.append(line)
    return "\n".join(kept)


def parse_plan_line(body: str) -> tuple[str | None, str | None]:
    """Return `(plan_slug_or_none, phase_or_none)` from the first `Plan:` line outside code fences."""
    clean = _strip_fences(body or "")
    m = _PLAN_LINE_RE.search(clean)
    if not m:
        return None, None
    rest = m.group(1).strip()
    if not rest:
        return None, None
    raw_token = re.split(r"[\s,;()]+", rest, maxsplit=1)[0]
    first_token = raw_token.strip("`\"'*")
    if first_token.lower() == "none":
        return "none", None
    slug = _clean_slug(first_token, strip_prefix=".caddis/plans/")
    tail = rest[len(raw_token) :]
    pm = _PHASE_IN_LINE_RE.search(tail)
    phase = pm.group(1) if pm else None
    return slug, phase


def _parse_iso_utc(value: object) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def _gh_json(gh: GhRunner, args: Sequence[str]) -> tuple[object | None, str | None]:
    res = gh(args)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip().splitlines()
        msg = detail[0][:200] if detail else f"exit {res.returncode}"
        return None, f"gh {' '.join(args[:2])} failed: {msg}"
    try:
        return json.loads(res.stdout), None
    except ValueError as exc:
        return None, f"gh {' '.join(args[:2])} returned invalid JSON ({type(exc).__name__})"


def _flatten_pages(data: object) -> list[dict[str, object]] | None:
    """Unwrap either a flat JSON array of objects or `--paginate --slurp` pages `[[...], ...]`."""
    if not isinstance(data, list):
        return None
    out: list[dict[str, object]] = []
    for item in data:
        if isinstance(item, list):
            for sub in item:
                if isinstance(sub, dict):
                    out.append(sub)
        elif isinstance(item, dict):
            out.append(item)
        else:
            return None
    return out


def _decode_contents_file(data: object) -> str | None:
    if not isinstance(data, dict) or data.get("type") != "file":
        return None
    raw = data.get("content")
    if not isinstance(raw, str):
        return None
    enc = str(data.get("encoding") or "base64").lower()
    if enc == "base64":
        try:
            return base64.b64decode(raw).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    if enc in {"utf-8", "plain", "none", ""}:
        return raw
    return None


def _split_cells(line: str) -> list[str]:
    s = line.strip()
    if not s:
        return []
    parts = re.split(r"(?<!\\)\|", s)
    if parts and parts[0] == "":
        parts.pop(0)
    if parts and parts[-1] == "":
        parts.pop(-1)
    return [p.strip() for p in parts]


def _phase_key(cell: str) -> str:
    s = cell.replace("`", "").replace("*", "").strip()
    s = re.sub(r"^(?:phase|p)\s*", "", s, flags=re.IGNORECASE)
    s = re.split(r" -|[\s:—]", s, maxsplit=1)[0]
    return s.rstrip(".").lower()


def _status_is_done(cell: str) -> bool:
    text = (cell or "").strip().strip("*").strip().lower()
    if "pending" in text:
        return False
    return bool(_DONE_WORD_RE.match(text)) or text.startswith(_DONE_MARKS)


def _tracker_phase_done(plan_text: str, target_phase: str) -> tuple[bool, str]:
    heading = re.search(r"^##\s+(?:\d+[.)]?\s+)?Tracker\b.*$", plan_text, re.MULTILINE)
    if heading is None:
        return False, "plan has no ## Tracker section"
    section = plan_text[heading.end() :].split("\n## ", 1)[0]
    lines = section.splitlines()
    header_idx = next((i for i, ln in enumerate(lines) if re.match(r"^\s*\|\s*Phase\s*\|", ln, re.IGNORECASE)), None)
    if header_idx is None:
        return False, "Tracker table has no Phase header"
    cols = [c.lower() for c in _split_cells(lines[header_idx])]
    if "status" not in cols:
        return False, "Tracker table has no Status column"
    status_idx = cols.index("status")
    want = _phase_key(target_phase)
    if not want:
        return False, f"invalid target phase {target_phase!r}"
    for line in lines[header_idx + 1 :]:
        stripped = line.strip()
        if not stripped.startswith("|") or _TABLE_RULE_RE.match(stripped):
            continue
        cells = _split_cells(stripped)
        if len(cells) <= status_idx:
            continue
        if _phase_key(cells[0]) == want:
            status_val = cells[status_idx]
            if _status_is_done(status_val):
                return True, f"phase {want} Status is '{status_val}'"
            return False, f"Tracker phase {want} Status is '{status_val}', expected 'done'"
    return False, f"Tracker has no row for phase {want}"


# ── individual checks ────────────────────────────────────────────────────────


def _check_merge_queue(repo: str, pr: int, pr_data: dict[str, object], gh: GhRunner) -> CheckLine:
    state = pr_data.get("state")
    merge_commit = pr_data.get("mergeCommit")
    merge_oid = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
    if state != "MERGED" or not isinstance(merge_oid, str) or not _SHA40_RE.fullmatch(merge_oid):
        return CheckLine("merge-queue", False, f"PR #{pr} state is {state!r} (not MERGED with a valid mergeCommit)")

    created_at = _parse_iso_utc(pr_data.get("createdAt"))
    merged_at = _parse_iso_utc(pr_data.get("mergedAt"))
    if created_at is None or merged_at is None:
        return CheckLine("merge-queue", False, "missing or invalid createdAt/mergedAt timestamps")
    lead_s = (merged_at - created_at).total_seconds()
    if lead_s < 0 or lead_s > MAX_LEAD_SECONDS:
        return CheckLine(
            "merge-queue",
            False,
            f"PR #{pr} merged after {lead_s / 60:.1f} min (limit is 60 min from PR open)",
        )

    raw_tl, err = _gh_json(gh, ["api", f"repos/{repo}/issues/{pr}/timeline", "--paginate", "--slurp"])
    if err is not None:
        return CheckLine("merge-queue", False, err)
    events = _flatten_pages(raw_tl)
    if events is None:
        return CheckLine("merge-queue", False, "timeline response is not a list of events")

    merged_indices = [i for i, e in enumerate(events) if e.get("event") == "merged"]
    end_idx = merged_indices[-1] if merged_indices else len(events)
    added_indices = [i for i, e in enumerate(events[:end_idx]) if e.get("event") == "added_to_merge_queue"]
    if not added_indices:
        return CheckLine("merge-queue", False, "timeline has no added_to_merge_queue event before merge")
    last_added = added_indices[-1]
    removed_after = [
        e for e in events[last_added + 1 : end_idx] if e.get("event") == "removed_from_merge_queue"
    ]
    if removed_after:
        return CheckLine(
            "merge-queue",
            False,
            "timeline has removed_from_merge_queue after the last added_to_merge_queue before merge",
        )
    return CheckLine("merge-queue", True, f"PR #{pr} merged via merge queue in {lead_s / 60:.1f} min")


def _extract_check_runs(raw: object) -> list[dict[str, object]] | None:
    if isinstance(raw, dict) and isinstance(raw.get("check_runs"), list):
        return [r for r in raw["check_runs"] if isinstance(r, dict)]
    if isinstance(raw, list):
        runs: list[dict[str, object]] = []
        for page in raw:
            if isinstance(page, dict) and isinstance(page.get("check_runs"), list):
                runs.extend(r for r in page["check_runs"] if isinstance(r, dict))
            else:
                return None
        return runs
    return None


def _required_contexts(raw_rules: object) -> set[str] | None:
    rules = _flatten_pages(raw_rules)
    if rules is None:
        return None
    contexts: set[str] = set()
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        params = rule.get("parameters")
        checks = params.get("required_status_checks") if isinstance(params, dict) else None
        if isinstance(checks, list):
            for item in checks:
                if isinstance(item, dict) and isinstance(item.get("context"), str) and item["context"].strip():
                    contexts.add(item["context"].strip())
    return contexts


def _comment_author(comment: dict[str, object]) -> tuple[str, str]:
    user = comment.get("user") if isinstance(comment.get("user"), dict) else comment.get("author")
    user_dict = user if isinstance(user, dict) else {}
    login = str(user_dict.get("login") or "").strip()
    utype = str(user_dict.get("type") or user_dict.get("__typename") or "").strip()
    return login, utype


def _check_checks_and_review_head(
    repo: str,
    pr_data: dict[str, object],
    comments: list[dict[str, object]] | None,
    comments_err: str | None,
    gh: GhRunner,
    review_bot: str = DEFAULT_REVIEW_BOT,
) -> CheckLine:
    merge_commit = pr_data.get("mergeCommit")
    merge_oid = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
    head_oid = pr_data.get("headRefOid")
    base_ref = pr_data.get("baseRefName")
    if not isinstance(merge_oid, str) or not _SHA40_RE.fullmatch(merge_oid):
        return CheckLine("checks", False, "cannot verify checks without a valid mergeCommit oid")
    if not isinstance(head_oid, str) or not _SHA40_RE.fullmatch(head_oid):
        return CheckLine("checks", False, "missing or invalid PR headRefOid")
    if not isinstance(base_ref, str) or not base_ref.strip():
        return CheckLine("checks", False, "missing PR baseRefName")

    raw_runs, err = _gh_json(gh, ["api", f"repos/{repo}/commits/{merge_oid}/check-runs", "--paginate", "--slurp"])
    if err is not None:
        return CheckLine("checks", False, err)
    runs = _extract_check_runs(raw_runs)
    if runs is None or not runs:
        return CheckLine("checks", False, f"no check-runs found on merge commit {merge_oid[:12]}")

    latest_by_name: dict[str, tuple[int, dict[str, object]]] = {}
    for idx, run in enumerate(runs):
        name = run.get("name")
        if not isinstance(name, str) or not name:
            continue
        run_id = run.get("id")
        order_key = run_id if isinstance(run_id, int) and not isinstance(run_id, bool) else idx
        prev = latest_by_name.get(name)
        if prev is None or order_key >= prev[0]:
            latest_by_name[name] = (order_key, run)

    quoted_base = urllib.parse.quote(base_ref.strip(), safe="")
    raw_rules, r_err = _gh_json(gh, ["api", f"repos/{repo}/rules/branches/{quoted_base}", "--paginate", "--slurp"])
    if r_err is not None:
        return CheckLine("checks", False, r_err)
    required = _required_contexts(raw_rules)
    if required is None:
        return CheckLine("checks", False, "branch rules response is not a JSON list")

    # Verify every required status-check context has a check-run; the next loop verifies all check-runs are green.
    for req_name in sorted(required):
        entry = latest_by_name.get(req_name)
        if entry is None:
            return CheckLine("checks", False, f"required check {req_name!r} missing on {merge_oid[:12]}")
        run = entry[1]
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status != "completed" or conclusion not in _GREEN_CONCLUSIONS:
            return CheckLine(
                "checks",
                False,
                f"required check {req_name!r} is {status}/{conclusion} on {merge_oid[:12]}",
            )

    for name, (_ord, run) in sorted(latest_by_name.items()):
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status != "completed" or conclusion not in _GREEN_CONCLUSIONS:
            return CheckLine("checks", False, f"check {name!r} is {status}/{conclusion} on {merge_oid[:12]}")

    rc_entry = latest_by_name.get("review-check")
    if rc_entry is None:
        return CheckLine("checks", False, f"review-check missing on {merge_oid[:12]}")
    rc_run = rc_entry[1]
    if str(rc_run.get("status") or "").lower() != "completed" or str(rc_run.get("conclusion") or "").lower() != "success":
        return CheckLine(
            "checks",
            False,
            f"review-check must conclude success on {merge_oid[:12]}, got {rc_run.get('conclusion')!r}",
        )

    if comments_err is not None or comments is None:
        return CheckLine("checks", False, comments_err or "could not read PR comments")
    review_bot_low = review_bot.strip().lower()
    reviewed_by_comment: list[tuple[list[str], bool]] = []
    for comment in comments:
        login, _utype = _comment_author(comment)
        if login.lower() != review_bot_low:
            continue
        clean_body = _strip_fences(str(comment.get("body") or ""))
        matches = _REVIEWED_HEAD_RE.findall(clean_body)
        if matches:
            is_blocking = bool(re.search(r"^\s*REVIEW:\s*BLOCKING\s*$", clean_body, re.MULTILINE))
            reviewed_by_comment.append((matches, is_blocking))

    if not reviewed_by_comment:
        return CheckLine("checks", False, f"no review comment from {review_bot} with a Reviewed-head: line")
    for matches, _blocking in reviewed_by_comment:
        for sha in matches:
            if not _SHA40_RE.fullmatch(sha):
                return CheckLine("checks", False, f"invalid Reviewed-head SHA {sha!r}")

    latest_heads, latest_blocking = reviewed_by_comment[-1]
    if any(sha.lower() != head_oid.lower() for sha in latest_heads):
        return CheckLine(
            "checks",
            False,
            f"Reviewed-head {latest_heads[-1][:12]} differs from final headRefOid {head_oid[:12]}",
        )
    if latest_blocking:
        return CheckLine("checks", False, "review record on final head has verdict REVIEW: BLOCKING")

    return CheckLine(
        "checks",
        True,
        f"all checks green on {merge_oid[:12]}; review-check success; Reviewed-head matches {head_oid[:12]}",
    )


def _fetch_repo_file(repo: str, path: str, ref: str, gh: GhRunner) -> tuple[str | None, str | None]:
    raw, err = _gh_json(gh, ["api", f"repos/{repo}/contents/{path}?ref={ref}"])
    if err is not None:
        return None, err
    text = _decode_contents_file(raw)
    if text is None:
        return None, f"{path} at {ref[:12]} could not be decoded as a file"
    return text, None


def _check_artifacts(
    repo: str,
    pr_data: dict[str, object],
    plan_arg: str | None,
    phase_arg: str | None,
    handoff_arg: str | None,
    gh: GhRunner,
) -> CheckLine:
    merge_commit = pr_data.get("mergeCommit")
    merge_oid = merge_commit.get("oid") if isinstance(merge_commit, dict) else None
    if not isinstance(merge_oid, str) or not _SHA40_RE.fullmatch(merge_oid):
        return CheckLine("artifacts", False, "cannot verify merge commit files without a valid mergeCommit oid")

    body_plan, body_phase = parse_plan_line(str(pr_data.get("body") or ""))
    if plan_arg is not None:
        plan_slug = "none" if plan_arg.strip().lower() == "none" else _clean_slug(plan_arg, strip_prefix=".caddis/plans/")
        if plan_slug is None:
            return CheckLine("artifacts", False, f"invalid --plan value {plan_arg!r}")
    else:
        plan_slug = body_plan

    if plan_slug is None:
        return CheckLine("artifacts", False, "no --plan given and no valid Plan: line in PR body")

    handoff_slug: str | None = None
    if handoff_arg is not None:
        handoff_slug = _clean_slug(handoff_arg, strip_prefix=".caddis/handoffs/")
        if handoff_slug is None:
            return CheckLine("artifacts", False, f"invalid --handoff value {handoff_arg!r}")

    if plan_slug == "none":
        if handoff_slug is None:
            return CheckLine("artifacts", False, "Plan: none requires --handoff <slug>")
        handoff_path = f".caddis/handoffs/{handoff_slug}.md"
        htext, herr = _fetch_repo_file(repo, handoff_path, merge_oid, gh)
        if herr is not None or not (htext or "").strip():
            return CheckLine("artifacts", False, f"missing or empty handoff {handoff_path} in {merge_oid[:12]}")
        return CheckLine("artifacts", True, f"Plan: none; {handoff_path} present in {merge_oid[:12]}")

    raw_phase = phase_arg if phase_arg is not None else body_phase
    if raw_phase is None:
        return CheckLine("artifacts", False, "no --phase given and no phase found in Plan: line")
    if "/" in raw_phase or "\\" in raw_phase or ".." in raw_phase:
        return CheckLine("artifacts", False, f"invalid --phase value {raw_phase!r}")
    phase = _phase_key(raw_phase)
    if not _SAFE_SLUG_RE.fullmatch(phase) or ".." in phase:
        return CheckLine("artifacts", False, f"invalid --phase value {raw_phase!r}")

    plan_path = f".caddis/plans/{plan_slug}.md"
    plan_text, perr = _fetch_repo_file(repo, plan_path, merge_oid, gh)
    if plan_text is None:
        done_path = f".caddis/plans/done/{plan_slug}.md"
        done_text, _ = _fetch_repo_file(repo, done_path, merge_oid, gh)
        if done_text is not None:
            plan_path, plan_text = done_path, done_text
        else:
            return CheckLine("artifacts", False, f"missing plan {plan_path} in {merge_oid[:12]} ({perr})")

    ok_tracker, tracker_msg = _tracker_phase_done(plan_text, phase)
    if not ok_tracker:
        return CheckLine("artifacts", False, tracker_msg)

    effective_handoff = handoff_slug or f"{plan_slug}-p{phase}"
    handoff_path = f".caddis/handoffs/{effective_handoff}.md"
    htext, herr = _fetch_repo_file(repo, handoff_path, merge_oid, gh)
    if herr is not None or not (htext or "").strip():
        return CheckLine("artifacts", False, f"missing or empty handoff {handoff_path} in {merge_oid[:12]}")

    return CheckLine("artifacts", True, f"{tracker_msg}; {handoff_path} present in {merge_oid[:12]}")


def _is_bot_account(login: str, user_type: str) -> bool:
    low = login.lower()
    return user_type.lower() == "bot" or low.endswith("[bot]") or low.startswith("bot:")


def _check_comments(
    comments: list[dict[str, object]] | None,
    comments_err: str | None,
    review_bot: str = DEFAULT_REVIEW_BOT,
) -> CheckLine:
    if comments_err is not None or comments is None:
        return CheckLine("comments", False, comments_err or "could not read PR comments")
    review_bot_low = review_bot.strip().lower()
    for comment in comments:
        login, utype = _comment_author(comment)
        display_login = login or "unknown"
        body = str(comment.get("body") or "")

        if _MERGE_WARN_RE.search(body):
            return CheckLine("comments", False, f"comment from {display_login} contains merge-warning text")
        if login.lower() in _COORD_BOTS:
            return CheckLine("comments", False, f"coordination bot {display_login} commented on the PR")
        if _is_bot_account(login, utype) and login.lower() != review_bot_low:
            return CheckLine("comments", False, f"non-review bot comment from {display_login}")
    return CheckLine("comments", True, "no non-review bot comments and no merge-warning text")


def _parse_worktrees(output: str) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                blocks.append(current)
                current = {}
            continue
        if line.startswith("worktree "):
            if current:
                blocks.append(current)
                current = {}
            current["worktree"] = line[len("worktree ") :].strip()
        elif line.startswith("HEAD "):
            current["HEAD"] = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            current["branch"] = line[len("branch ") :].strip()
    if current:
        blocks.append(current)
    return blocks


def _parse_branches(output: str) -> set[str]:
    names: set[str] = set()
    for raw_line in output.splitlines():
        cleaned = raw_line.lstrip("*+ \t").strip()
        if cleaned and not cleaned.startswith("("):
            names.add(cleaned)
    return names


def _check_local_cleanup(pr_data: dict[str, object], skip_local: bool, git: GitRunner) -> CheckLine:
    if skip_local:
        return CheckLine("local-cleanup", True, "skipped (--skip-local)")
    branch = pr_data.get("headRefName")
    head_oid = pr_data.get("headRefOid")
    if not isinstance(branch, str) or not branch.strip():
        return CheckLine("local-cleanup", False, "missing PR headRefName")
    branch = branch.strip()

    wt_res = git(["worktree", "list", "--porcelain"])
    if wt_res.returncode != 0:
        detail = (wt_res.stderr or wt_res.stdout).strip().splitlines()
        return CheckLine("local-cleanup", False, f"git worktree list failed: {detail[0] if detail else wt_res.returncode}")
    blocks = _parse_worktrees(wt_res.stdout)
    for idx, blk in enumerate(blocks):
        wt_branch = blk.get("branch", "")
        if wt_branch in {branch, f"refs/heads/{branch}"}:
            return CheckLine("local-cleanup", False, f"worktree for branch {branch} still exists at {blk.get('worktree')}")
        if idx > 0 and isinstance(head_oid, str) and head_oid and blk.get("HEAD", "").lower() == head_oid.lower():
            return CheckLine("local-cleanup", False, f"linked worktree at {blk.get('worktree')} still at PR head")

    br_res = git(["branch", "--list"])
    if br_res.returncode != 0:
        detail = (br_res.stderr or br_res.stdout).strip().splitlines()
        return CheckLine("local-cleanup", False, f"git branch failed: {detail[0] if detail else br_res.returncode}")
    if branch in _parse_branches(br_res.stdout):
        return CheckLine("local-cleanup", False, f"local branch {branch} still exists")

    return CheckLine("local-cleanup", True, f"worktree and local branch {branch} gone")


# ── orchestration & CLI ──────────────────────────────────────────────────────


def check_pr(
    *,
    repo: str,
    pr: int,
    plan: str | None = None,
    phase: str | None = None,
    handoff: str | None = None,
    review_bot: str = DEFAULT_REVIEW_BOT,
    skip_local: bool = False,
    gh: GhRunner | None = None,
    git: GitRunner | None = None,
) -> list[CheckLine]:
    gh_fn = gh if gh is not None else run_gh
    git_fn = git if git is not None else run_git

    if not _valid_repo(repo):
        return [CheckLine("arguments", False, f"invalid --repo {repo!r} (expected owner/name)")]
    if pr <= 0:
        return [CheckLine("arguments", False, f"invalid --pr {pr} (expected positive integer)")]
    if not isinstance(review_bot, str) or not review_bot.strip():
        return [CheckLine("arguments", False, f"invalid --review-bot {review_bot!r} (expected non-empty login)")]

    raw_pr, pr_err = _gh_json(
        gh_fn,
        [
            "pr",
            "view",
            str(pr),
            "--repo",
            repo,
            "--json",
            "state,createdAt,mergedAt,headRefOid,headRefName,baseRefName,body,mergeCommit",
        ],
    )
    if pr_err is not None or not isinstance(raw_pr, dict):
        reason = pr_err or "gh pr view did not return a JSON object"
        return [
            CheckLine("merge-queue", False, reason),
            CheckLine("checks", False, reason),
            CheckLine("artifacts", False, reason),
            CheckLine("comments", False, reason),
            CheckLine("local-cleanup", skip_local, "skipped (--skip-local)" if skip_local else reason),
        ]

    raw_comments, comments_err = _gh_json(gh_fn, ["api", f"repos/{repo}/issues/{pr}/comments", "--paginate", "--slurp"])
    comments = _flatten_pages(raw_comments) if comments_err is None else None
    if comments is None and comments_err is None:
        comments_err = "comments response is not a JSON list"

    return [
        _check_merge_queue(repo, pr, raw_pr, gh_fn),
        _check_checks_and_review_head(repo, raw_pr, comments, comments_err, gh_fn, review_bot=review_bot),
        _check_artifacts(repo, raw_pr, plan, phase, handoff, gh_fn),
        _check_comments(comments, comments_err, review_bot=review_bot),
        _check_local_cleanup(raw_pr, skip_local, git_fn),
    ]


def main(
    argv: list[str] | None = None,
    *,
    gh: GhRunner | None = None,
    git: GitRunner | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Verify the caddis tool-removal acceptance test on a merged PR.")
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check", help="check that a PR merged cleanly through the GitHub merge queue")
    chk.add_argument("--repo", required=True, help="GitHub repository as owner/name")
    chk.add_argument("--pr", required=True, type=int, help="pull request number")
    chk.add_argument("--plan", help="plan slug (default: from Plan: line of PR body)")
    chk.add_argument("--phase", help="phase number or id (default: from Plan: line of PR body)")
    chk.add_argument("--handoff", help="handoff file slug (required when Plan: none)")
    chk.add_argument(
        "--review-bot",
        default=DEFAULT_REVIEW_BOT,
        help=f"GitHub login of the review bot (default: {DEFAULT_REVIEW_BOT})",
    )
    chk.add_argument("--skip-local", action="store_true", help="skip local worktree and branch checks (for CI)")
    args = parser.parse_args(argv)

    results = check_pr(
        repo=args.repo,
        pr=args.pr,
        plan=args.plan,
        phase=args.phase,
        handoff=args.handoff,
        review_bot=args.review_bot,
        skip_local=args.skip_local,
        gh=gh,
        git=git,
    )
    for line in results:
        print(line.format())
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
