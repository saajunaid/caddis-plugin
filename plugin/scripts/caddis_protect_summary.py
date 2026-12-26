"""What a GitHub protection change does, field by field, for the question of caddis_protect.py. No network, no files.

It compares the request body with the GET answer, in the shape of the body. Every part that changes gives one line.
Each change is marked as weaker unless it is on the short list of changes that are known to be stronger (_stronger).
A body that one question cannot show in full is refused with a ValueError: its text is for the person.
"""

from __future__ import annotations

import json
import re

ON = ("on",)  # a part exists; a list item is ("on", all that names it) (no JSON value is a tuple)
_NOISE = re.compile(r"(?:^|_)url$|^_links$|^node_id$|^(?:created|updated)_at$")
_META = ("id", "type", "source", "source_type", "current_user_can_bypass")
_NOT_IN_PUT = ("required_signatures", "other_rules")  # a PUT has no field for them, so the question shows them
_IDENT = ("type", "actor_type", "actor_id", "id", "context", "slug", "login", "name")  # what can name a list item
_ITEMS = (("type",), ("type", "id"), ("actor_type",), ("actor_type", "actor_id"), ("context",))  # what GitHub uses
_LABEL = re.compile(r'\[(?:"(?:\\.|[^"\\])*"|[^\]"]*)\]')
# The changes that are known to be stronger. All others are marked. Paths have "[]" for a list item.
_RULES = {f"rules[{rule}]" for rule in (
    "creation", "update", "deletion", "non_fast_forward", "required_linear_history", "required_signatures", "pull_request",
    "required_status_checks", "required_deployments", "merge_queue", "code_scanning")}
_ADDED = re.compile(r"conditions\.ref_name\.include\[\]|rules\[\]\.parameters|deployment_branch_policy|restrictions"
                    r"|required_pull_request_reviews|required_status_checks|(required_status_checks\.)?(contexts|checks)\[\]"
                    r"|rules\[\]\.parameters\.required_status_checks\[\]")
_REMOVED = re.compile(r"bypass_actors\[\]|conditions\.ref_name\.exclude\[\]|restrictions\.(users|teams|apps)\[\]"
                      r"|required_pull_request_reviews\.bypass_pull_request_allowances\.(users|teams|apps)\[\]")
_ON_IS_STRONGER = {
    "enforce_admins", "required_signatures", "required_linear_history", "required_conversation_resolution", "strict",
    "dismiss_stale_reviews", "dismiss_stale_reviews_on_push", "require_code_owner_reviews", "require_code_owner_review",
    "require_last_push_approval", "required_review_thread_resolution", "strict_required_status_checks_policy",
    "prevent_self_review", "block_creations", "lock_branch", "protected_branches"}
_OFF_IS_STRONGER = {"allow_force_pushes", "allow_deletions", "allow_fork_syncing", "can_admins_bypass",
                    "do_not_enforce_on_create"}


def _plain(value):
    """A GET answer in the shape of a request body: no links or dates, {"enabled": x} is x, a person is a name."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if not isinstance(value, dict):
        return value
    value = {k: v for k, v in value.items() if not _NOISE.search(k)}
    if set(value) == {"enabled"}:
        return value["enabled"]
    return {k: [p.get("slug") or p.get("login") for p in v] if k in ("users", "teams", "apps") else _plain(v)
            for k, v in value.items()}


def _environment(state: dict) -> dict:
    """An environment as its PUT body. A rule type that a PUT does not set goes to `other_rules`."""
    out = {k: state.get(k) for k in ("name", "can_admins_bypass", "deployment_branch_policy")}
    for rule in state.get("protection_rules") or []:
        if rule.get("type") == "wait_timer":
            out["wait_timer"] = rule.get("wait_timer")
        elif rule.get("type") == "required_reviewers":
            out["prevent_self_review"] = rule.get("prevent_self_review")
            out["reviewers"] = [{"type": r["type"], "id": r["reviewer"]["id"]} for r in rule.get("reviewers") or []]
        elif rule.get("type") != "branch_policy":
            out.setdefault("other_rules", []).append(rule.get("type"))
    return out


def word(text: str) -> str:
    """A name as it is when it is simple, else quoted and escaped: no name can look like another line or field."""
    return text if re.fullmatch(r"[A-Za-z0-9_ ./~*-]+", text) else json.dumps(text)


def _put(out: dict, name: str, value) -> None:
    if name in out:  # never let one part hide another
        raise ValueError(f"two parts with the name {name}: one question cannot show both")
    out[name] = value


def _flat(value, name: str, out: dict) -> dict:
    """{field: value} for each part of `value`. A list item is `field[its name]`."""
    if isinstance(value, dict):
        if name:
            _put(out, name, ON if value else {})  # {} can turn a part off, so it is not the same as a full part
        for key in sorted(value):
            if not re.fullmatch(r"[A-Za-z0-9_]+", key):  # "a.b" would look like the part b of a
                raise ValueError(f"{json.dumps(key)} is not a GitHub field name")
            _flat(value[key], f"{name}.{key}" if name else key, out)
    elif isinstance(value, list):
        for item in value:
            ids = [k for k in _IDENT if isinstance(item, dict) and isinstance(item.get(k), (str, int))]
            label = " ".join(str(item[k]) for k in ids) or (
                item if isinstance(item, str) else json.dumps(item, sort_keys=True))
            if ids and tuple(ids) not in _ITEMS:
                raise ValueError(f"an item of {name} is named by {', '.join(ids)}: GitHub does not name an item that way")
            key = f"{name}[{word(label)}]"
            _put(out, key, ("on", json.dumps({k: item[k] for k in ids} if ids else item, sort_keys=True)))
            for part in sorted(set(item) - set(ids)) if ids else ():
                _flat({part: item[part]}, "", nested := {})
                for field, inner in nested.items():
                    _put(out, f"{key}.{field}", inner)
    elif value is not None:
        _put(out, name, value)
    return out


def _one_check_list(old, new) -> None:
    """GitHub answers with `contexts` and `checks` for the same checks: keep the one that the body sends. Plain
    `contexts` lose the app that must report a check, so they are refused when a check has one."""
    if not isinstance(old, dict) or not isinstance(new, dict) or not {"contexts", "checks"} & set(new):
        return
    if "contexts" in new and ("checks" in new or any((c.get("app_id") or 0) > 0 for c in old.get("checks") or [])):
        raise ValueError("send the status checks as `checks`, each with its app_id, and leave out `contexts`")
    old.pop("checks" if "contexts" in new else "contexts", None)


def _before_after(method: str, kind: str, tail: str, body: dict | None, state) -> tuple[dict, dict]:
    old = {} if state is None or (method == "POST" and body is not None) else _plain(state)  # POST: a new object
    if tail in ("/enforce_admins", "/required_signatures"):
        return {tail[1:]: old}, {} if method == "DELETE" else {tail[1:]: True}
    environment = kind == "environment" and not tail
    if environment and state is not None:
        old = _environment(state)
    old = {k: v for k, v in old.items() if k not in _META}
    if method == "DELETE" or body is None:
        return {k: v for k, v in _flat(old, "", {}).items() if v or k.rsplit(".", 1)[-1] in _OFF_IS_STRONGER}, {}
    if environment and not isinstance(body.get("can_admins_bypass"), bool):
        raise ValueError("send can_admins_bypass as true or false: without it GitHub lets admins skip the protection")
    _one_check_list(old, body)
    _one_check_list(old.get("required_status_checks"), body.get("required_status_checks"))
    if method == "PUT":
        old = {k: v for k, v in old.items() if k in body or (v if k in _NOT_IN_PUT else not (environment and k == "name"))}
        missing = [k for k, v in old.items() if v is not None and k not in body and k not in _NOT_IN_PUT]
        if missing:
            raise ValueError(f"this PUT leaves out {', '.join(missing)}, and GitHub may reset it. Send the complete object; "
                             "to turn a part off, send null, false, 0 or an empty list")
    else:
        old = {k: v for k, v in old.items() if k in body}
    return _flat(old, "", {}), _flat(body, "", {})


def _stronger(kind: str, field: str, old, new) -> bool:
    """True only for a change that is known to make the protection stronger, or that is only a new ruleset name."""
    plain = _LABEL.sub("[]", field)
    leaf = plain.rsplit(".", 1)[-1]
    if new is None:
        return bool(_REMOVED.fullmatch(plain))
    if old is None and isinstance(new, tuple):
        return field in _RULES or bool(_ADDED.fullmatch(plain))
    if leaf in _ON_IS_STRONGER:
        return new is True and (old is None or old is False)
    if leaf in _OFF_IS_STRONGER:
        return new is False
    if leaf in ("required_approving_review_count", "wait_timer"):
        return type(new) is int and (old is None or type(old) is int) and new > (old or 0)
    if leaf in ("app_id", "integration_id"):  # a check that any app could report now needs one app
        return old is None and type(new) is int and new > 0
    return kind == "ruleset" and (field == "name" or (field == "enforcement" and new == "active"))


def changes(method: str, kind: str, tail: str, body: dict | None, state, people: dict) -> list[tuple[bool, str]]:
    """(weaker, text) for each changed field, the weaker ones first. `people` is {reviewer field: name}."""
    before, after = _before_after(method, kind, tail, body, state)
    new_ruleset = kind == "ruleset" and method == "POST"  # it can only add limits, but show who is free of them
    lines, gone = [], ()
    for field in sorted({*before, *after}):
        old, new = before.get(field), after.get(field)
        if (type(old) is type(new) and old == new) or (new is None and field.startswith(gone)):
            continue  # no change, or a part of something already shown as removed
        if isinstance(old, tuple) and isinstance(new, tuple):
            raise ValueError(f"{field} is not the same thing in the body and on GitHub: {new[-1]}, {old[-1]}")
        if new is None:
            gone += (field + ".",)
        if None in (old, new) and isinstance(new if old is None else old, tuple):
            text = "added" if old is None else "removed"
        else:
            text = " -> ".join("none" if v is None else "a group" if isinstance(v, tuple) else json.dumps(v)
                               for v in (old, new))
        weaker = field.startswith(("bypass_actors", "conditions.ref_name.exclude")) if new_ruleset else (
            method == "DELETE" or not _stronger(kind, field, old, new))
        lines.append((weaker, f"{field}{f' ({word(people[field])})' if people.get(field) else ''}: {text}"))
    return sorted(lines, key=lambda line: not line[0])
