# {{PROJECT_NAME}} — Project Memory (canonical rules)

> **This is the canonical rules file.** Every coding agent reads it: Claude Code (via a one-line
> `@AGENTS.md` import in `CLAUDE.md`), OpenAI Codex CLI, and Antigravity (`agy`) all load `AGENTS.md`
> directly. `CLAUDE.md` is a thin shim — it imports this file and adds only Claude-native
> conveniences. **The laws and the harness are identical across agents;** only native conveniences
> differ. Keep durable project rules HERE, never in the shim.

## What this project is
{{PROJECT_DESCRIPTION}}

**Stack:** {{STACK_SUMMARY}}
{{STACK_REFERENCE_LINE}}

## The Laws (non-negotiable)
1. **TDD always.** No production code without a failing test first. Red → Green → Refactor. A behavior
   change must start with a failing test. Never write the test after the code and call it TDD.
2. **No absolute paths.** Resolve from file/project root. Portable always.
3. **No silent failures.** Specific exceptions, logged. Never swallow errors without a trace.
4. **Verify, don't assume.** Run the build/lint/test before claiming done. State what you ran.
5. **Honest status.** "Partially done, here's what remains" beats a false "done". Report failures
   with their output. If a step was skipped, say so.
6. **Stay in scope.** Do the phase's work and stop at its exit gate. Don't gold-plate.

## The Development Harness (how we work)
Every non-trivial change follows this loop. The **plan file is the durable spine** — it survives
session death, so progress is never lost to context limits.

```
1. PLAN      write a phased plan to .caddis/plans/<feature>.md
2. per phase:
   a. RED       write the failing test first   (TDD — see Law 1)
   b. GREEN     minimal code to pass
   c. REFACTOR  clean up, tests stay green
   d. VERIFY    run tests + lint; do heavy reads (audit, review, preflight) as a bounded,
                summarized step (Claude Code: dispatch a subagent that reports back)
   e. CHECKPOINT  update the plan's tracker → commit
3. END       update .caddis/relay.md so the next session resumes (read it first on resume)
```

### Context discipline (defense against context rot)
Anything that **reads a lot but writes a little** — codebase audit, review, preflight, test runs,
security scan — should run as a **bounded step whose only output is a conclusion**, not a raw dump.
Claude Code has subagents with their own context for exactly this; agents without a separate context
(Codex, agy) do the heavy read as a distinct step and summarize into the plan or a doc under
`.caddis/agent-docs/` before continuing. This is the primary defense against session overflow.

### Resuming a session
On a fresh session read in order: `.caddis/relay.md` (if present) → the active plan in
`.caddis/plans/` → its tracker. Codex has no startup hook and must read `.caddis/relay.md`
(the workstream index or active relay) on session start. The conversation is disposable;
these files are the truth.

## Always-active conventions
- **Commits**: Conventional Commits (`feat:`, `fix:`, `test:`, `chore:`). One logical change per commit.
- **Terse**: lead with the answer; results/code over prose.
- **Reuse**: Before writing new code, search for an existing function to reuse. Prefer the standard library or an installed package over new code or a new dependency.
- **Shared points**: Before changing a function, find all its callers. Fix the shared point, unless the callers need different behaviour.
- **Secrets**: never commit; keep env/config secrets git-ignored. Never print credentials.
- **Document frontmatter**: Every descriptive Markdown deliverable you write (plan, PRD, ADR, design doc,
  runbook, analysis, handoff) must open with a YAML frontmatter block:
  ```yaml
  ---
  type: plan|prd|adr|design|runbook|handoff|analysis|review|prompt|parking-lot|rca|todo|relay|comms|reference|note|phase-report|implement-review|phase-verdict|hub-spawn|advisory-context|phase-prompt|open-work
  status: draft|current|done|superseded
  feature: <feature-slug>
  creation-agent: caddis
  Original Author: <agent or human name>
  Creation Date: <YYYY-MM-DDTHH:MM:SSZ>
  Creating Model: <exact model ID>
  ---
  ```
  On update, add/refresh: `Last Author`, `Last Updated`, `Last Model Used`.
  Do NOT add frontmatter to: `relay.md`, `AGENTS.md`, `CLAUDE.md`, skill files, or agent config files.

## Where things live
| Need | Location |
|---|---|
| Reference-doc index (the meta-KB) — **read first** | `.caddis/kb/DOC-MAP.md` |
| **Environment facts — hosts, logins, repo locations, what a folder really is** | `.caddis/kb/environment-map.md` |
| Every UI page → endpoints → DB (frontend repos) | `UI_PAGE_GUIDE.md` |
| Active plans | `.caddis/plans/<feature>.md` |
| PRDs | `.caddis/prd/<feature-slug>.md` |
| **Anything to do LATER — defect, proposal, parked plan, idea** | **`.caddis/parking-lot/<slug>.md`** |
| Outbound asks only a human outside this repo can resolve | `.caddis/comms/` + its `register.md` |
| Standing prompts / drivers / specs handed to an agent | `.caddis/prompts/` |
| Review output (code-review, cross-review) | `.caddis/reviews/` |
| ADRs, design docs, runbooks | `docs/adr/`, `docs/design/`, `docs/runbooks/` (team-facing, not tool scratch) |
| Agent-produced docs (evals, reviews, debug) | `.caddis/agent-docs/` |
| Session resume doc | `.caddis/relay.md` |
| Per-area conventions | `src/AGENTS.md`, `frontend/AGENTS.md`, `tests/AGENTS.md` (as present) |

**`.caddis/` is the default home for working artifacts.** A plan → `.caddis/plans/`, a PRD →
`.caddis/prd/`, the KB → `.caddis/kb/`, a prompt/driver/spec → `.caddis/prompts/`, a review →
`.caddis/reviews/`. Interpret an unqualified reference ("write a plan", "save this prompt")
accordingly — never scatter these to the repo root or `.github/` (the latter is often a published/
synced tree in harness-authoring repos).

> **A repo created before the rename uses `.claudster/` instead.** Run
> `python "<home>/.caddis/bin/caddis_run.py" caddis_migrate_dir.py` (dry run; add `--apply`)
> to convert it — everything under `.caddis/` above is invisible to caddis until you do.

### Future work goes in ONE place
**`.caddis/parking-lot/` is the whole backlog. One item, one file.** If it is not there, it is not
on the backlog. Do **not** leave future work in a "things owed" section of a plan or `relay.md`, in
a KB note, in a chat reply, or in a new register file — those all look like a record and none of
them can be counted. File it with `/caddis:park`, or write it by hand with this frontmatter:

```yaml
type: parking-lot        # always
status: open             # open | doing | done | dropped  (closed vocabulary)
future: yes              # OPTIONAL. yes = committed. Absent or `no` = a candidate.
```

`status` and `future` answer different questions and must stay separate: where the item is in its
life, and whether we have agreed to do it. `python scripts/caddis_tidy.py --check` and the
`caddis_gate.py parking-lot` gate both fail on a non-conforming item, so this is enforced, not
advised. `--check` also fails on a plan whose Tracker is all done while its `status:` is still
active, and with `--commit-range BASE..HEAD` it reports violations only in the files that range
changed. One neighbour that is NOT the backlog: `/caddis:digress` parks an interrupted task on a
stack (`/caddis:catchup` pops it).

### Write environment facts down in the same turn
**If you learn a fact about the environment, write it to `.caddis/kb/environment-map.md` before you
use it.** A hostname, which login actually works, where another team's repo really lives, what a
folder actually contains, which port a service listens on.

A fact that exists only in a conversation is gone when that session ends, and the next session
cannot know it was ever said. One project paid for the same three facts repeatedly — ten minutes
lost to one SQL login **three separate times**, and a session that searched the filesystem for a
repository that lived in Gitea while the project's own docs cited a file inside it by path.

`relay.md` is not the place: it is current state and gets rewritten at every handover, so stable
facts drown in the churn. **Never record a secret** — record where the credential lives and which
account works, never the value.

### Doc discipline (the KB can't silently rot)
Read `.caddis/kb/DOC-MAP.md` first to find the right reference doc, then read it on demand. When you
add/rename/remove a route or a curated reference doc, update `UI_PAGE_GUIDE.md` / `DOC-MAP.md` in the
**same change** — `scripts/check_doc_coverage.py` runs at the pre-push gate and **blocks** on a missing
route or a dangling doc-map link.

## Conventions & resources (plain files — read whatever the agent)
- Per-area detail: `src/AGENTS.md`, `frontend/AGENTS.md`, `tests/AGENTS.md` (as present). Each folder's
  `CLAUDE.md` is a shim that imports its `AGENTS.md`.
- Reusable how-to: the caddis plugin's skills, invoked by name (e.g. `safe-cleanup`; `fastapi-dev` is in the optional caddis-extras plugin) — auto-triggered
  when a task matches; not a project file. Codex/agy read the skill markdown directly.
- Subagent briefs reusable as checklists: `.claude/agents/{tester,code-reviewer,preflight}.md`
  (if vendored under `.claude/`, else provided by the caddis plugin).
- Commands as runnable procedures: `.claude/commands/{feature-plan,tdd,prd,handoff}.md`
  (if vendored under `.claude/`, else provided by the caddis plugin).
- Commits: Conventional Commits. Terse output. Never commit secrets.
