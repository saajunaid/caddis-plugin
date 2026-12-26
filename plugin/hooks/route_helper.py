"""PreToolUse on Agent: set the model and effort of a Claude helper from the [router] table of routing.toml.

It acts only when `[router] enabled = true`. The facts are the helper type and an optional first line of the prompt:
`Kind: <kind>`, or `Kind: <kind> after failure` for the next try. The model and effort that a caller names always win; the router only fills gaps. A helper type
that the table does not name, and that has no Kind line, keeps its own definition. The hook never approves or blocks a
call: on any error it prints nothing and the helper starts as it was asked. No model call.
The `effort` input of the Agent tool needs Claude Code 2.1.292 or later.
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

_GENERAL = ("general-purpose", "claude")  # these types say nothing about the work
_HINT = ("[caddis router] This helper had no model and no Kind line, so it counts as unclear work. When a plan names the "
         "model and effort, pass both. Else start the brief with a line `Kind: <kind>`, such as spec-and-tests, "
         "reproduced-bug, docs, lookup or feature.")
_KIND = re.compile(r"\s*Kind:[ \t]*([\w-]+)([ \t]+after failure)?[ \t]*(?:\r?\n|$)", re.IGNORECASE)


def decide(tool_input: dict, config: dict) -> dict | None:
    """The hook output for one Agent call, or None to leave the call as it is."""
    import caddis_routing as routing

    router = config["router"]
    agent = str(tool_input.get("subagent_type") or _GENERAL[0]).strip().lower().removeprefix("caddis:")
    line = _KIND.match(str(tool_input.get("prompt") or ""))
    named = agent in _GENERAL or any(routing.has_agent(level, agent) for level in router["levels"].values())
    if not router["enabled"] or not (line or named):
        return None
    # A Claude helper can only be a reviewer from another vendor for agy work, so the writer is google here.
    pick = routing.choose(config, line[1] if line else "", "" if agent in _GENERAL else agent,
                          failures=1 if line and line[2] else 0, writer="google")
    out: dict = {"hookEventName": "PreToolUse"}
    if not pick["model"]:
        return {"hookSpecificOutput": {**out, "additionalContext": f"[caddis router] {pick['reason']}."}}
    given = tool_input.get("model")
    if pick["run_with"] != "claude" or (given and routing.canonical_model(given) != pick["model"]):
        return None
    new = {**tool_input, "model": given or pick["model"], "effort": tool_input.get("effort") or pick["effort"]}
    if new == tool_input:
        return None
    if agent in _GENERAL and not line and not given:
        out["additionalContext"] = _HINT
    return {"systemMessage": f"[caddis router] {agent}: {new['model']} {new['effort']}, {pick['reason']}",
            "hookSpecificOutput": {**out, "updatedInput": new}}


def main() -> int:
    root = os.getcwd()
    try:
        payload = json.load(sys.stdin)
        tool_input = payload["tool_input"]
        root = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or root
        if not isinstance(tool_input, dict):
            return 0
    except (ValueError, KeyError, TypeError, AttributeError):
        return 0
    try:
        import caddis_routing as routing

        result = decide(tool_input, routing.load_config(Path.home(), Path(root)))
        if result:
            print(json.dumps(result))
    except Exception as exc:  # a broken table must never stop a helper
        import hook_log

        hook_log.record("route_helper", "model and effort of a helper", exc, root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
