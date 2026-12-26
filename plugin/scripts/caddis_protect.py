"""Change one GitHub protection setting (ruleset, branch protection, environment) after the owner clicked Approve.

The guard hook denies a direct `gh api` write to these objects. This is the one way for a chat (owner, 26 Dec 2026):
1. `prepare` reads the present state, shows each change and prints ONE AskUserQuestion question. It changes nothing.
2. The main session asks exactly that question. The owner clicks "Approve" or "Do not change".
3. `apply --owner-approved-in-chat`, with the same arguments, reads the body and the state again and builds the
   question again. It calls GitHub only when the newest answer of the owner in this session is exactly "Approve", is
   at most 10 minutes old, is for exactly that question, and was not used before.

The question holds a code over method, path, body and present state, so an approval fits no other change. The old state
and one audit line go to ~/.caddis/protect/. The history reader and the session check are those of caddis_roadmap.py.

What this does NOT stop. It runs as the same OS user as the agent, with the owner's GitHub login:
- An agent that calls the GitHub API in another way (curl, its own script). Only a limited token stops that.
- An agent that forges the session history, or that changes CLAUDE_CONFIG_DIR, CLAUDE_CODE_SESSION_ID, HOME or PATH to use
  a file it wrote. The guard denies the plain ways to do that, but not a script that does it.
- A subagent, by this script: it has the same environment. The guard denies the call from a subagent.
- A "stop" that the owner types after the click, and a change by another person in the second between read and write.
The used-ids record can only refuse: a line written there makes no approval. Deleting it lets an agent repeat the same
approved change, from the same old state, for the rest of the 10 minutes.

Usage: caddis_protect.py prepare --method PUT|POST|PATCH|DELETE --path repos/<owner>/<repo>/... [--input FILE.json]
       caddis_protect.py apply   (the same arguments) --owner-approved-in-chat
Exit codes: 0 done, 1 refused or failed (the reason is on stderr).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import caddis_protect_summary
import caddis_roadmap as roadmap

STORE = Path.home() / ".caddis" / "protect"  # not CADDIS_HOME: an agent could point it at an empty folder
MAX_AGE_MIN = 10
MAX_LINES, MAX_CHARS = 40, 3500  # more does not fit in one question that a person can check
_REPO, _POLICIES = r"repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "/deployment-branch-policies"
# The three kinds of path that guard.py denies. The last group is the part under the object.
PATHS = {
    "ruleset": re.compile(_REPO + r"/rulesets(/[0-9]+)?"),
    "branch protection": re.compile(
        _REPO + r"/branches/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*?/protection(/enforce_admins|/required_signatures"
                r"|/required_pull_request_reviews|/required_status_checks)?"),
    "environment": re.compile(_REPO + r"/environments/[A-Za-z0-9_.-]+(/(?:deployment-branch-policies"
                                      r"|deployment_protection_rules)(?:/[0-9]+)?)?"),
}
SWITCHES = ("/enforce_admins", "/required_signatures")  # on or off, no body


class Refused(Exception):
    """No call was made, or the call failed. The text is for the owner."""


# -- the call ----------------------------------------------------------------------------------------------------------


def check_call(method: str, path: str) -> tuple[str, str]:
    """(kind, part under the object) of an accepted path. Each kind of object takes only its own methods."""
    for kind, pattern in PATHS.items() if not {".", ".."} & set(path.split("/")) else ():
        match = pattern.fullmatch(path)
        if match:
            tail = match.group(1) or ""
            collection = tail in (_POLICIES, "/deployment_protection_rules") or (kind == "ruleset" and not tail)
            good = ("POST",) if collection else ("POST", "DELETE") if tail in SWITCHES else ("PUT", "PATCH", "DELETE")
            if method not in good:
                raise Refused(f"this path takes only {', '.join(good)}")
            return kind, tail
    raise Refused(f"this path is not accepted: {path!r}. Use repos/<owner>/<repo>/rulesets[/<id>], .../branches/<b>/"
                  "protection or .../environments/<name>, for one repo, with no leading '/', query or encoded character")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def load_body(method: str, tail: str, file: str | None) -> dict | None:
    """The JSON body, or None. The canonical bytes of this value are what is hashed AND what is sent."""
    if (file is None) != (method == "DELETE" or tail in SWITCHES):
        raise Refused(f"this {method} needs a body: --input FILE.json" if file is None else "this call takes no --input")
    if file is None:
        return None
    try:
        body = json.loads(Path(file).read_bytes().decode("utf-8-sig"))
        canonical(body)
    except (OSError, ValueError) as exc:
        raise Refused(f"cannot read the body as JSON: {exc}") from exc
    if not isinstance(body, dict):
        raise Refused("the body must be a JSON object")
    return body


def _gh(method: str, path: str, body: bytes | None = None) -> subprocess.CompletedProcess:
    argv = ["gh", "api", "--hostname", "github.com", "--method", method, "-H", "Accept: application/vnd.github+json", path]
    try:
        return subprocess.run(argv + (["--input", "-"] if body is not None else []), input=body or b"",
                              capture_output=True, check=False, timeout=roadmap.GH_TIMEOUT, env=roadmap._quiet_env(),
                              creationflags=roadmap._NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refused(f"gh did not finish: {type(exc).__name__}") from exc


def _error(proc: subprocess.CompletedProcess) -> str:
    return roadmap._collapse_ws(proc.stderr.decode("utf-8", "replace"))[:300] or f"gh exit {proc.returncode}"


def read_state(path: str):
    """The present state from GitHub, or None when the object does not exist (404)."""
    proc = _gh("GET", path)
    if proc.returncode and b"(HTTP 404)" in proc.stderr:
        return None
    if proc.returncode:
        raise Refused(f"cannot read the present state: {_error(proc)}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise Refused("cannot read the present state: the answer is not JSON") from exc


# -- the question ------------------------------------------------------------------------------------------------------


def reviewer_names(body: dict | None, state) -> dict[str, str]:
    """{reviewer field of the summary: login or team name}. A new reviewer has only an id in the body: ask GitHub."""
    known = {f"{r['type']} {r['reviewer']['id']}": r["reviewer"]
             for rule in (state or {}).get("protection_rules") or [] for r in rule.get("reviewers") or []}
    for new in (body or {}).get("reviewers") or []:
        key, folder = f"{new['type']} {new['id']}", {"User": "user", "Team": "teams"}.get(new["type"])
        if key not in known:
            try:
                known[key] = read_state(f"{folder}/{new['id']}") if folder and type(new["id"]) is int else None
            except Refused:
                known[key] = None
    return {f"reviewers[{caddis_protect_summary.word(key)}]":
            (person or {}).get("slug") or (person or {}).get("login") or "name not known" for key, person in known.items()}


def build_question(method: str, path: str, body: dict | None, state) -> tuple[list[dict], str]:
    """The `questions` value for AskUserQuestion, and the code. `apply` compares the whole value."""
    if state is None and method != "PUT":
        raise Refused(f"{path} does not exist, or this login cannot see it: there is nothing to change")
    try:
        kind, tail = check_call(method, path)
        people = reviewer_names(body, state) if kind == "environment" and not tail else {}
        lines = caddis_protect_summary.changes(method, kind, tail, body, state, people)
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    except (AttributeError, KeyError, TypeError) as exc:
        raise Refused(f"cannot compare the body with the present state ({type(exc).__name__})") from exc
    if not lines:
        raise Refused("this call changes nothing that the script can see")
    code = hashlib.sha256(b"\n".join((method.encode(), path.encode(), b"" if body is None else canonical(body),
                                      canonical(state)))).hexdigest()[:12]
    name = state.get("name") if isinstance(state, dict) else None
    text = "\n".join([
        "Make this change to a GitHub protection setting?",
        f"{method} {path} ({kind}{' ' + caddis_protect_summary.word(name) if isinstance(name, str) else ''})",
        *(["WARNING: PROTECTION GETS WEAKER. See each line with (!)."] if lines[0][0] else []),
        *(("(!) " if weaker else "- ") + line for weaker, line in lines), f"Code: {code}"])
    if len(lines) > MAX_LINES or len(text) > MAX_CHARS:
        raise Refused("the change is too long for one question: make smaller changes, or the owner does it by hand")
    options = [{"label": "Approve", "description": "Make exactly this change now. Works once, for 10 minutes."},
               {"label": "Do not change", "description": "Leave the setting as it is."}]
    return [{"question": text, "header": "Protection", "options": options, "multiSelect": False}], code


# -- the approval ------------------------------------------------------------------------------------------------------


def check_approval(answer: roadmap.ChatAnswer, questions: list[dict]) -> str:
    """The tool-use id of the owner's click on Approve for exactly `questions`."""
    if answer.asked != {"questions": questions} or [q for q, _a in answer.pairs] != [questions[0]["question"]]:
        raise Refused("the newest question the owner answered is not the one that prepare prints for this change. The "
                      "body, the present state or the question is different: run prepare and ask again")
    if answer.pairs[0][1] != "Approve":
        raise Refused(f"the owner's answer is not exactly \"Approve\": {json.dumps(answer.pairs[0][1][:80])}")
    notes = answer.result.get("annotations") or {}
    if set(answer.result) - {"questions", "answers", "annotations"} or not isinstance(notes, dict) or any(notes.values()):
        raise Refused("the owner's answer holds more than a plain click (a note, or a field this script does not know)")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", answer.tool_use_id):
        raise Refused("the answer has no usable id")
    return answer.tool_use_id


def _private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


def _open_store(approval: str, entry: dict, old):
    """The open audit file, after it marked the approval as used and saved the old state. This comes before the call."""
    try:
        STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
        audit = STORE / "audit.jsonl"
        in_audit = audit.exists() and f'"approval":"{approval}"'.encode() in audit.read_bytes()
        if in_audit or (STORE / f"{approval}.json").exists():
            raise Refused("this approval was already used: run prepare and ask the owner again")
        with open(STORE / f"{approval}.json", "xb", opener=_private) as fh:  # x: of two calls at one time, one wins
            fh.write(canonical({**entry, "old": old}))
        return open(audit, "ab", opener=_private)
    except OSError as exc:
        raise Refused(f"cannot write {STORE}, so no call was made: {exc}") from exc


def apply(method: str, path: str, body: dict | None, state, approval: str, code: str) -> None:
    entry = {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "approval": approval,
             "session": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "method": method, "path": path, "code": code}
    with _open_store(approval, entry, state) as audit:
        try:
            proc = _gh(method, path, None if body is None else canonical(body))
            result = f"failed: {_error(proc)}" if proc.returncode else "ok"
        except Refused as exc:
            result = f"unknown: {exc}"
        audit.write(canonical({**entry, "result": result}) + b"\n")
    print(f"Old state: {canonical(state).decode()}\nResult: {result}. Saved in {STORE}")
    try:
        print(f"New state: {canonical(read_state(path)).decode()}")
    except Refused as exc:
        print(f"New state: could not be read after the call. Look at it on GitHub. ({exc})")
    if result != "ok":
        raise Refused(f"the call did not succeed ({result}); the approval is used")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="caddis_protect.py", allow_abbrev=False, description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=("prepare", "apply"))
    parser.add_argument("--method", required=True, choices=("PUT", "POST", "PATCH", "DELETE"))
    parser.add_argument("--path", required=True)
    parser.add_argument("--input")
    parser.add_argument("--owner-approved-in-chat", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 1 if exc.code else 0
    try:
        _kind, tail = check_call(args.method, args.path)
        if args.command == "apply":
            if not args.owner_approved_in_chat:
                raise Refused("apply needs --owner-approved-in-chat, right after the owner clicked Approve in this chat")
            roadmap._check_chat_session("a protection change")
            answer = roadmap._owner_chat_record(max_age_min=MAX_AGE_MIN)
        body = load_body(args.method, tail, args.input)
        state = read_state(args.path)
        questions, code = build_question(args.method, args.path, body, state)
        if args.command == "apply":
            apply(args.method, args.path, body, state, check_approval(answer, questions), code)
            return 0
        print(f"{questions[0]['question']}\n\nNothing is changed yet. Ask the owner with AskUserQuestion: pass exactly the "
              f"value below as `questions`.\nAfter the click on Approve, run apply with the same arguments and "
              f"--owner-approved-in-chat within {MAX_AGE_MIN} minutes.\n{json.dumps(questions, indent=1)}")
        return 0
    except (Refused, roadmap.RoadmapError, OSError) as exc:
        print(f"caddis_protect: {exc}".encode("ascii", "backslashreplace").decode(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
