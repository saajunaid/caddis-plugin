---
name: handoff
description: End-of-session handoff — capture exact state so the next session resumes with zero re-discovery
---

# /handoff — stop cleanly, write the resume doc

You are ending a work session. Produce/refresh this workstream's resume doc (`.caddis/relay/<name>.md`) so the next session
(you, a future you, or another agent on any tool) can resume immediately. This is the anti-context-rot checkpoint.

Several sessions to close together? Run `/caddis:fleet-close` in one of them instead; it asks each session to run this
command and collects one restart sheet.

## Step 0 — is this a shared checkout?
Another session may have uncommitted edits in this checkout. A handoff that commits here can carry
them into its commit, so check first, before Step 1.

1. Write this session's own files to a temp file: copy the list under `## Files changed this session`
   in `.caddis/session-state/<session-id>.md` (the `` - `path` `` lines can be copied as they are).
   No state file or no list means an empty file.
2. Run:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_checkout_guard.py" shared --root . --own-files <temp-file>
   ```
   It prints `SHARED: yes <reason>` or `SHARED: no` and exits 0. It says yes when the root `AGENTS.md`
   has a line `Shared checkout: yes`, or when `git status` lists a path this session did not change.
   Files that caddis writes itself (the generated index `.caddis/relay.md`, `*.jsonl` logs, locks and `.bak`
   copies in `.caddis/`) never count as another session's change.
3. **On `SHARED: no`,** do the steps below as written.
4. **On `SHARED: yes`,** write NO tracked file in this checkout. Run:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_docs_pr.py" start --repo .
   ```
   It makes a new worktree from `origin/<default>` on a `docs/handoff-<utc>` branch and prints
   `WORKTREE: <path>`. That worktree is this session's only; no other session's edits can enter it.
   **If the repo has no `origin` remote,** it exits 3 and prints
   `no remote: commit explicit paths in place (git add <named files>; git commit)`. A docs PR needs a
   remote, so skip the worktree path: name each file this session changed, `git add` those files only
   (never `-A` or a directory), commit them, and leave every other dirty path alone. The tool commits nothing
   itself. Then do the steps below as written, in this checkout.
   Then, in the steps below:
   - Step 1: tell the `knowledge-transfer` subagent to edit files ONLY under the `WORKTREE:` path.
   - Step 3, point 4: make the plan's Tracker edit in `<worktree>/.caddis/plans/<feature>.md`, and write
     any new parking-lot item under `<worktree>/.caddis/parking-lot/`, not in this checkout.
   - Step 4: run the tidy in the worktree (`--repo-root <worktree>`), never in this checkout. With no
     worktree (no remote), skip it (report `skipped: shared checkout`).
   - Step 6b: skip `session_state.py prune` (report `skipped: shared checkout`).
   - Step 6c: run `--reindex` in the worktree (it edits the tracked `DOC-MAP.md`).
   - Step 6d: runs as written. It never writes a file in this checkout; it only removes worktrees and
     scratch folders this session recorded.
   - The relay stays in this checkout: `.caddis/relay/` is local and gitignored.
   After Step 6c, run:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_docs_pr.py" finish --worktree <path> --title "docs(handoff): <name> session notes" --body "Handoff doc edits from a shared checkout."
   ```
   It commits only the worktree's changed files, pushes, opens a PR, and prints `PR: <url>` and one
   `FILE: <path>` line per file (or `PR: none` when nothing changed). It always removes the worktree, and
   it never merges. On a failure it prints `PATCH: <path>` with the edits; report that path. Put the
   `PR:` line and the file list in your final report, under `Docs PR needed:`.

## Checklist
The handoff is a fixed checklist. Every row ends as `done`, `skipped: <reason>` or `failed: <error>`, and
Step 8 prints all 12 in this order. Never drop a row from the report, even when its step did not apply.

| # | Row | What it is | Shared checkout (Step 0) |
|---|---|---|---|
| 1 | `knowledge-transfer` | Step 1: the selective capture | edits only in the Step 0 worktree |
| 2 | `plan-tracker` | the plan's Tracker row (Rules) | edit in the Step 0 worktree |
| 3 | `relay` | Step 3: the relay, written from scratch with current state only | the relay is local; runs |
| 4 | `tasks-file` | Step 3c | runs |
| 5 | `kb-index` | Step 6c: refresh the KB index | in the Step 0 worktree |
| 6 | `violations-report` | Step 6c: report standing violations, each with a one-line fix command | runs (report only) |
| 7 | `usage-record` | Step 6b: `session_state.py usage` | runs |
| 8 | `tidy-apply` | Step 4: `caddis_tidy.py --apply --only` this session's own finished artifacts | in the Step 0 worktree; no worktree: `skipped: shared checkout` |
| 9 | `state-prune` | Step 6b: `session_state.py prune` | `skipped: shared checkout` |
| 10 | `prune-list` | Step 6b: `caddis_tidy.py --prune --temp`, list only | runs (lists, never applies) |
| 11 | `handover-check` | Step 5 | runs |
| 12 | `own-cleanup` | Step 6d: `caddis_created.py cleanup --apply` removes this session's merged, clean worktrees and scratch folders; lists the rest with a reason | runs (only this session's recorded worktrees and scratch) |

`state-prune` runs only on `SHARED: no`; `tidy-apply` writes in this checkout only on `SHARED: no` and off the
default branch (Step 4). Handoff never runs a bare `caddis_tidy.py --apply` (it exits 1) nor `--apply --all`, and never runs
`caddis_tidy.py --prune --apply` on its own, in any checkout (nor `--prune --temp --apply`); only the user can ask for it (Step 6b). In a
shared checkout the report also lists every tracked file Step 1 changed, under `Docs PR needed:`.

## Checkpoint (mid-phase, between cards)
The handoff has two tiers. The **full** tier is this whole command. The **checkpoint** tier is a cheap
mid-phase handoff: two script calls, about 3 model calls. It writes the relay and the tasks file and prints
the RESUME block. The next full handoff does the rest.

**When to checkpoint.** At a card end (or a task end), when one of these is true:
- The context_size hook printed the 200k warning, and 2 or more cards are left in the phase. When 1 card
  or less is left, finish the phase and run the full handoff instead.
- The hook printed the stop line (280k on a 1M window). Finish the current card and start no new card.
  Checkpoint at the first moment no agent or background command runs.
- You stop for more than 1 hour and the conversation is over 100k tokens.

**In a wave** (`/caddis:implement`, "Waves"), the card end is the safe point (rule 4): no child runs, and
each finished child is recorded. Checkpoint only there, and never `/clear` while a child runs. The relay
lists each wave member's phase, worktree, branch, last commit and next card.

**When not to checkpoint.** Run the full handoff, or do what the refusal says:
- A headless session (`CADDIS_HEADLESS` set). The script refuses (exit 1):
  `CHECKPOINT: refused headless: return BLOCKED with your state`. An Agent-tool subagent also never runs
  it; it returns `BLOCKED: <cards done, commits, next card>`.
- The coordinator's relay. The script refuses (exit 1): `CHECKPOINT: coordinator: run /caddis:handoff`.
  It also refuses when it cannot run the coordinator check:
  `CHECKPOINT: cannot tell if <name> is the coordinator relay (<why>): run /caddis:handoff`.
- A fleet close (`FLEET CLOSE from <coordinator>`). Always run the full handoff with `--fleet` (Step 9).
- An agent or a background command still runs. Finish without `--idle` refuses (exit 1):
  `CHECKPOINT: wait until no agent or background command runs`.

**Facts first.** Before the checkpoint, add any missing facts to the session facts file. One line each for
a decision, an owner answer, a PR number with its SHA, and the next step:
`python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_facts.py" add --session-id <session-id> --kind <decision|owner|pr|path|next|fact> "<text>"`
(Source checkout: `claude-harness/scripts/caddis_facts.py`.) A compaction can come before the checkpoint, and
the facts file is what the next context reads back.

**The two commands.**
1. **Prepare.** It reads the relay hash before you compose the new relay:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_handoff.py" checkpoint --session-id <session-id> --plan <plan> --phase <N>
   ```
   (Source checkout: `scripts/caddis_handoff.py`. Add `--name <name>` when you know the workstream.) It
   prints `workstream:`, `relay:`, `hash:`, `shared:`, `tasks:`, `budget: 4000`, `format:`, `learnings:` and `next:`.
   A `CHECKPOINT WARNING` line means the tasks file kept open rows that this session's task list lacks: read it.
2. **Finish.** Write the new relay to a temp file with the Write tool (never a heredoc). Then run the
   `next:` command as printed. Replace `<tmp>` with the temp file path. Set `--kt` to `done` or
   `skipped:<reason>`. Keep `--idle` only when no agent or background command runs.

**What you write.** Only three things; the script does the rest:
- **The relay text.** Use the Step 3 format. It holds the current state only, and the Done-pruning rules
  (Rules) apply. `## Next step` names the next card exactly. Keep it under 4,000 characters.
- **The Tracker Edit.** Set the phase's Tracker row to `in progress` and name the last card done. Finish
  fails row 2 when the row does not say `in progress`. Do not commit the plan file: finish prints
  `plan file modified, not committed`, and a "no stray files" card check exempts the plan path. In a
  shared checkout (Step 0), make no Tracker edit: finish prints row 2 as
  `skipped: shared checkout (card state is in the relay)`, so the checkpoint changes no tracked file.
- **The capture decision.** Do the Step 1 capture and write it in the relay's `## Learnings captured`
  section: one `capture: <n> routed` line and n lines `- <kind>: <one line> -> <store>: <target>`, or
  `capture: none -> <reason>`. The kinds are only `decision`, `root-cause`, `workaround` and `owner-rule`
  (not `fact`). The stores are only `memory`, `kb`, `agents-md` and `park`. Prepare prints this as its
  `learnings:` line. Then pass `--kt done` when the `knowledge-transfer` agent ran, else `--kt skipped:<reason>`.
  Finish runs `caddis_fleet.py capture-check` on the draft first.

**What finish prints.** `=== CHECKPOINT CHECKLIST ===` with the same 12 rows as Step 8, in the same order.
Rows 6, 8, 9, 10 and 12 print `skipped: checkpoint tier`. Row 5, `kb-index`, prints `done` after
`check_doc_coverage.py --reindex` when `git status` shows a changed `.caddis/kb/` file. Else it prints
`skipped: no KB note changed`. In a shared checkout it prints
`skipped: shared checkout (reindex in the docs-PR worktree)`. After `relay written:` finish prints
`capture: <summary>`. Then it prints the RESUME block (Step 9), followed by one last line:
`tasks: <saved>/<open in store>` (or `CHECKPOINT WARNING: tasks: <saved>/<open in store> (<k> carried) - check before /clear` on a mismatch, or `tasks: <saved> saved (no task store on this harness)` when there is no store). Print the RESUME block as it is, with both labelled copy blocks and their labels unchanged, and that `tasks:` line, then ask the owner for `/clear`. Add `--new-name` to the finish only when the owner asks for a new
session name.

**When finish fails** (exit 1):
- `CHECKPOINT: no capture decision` and `CHECKPOINT: --kt must be done or skipped:<reason>`: the relay is NOT
  written and its hash did not change. Fix the draft (Step 1) or the `--kt` value, then run the same finish
  command again.
- `CHECKPOINT: row 3 relay failed`: the relay is NOT written. A peer changed the relay after prepare: the
  script prints the diff and writes nothing. Run prepare again for the new hash, merge by hand, and finish
  again. Never force it.
- `CHECKPOINT: row 3 relay failed` after `relay rejected: <n> open item(s) of the stored relay are gone`: name
  each listed item again in the draft (Done, a parking-lot slug, or where it moved) and run the same finish
  command. To drop one on purpose, add `--allow-dropped "<reason>"` to the finish command. Do not call `put`
  yourself: finish runs the rows after it.
- `CHECKPOINT: handover-check failed`: the relay is written, but it names a missing path or is over 4,000
  characters. There is no RESUME block. Fix the relay, then run prepare and finish again.
- `ERROR after relay write: <reason>`: the relay is written (`relay written:` names it), but a later step
  failed. Finish prints the RESUME block when it can. When there is none, resume from the relay path; do not
  write the block by hand.

## Step 1 — selective capture FIRST (knowledge-transfer)
**Before** any resume prompt (checkpoint or full handoff), and before you gather git signals or write
relay.md, list what this session found that matters later: owner decisions, root causes, workarounds and
owner rules. Capture only what matters. When nothing needs capture, say why.

- **Route each item** with this table:

| Store | What goes there | How |
|---|---|---|
| `memory` | An owner preference or rule that holds across repos | One Claude Code memory file and its `MEMORY.md` line. agy and Codex have no memory folder: they route it to `kb`. |
| `kb` or `agents-md` | A root cause, workaround or repo rule the next agent in this repo needs | Dispatch the `knowledge-transfer` subagent. It writes `.caddis/kb/<note>.md` or the right AGENTS.md. |
| `park` | A decision or follow-up that needs work later | `/caddis:park` |

- **Check or standard?** For a mistake this session made or caught: a mechanical mistake (a wrong path, a missing flag, a format slip: a script can detect it) gets a deterministic check. Route it to `park` as a check or hook request (`/caddis:park --harness` when the check belongs in caddis). A judgement call gets a standard: route it to `kb` or `agents-md`. Write a standard only for what a check cannot catch.

- **Trigger (default ON):** if this session's `git diff` touched any code or config, OR you debugged
  anything / proved a non-obvious behavior → you **MUST** dispatch the `knowledge-transfer` subagent first.
- **Skip ONLY if** the session was purely read-only, design/planning, or discussion — nothing was built,
  fixed, or proven. When in doubt, dispatch. "I already wrote some docs by hand" is **not** a reason to
  skip — the subagent routes/consolidates across the right files and catches what you'd miss.
- The subagent writes durable findings (root causes, workarounds, constraints, rejected approaches) into the
  right AGENTS.md (the canonical rules file) / instructions / runbooks. Docs only — never code.
- **Facts file (full handoff).** Run `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_facts.py" show --session-id <session-id>`.
  Move each lasting fact into the relay, the parking-lot or the KB. The facts file is machine-local and
  git-ignored, so a fact left only there is lost on another machine.
- **The KB index must follow a changed KB note.** The full tier reindexes it in Step 6c. The checkpoint does
  it in row 5. By hand, run `/caddis:kb`.
- **Record the result** in relay.md's `## Learnings captured` section: the `knowledge-transfer:` line, then
  ONE capture line. Write `capture: <n> routed`, followed by n lines
  `- <kind>: <one line> -> <store>: <target>`. The kind is `decision`, `root-cause`, `workaround` or
  `owner-rule`. Or write `capture: none -> <reason>`, where the reason has 3 or more words. Put no backticks
  around targets.
- **Every line in `## Learnings captured` that starts with `- ` must be a routed line in this exact format.**
  Else the relay is refused (`bad routed line`). Put free-form bullets in another section.
- **Shared checkout (Step 0):** write to `memory` at any time. Write `kb`, `agents-md` and `park` items only
  in the Step 0 worktree.
- `resume-block` (Step 9) and the checkpoint finish refuse a relay without a valid capture line.

## Step 2 — gather verified signals (don't guess)
```
git status --short
git branch --show-current
git log --oneline -5
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_inventory.py"          # what EXISTS — do not compose this from memory
```
Then read the active plan in `.caddis/plans/` (falling back to legacy `.github/plans/` if present) and its tracker.

**Read the inventory before writing anything.** It enumerates plans, PRDs, prompts, handoffs, KB
notes, the parking-lot backlog, open comms, every script and its purpose, and any generated artefact
committed before its generator last changed. Paste the parts a next session needs; do not retype
them from memory.

**Why this step is mechanical.** A handover used to be composed from what the outgoing session
remembered, so it was only ever as complete as that memory. Bringing one successor session to a usable state took
nine corrective round trips and the user caught six of them — including *"the handover listed no
reports, documents, KB notes or scripts"*. None of those are judgement calls; every one is a
directory listing. An agent recalls **what it did**; a generator enumerates **what exists**, and
those are different sets. Your judgement is still needed for what matters and what to do next —
that half cannot be derived and is the only half you should be writing.

**Crash / interrupted-work check.** Cross-check the tracker against `git status` + `git log`: if a phase is
marked in-progress but has **uncommitted changes** (work left mid-flight), or a phase is marked done with
**no commit** to back it, the last session was interrupted. Say so explicitly in `## Next step` ("resume
mid-phase N — `<files>` left uncommitted; re-run its tests first") so the next session doesn't assume a
clean phase boundary and lose or double-do the work.

**Digression check.** If this session abandoned a mid-flight plan for a *different* one (relay.md or the
tracker shows plan A in progress, but the work moved to plan B), suggest the user run `/digress` to park
plan A on the workstream stack — so its exact resume point survives and `/catchup [name]` can pop it back later.

## Step 2b — was any of it the harness?

<!-- shared:harness-friction-question — keep byte-identical across commands; a test pins it -->
**One question, asked here because here is where you are already reflecting.** The observations
that reach caddis today are the ones someone happened to recall days later — so small, frequent
friction never arrives, which is exactly the friction worth fixing.

If a command was awkward, a gate fired wrongly, a doc sent you the wrong way: park it against the
harness, not this repo.

```
/caddis:park --harness <what was awkward, and what you expected>
```

Nothing to say is the normal answer. Say nothing and move on — this must not become a ritual.
<!-- /shared:harness-friction-question -->

## Step 3 — write the resume doc (overwrite) with exactly these sections
Write the relay from scratch with the current state only. Never append to the old text. The relay has a
4,000-character budget (`caddis_budget.py`), and `put`/`write` refuse a longer relay. `.caddis/relay/` is
git-ignored, so git keeps no history of it: before you rewrite a long relay, copy it to
`.caddis/relay/<name>.md.bak`. Keep any other note in `.caddis/relay/` under the same 4,000 characters (the
budget covers every `*.md` file there); put a longer note elsewhere, for example under `.caddis/kb/`.

> **Where to write:** this session's own workstream relay, `.caddis/relay/<name>.md`, through the
> locked script — never with a plain file edit, which would skip the conflict check. `.caddis/relay.md`
> is a generated index of all workstreams; do not write it by hand.
>
> Your session id is printed at session start as `[caddis] this session's id: <id>`; use it for
> `session_id` and `--session-id`. Never guess one: a wrong id disables session matching.
>
> 1. **Name the workstream.** First run the coordinator check of Step 9. When it says this session is the
>    repo's coordinator, `<name>` is the config's `relay`: do not run `resolve` and do not ask. Else name it
>    from the active plan's `feature`, else the branch (the script prints nothing
>    on the default branch with no plan — run `caddis_workstreams.py list` (`python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_workstreams.py" list`) to show existing workstreams, then ask the user which one to use or for a short name):
>    `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_workstreams.py" resolve --plan <feature> --branch <branch> --default-branch <main>`
> 2. **Legacy repo:** if `.caddis/relay.md` exists and does not start with
>    `<!-- caddis-workstream-index-v1 -->`, or an old `/digress` stack `.caddis/workstreams.json`
>    exists, run `caddis_workstreams.py migrate-legacy` once first.
>    It backs up the old file and stops without deleting anything on a conflict; report a conflict
>    to the user and stop.
> 3. **Read the stored version's hash** before you compose: `caddis_workstreams.py hash <name>`
>    (prints `none` for a new workstream).
> 4. **Place every open item in its store (the 3-store model).** An open item lives in the store that
>    matches how long it lives:
>    - **This session's own tasks:** the native task list. Step 3c saves it to
>      `.caddis/relay/<name>.tasks.md`, a snapshot that the next handoff replaces. It is never a backlog.
>    - **An item that must outlive the next handoff** (an owner decision, deferred work, a watch item):
>      file it with `/caddis:park`, once, and name its slug in the relay's `## Open questions / blockers`.
>      Park only work we will do later (`park.md` Step 1). A parking-lot file is tracked, so in a shared
>      checkout (Step 0) write it in the Step 0 worktree.
>    - **The order of work:** the plan Tracker and the roadmap (below). Set the Tracker row of each phase this
>      session finished (Rules).
>    The `.caddis/open-work.md` and `.caddis/todo-list/` stores are retired. Never write them. A repo that
>    still holds an old file keeps it as its own document; caddis no longer reads or writes it.
>    **Order of work:** when the repo has a roadmap (`caddis_roadmap.py list` prints a slug), the
>    roadmap on origin is the order of work. Write the relay's "Next step (exact)" as
>    `next: top open item of roadmap <slug> (caddis_roadmap.py status --roadmap <slug>)`. Never copy a
>    list of open items into the relay.
> 5. **Write** the relay below to a temp file, then
>    `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_workstreams.py" put <name> <temp-file> --require-status --expected-hash <hash>`.
>    It refuses a relay whose last line is not a valid status line (see "Programme triggers" below).
>    It also refuses a relay that drops an open item of the stored one: an `## Open questions / blockers`
>    line, or a Next step line that names a PR, a path or a `bot:` name, that the new relay no longer
>    names. Name each item again: in `## Done` if finished, as a `/caddis:park` slug if it must outlive
>    this handoff, or where it moved. Use `--allow-dropped "<reason>"` only to drop an item on purpose; the
>    reason is required and is printed with the dropped lines. A line that only says there is nothing open
>    (`None.`, `(none)`, `Nothing blocking.`, `No open questions.`) is no item; text after such a first
>    sentence still is.
>    Exit 1 also means another session changed the relay since step 3: it prints the diff and writes
>    nothing. Show the diff, merge by hand, and retry with the new hash. Never force it.
> 6. **Refresh the index:** `caddis_workstreams.py render-index --session-id <id> --branch <branch>`.
>
> (Source checkout: `scripts/caddis_workstreams.py`.) A repo still on the pre-rename `.claudster/`
> won't see this relay until it's converted — `python "<home>/.caddis/bin/caddis_run.py" caddis_migrate_dir.py` does that
> (dry run; add `--apply` to convert).

```markdown
---
type: relay
workstream: <name>
branch: <branch>
plan: <plan file name, or empty>
session_id: <session id>
generated:
  by: <model>
  at: <ISO time>
---

# Relay — <feature>
**Updated:** <ISO timestamp>

## Current workstream
<Active plan path + which phase. One line on the goal.>

## Done (this session / across sessions)
- <evidence-backed bullet — cite file/commit, only what's actually complete>

## Next step (exact)
<The single next action. Include the command/phase. Add a fallback if blocked.>
Executor: <chosen per item, never one fixed worker: `session` (this session does it) or a named worker (a one-off agy run, a subagent or a named session), e.g. `PP5 -> agy run; PP6 -> session`. `bot:wave` is retired (20 Dec 2026). Never leave it out: "dispatch via a worker" was once lost in a handoff.>

## Read first on resume
Paths are relative to the repo root.
- `<path>` — why it matters
- `.caddis/plans/<feature>.md` — the plan + tracker

## Validation state
<Commands run this session and their result: pass / fail / not-run. Be honest.>

## Open questions / blockers
<Decisions needed, ambiguities, anything unverified. "None" if truly none. An item that must outlive the
next handoff is filed with `/caddis:park`: name its slug here, never copy its text.>

## Learnings captured
knowledge-transfer: <✓ ran → files written | ✗ skipped → reason>
capture: <n> routed | none -> <reason of 3 or more words>
- <decision|root-cause|workaround|owner-rule>: <one line> -> <memory|kb|agents-md|park>: <file, path or slug>
<Every "- " line in this section must be a routed line in this exact format. Put other bullets in another section.>

## Resume prompt
\`\`\`
Read .caddis/relay/<name>.md, then the plan it points to. Continue from <phase/step>. Next action: <exact>.
Load every open row of .caddis/relay/<name>.tasks.md with TaskCreate (subject unchanged), then run: python "<home>/.caddis/bin/caddis_run.py" caddis_handoff.py verify-resume --name <name>
\`\`\`
(Keep the `Load every open row` sentence only when Step 3c wrote `.caddis/relay/<name>.tasks.md`.)
(A script command in the prompt is written `python "<home>/.caddis/bin/caddis_run.py" <script> ...`, never the expanded plugin path: see Rules.)

STATUS: <CONTINUE | OWNER-GATE <P>-OG<n> | BLOCKED <owner> | FAILED <reason>>
```

## Programme triggers

Small work that does not meet a trigger skips its block.

**Trigger: Always.** The relay ends with a status line, the last non-empty line, and it is exactly one of `STATUS: CONTINUE`, `STATUS: OWNER-GATE <P>-OG<n>`, `STATUS: BLOCKED <owner>` or `STATUS: FAILED <reason>`. An OWNER-GATE needs its gate id: an upper-case plan prefix (letters, digits, hyphens), `-OG` and a number, such as `P2-OG1` or `UAT-OG3`. A bare `STATUS: OWNER-GATE` is refused, because the hub inbox and the roadmap runner route the gate by its id. The relay also needs a heading that starts with `## Next`: the dropped-item check reads it, so `put --require-status` refuses a relay without one. In Step 3, point 5, write the relay with `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_workstreams.py" put <name> <temp-file> --require-status --expected-hash <hash>` instead of `write` (in short: put --require-status), with the same hash Step 3 read, so a peer's newer relay is never overwritten. It rejects a relay with no valid status line, and renders the index.

## Step 3c - Save the open tasks
The task list dies with the session unless it is saved. Write this session's open tasks beside
the relay:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/session_state.py" tasks-file --session-id <session-id> --relay <name> --root .
```
It reads Claude Code's task store, `<config>/tasks/<session-id>/*.json` (`<config>` is `CLAUDE_CONFIG_DIR`,
else `~/.claude`), which holds every task of the session however long or resumed. It keeps every task that is
not `completed` or `deleted`, ordered by id, and prints `[TASKS] <n> open task(s) -> <path>` or
`[TASKS] none open` (with no open task it deletes an old `.caddis/relay/<name>.tasks.md`), followed by
`[TASKS-COUNT] saved=<n> store_open=<m|-> carried=<k> source=<store|list|transcript|items>` for the checkpoint
tail. Only when the store is missing does it fall back to the `## Tasks` table of
`.caddis/session-state/<session-id>.md`, rebuilt from the transcript tail. The tail loses tasks created early in
a long session (9 Dec 2026: 9 open tasks became 2 rows), so the store always wins. The state file is in the
folder the session started in; if that is not the work repo, add `--state-root <start folder>` (the tasks file
still goes under `--root`). A missing state file prints the path it tried.

**It never shrinks the open list silently.** An open row of the old tasks file whose subject is not in this
session's task list (open or closed) is kept, marked `(carried; not in task store)`, and listed in
`CHECKPOINT WARNING` lines. A row this session closed is dropped. If a carried row is still open, load it with
`TaskCreate` (subject unchanged). If it is done, close it with a reason:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/session_state.py" tasks-close --relay <name> --row <old #> --reason "<why>"
```
When a carried row is `completed` in a recent session's task store, the warning prints a hint line with that
`tasks-close` command; it never drops the row by itself. An empty task store (a compact or fork can start a new
session id) prints a `CHECKPOINT WARNING` and does not empty the old file. When a tasks file exists, the
relay's resume prompt must hold the sentence
`Load every open row of .caddis/relay/<name>.tasks.md with TaskCreate (subject unchanged), then run: python "<home>/.caddis/bin/caddis_run.py" caddis_handoff.py verify-resume --name <name>`:
Step 5 blocks a relay whose tasks file exists and is not named. The Stop hook also checks a resumed session's
task store against the file and prints a miss on the next prompt. If you wrote the relay before running this,
rewrite it with Step 3, point 5.

**On agy and Codex, keep the `caddis_task_*` list live from the start of the session.** On agy, call the
`caddis_task_*` MCP tools (`caddis_task_create`, `caddis_task_update`, `caddis_task_list`) and pass
`workstream: <name>` on every call: with none, rows go to `default.tasks.md`, which no resume prompt names. On
Codex, call the `scripts/caddis_tasks.py` CLI of the installed plugin (use its plugin script path; whether
`caddis_run.py` reaches that folder is unverified; source checkout: `scripts/caddis_tasks.py`):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tasks.py" --repo . --workstream <name> create --subject "<text>"
```
Each call writes `.caddis/relay/<name>.tasks.md` at once (a 9-column table), so the file is complete at handoff,
and a session that ends without a handoff loses nothing. `tasks-file` counts the live list as saved
(`[TASKS] caddis_task_* list <path>: <n> open, kept live; nothing to merge`, `[TASKS-COUNT] ... source=list`).
Add an open item for another worker with `[executor: <worker>]` at the start of its subject. (agy's Stop hook
cannot rebuild the list from its transcript, and Codex has no Stop hook.)

**A Claude Code session that resumed such a list** runs `tasks-file` as usual. It sees the `caddis_task_*` list and
updates it (`[TASKS] caddis_task_* list <path>: <n> updated, <n> added`): rows match by subject, a new open task is
added, and a row this session never loaded is kept. If it prints `[TASKS] skipped`, the checklist row says
`skipped` and the tasks were not saved: say so in the relay.

**On a resume in agy or Codex**, convert a 3-column tasks file to the live `caddis_task_*` list in place, then
run `verify-resume`:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tasks.py" --repo . --workstream <name> adopt
```
`adopt` keeps open rows with their old ids, drops closed rows, and is a no-op when the file is already a
`caddis_task_*` list. Then run `verify-resume --name <name>`. Before creating new tasks, run `caddis_task_list`
(or `caddis_tasks.py --repo . --workstream <name> list`) so you do not create duplicates.

**Fallback (`--items`) — only when neither `TaskCreate` nor `caddis_task_*` / `caddis_tasks.py` can run.** Write
the open items to a JSON file in your scratch folder (`{"subject": "...", "status": "pending|in_progress|blocked|done", "executor": "session|<worker>"}`; the executor is chosen per item, and `done` items are dropped):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/session_state.py" tasks-file --relay <name> --root . --items <json file>
```
It writes the 3-column `.caddis/relay/<name>.tasks.md` table (`[TASKS-COUNT] ... source=items`). The executor
rides in the Subject as `[executor: <who>]`, so every reader (`/caddis:catchup`, `/caddis:fleet-open`) sees it.
Keep the resume sentence above word for word.

## Step 4 — tidy finished artifacts
Flip a prompt's or parking-lot item's frontmatter `status:` to `done` (or `superseded` / `dropped`) only if
this session actually finished it — that is your judgment call. The script sets a plan's `status: done` by
itself only when every `## Tracker` row is `done`. In a shared checkout (Step 0), make the `status:` flip in
the Step 0 worktree copy, never in this checkout.

**Close only this session's own artifacts.** On 2026-11-07 a bare `caddis_tidy.py --apply` here moved and
staged 5 finished items that other sessions owned. A bare `--apply` now exits 1; never pass `--all` here (that
is the owner's sweep).

1. List this session's own finished artifacts from the Step 0 own-files temp file (in a shared checkout, add
   `--root <worktree>`):
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_handoff.py" tidy-targets --own-files <temp-file>
   ```
   It prints one repo-relative path per line: each top-level plan, prompt or parking-lot item in this
   session's own files that tidy would move or holds for open Tracker rows. Another session's finished item
   is never printed. **If it prints
   nothing,** row 8 is `skipped: this session closed no artifact`; go on to the `mentions` check below. The
   own-files list holds only the last 12 files this session edited, so an item may be missing; it then stays
   in place, and the SessionStart nudge still lists it. That is the safe side.
2. Pick the checkout to run in:
   - **Shared checkout, Step 0 made a worktree:** the worktree, where this session made its status flips.
     The Step 0 `finish` commits the moves in the docs PR. No worktree (no remote): skip, row 8 is
     `skipped: shared checkout`.
   - **`SHARED: no` and this checkout is on the default branch** (`git branch --show-current` equals
     `<default>`: `git symbolic-ref --short refs/remotes/origin/HEAD` with the `origin/` prefix removed):
     never leave staged moves here, where any session's next commit takes them. Work in a docs-PR
     worktree, in this order. Each step runs only when the one before it succeeded:
     1. List only what tidy can move now (no held plan, no collision; those stay here, untouched, and the
        point 1 list still reports them):
        `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_handoff.py" tidy-targets --own-files <temp-file> --movable`.
        If it prints nothing, row 8 reports the point 1 list and no worktree is made.
     2. `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_docs_pr.py" start --repo .` prints `WORKTREE: <path>`.
     3. The worktree comes from `origin/<default>`, so it lacks this session's local status flips. Copy the
        movable paths into it (`CARRIED: <path>` per file). `carry` only copies: it never changes this checkout.
        If one copy fails, it puts the worktree back and exits 1.
        `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_handoff.py" carry --to <worktree> <path> [<path> ...]`
     4. Run tidy (point 3) with `--repo-root <worktree>` and the same paths.
     5. Read the branch name with `git -C <worktree> branch --show-current`, then open the docs PR:
        ```
        python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_docs_pr.py" finish --worktree <path> --title "docs(tidy): move finished artifacts to done/" --body "Handoff Step 4: this session's own finished artifacts only."
        ```
        Report its `PR:` line (or `PATCH:`).
     6. Only after `finish` printed `PR: <url>`, restore those paths in this checkout:
        `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_handoff.py" release --branch <branch> <path> [<path> ...]`.
        It fetches the branch and restores a path only when the branch holds its moved copy in `done/` with the
        same content; it prints `released: <path>` or `kept: <path> (<reason>)`. Report each `kept` line.

     **If `carry`, tidy or `finish` fails, do not run `release`:** this checkout still holds every edit. Still
     run `finish` after a failed `carry` or tidy, because it removes the worktree (with no change it prints
     `PR: none`; a PR it opens holds only this session's copied edits). Row 8 is then `failed: <step>`.
     **If `start` exits 3 (no remote), do not run tidy in this checkout:** row 8 is
     `skipped: no remote; moves not staged on the default branch`. Print the dry run, which changes nothing:
     `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tidy.py" --repo-root . --only <path> [<path> ...]`.
   - **Otherwise** (a feature branch): this checkout.
3. Run tidy with every printed path after `--only` (`<checkout>` is `.` or the worktree path):
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tidy.py" --repo-root <checkout> --apply --only <path> [<path> ...]
   ```
4. **After a run in this checkout,** the moves are staged, not committed. Tidy prints one
   `STAGED: <old> -> <new>` line per move and the exact pathspec command
   `git commit -m "chore(tidy): ..." -- <old> <new> ...`. Show those lines and tell the user: commit the moves
   with that command (it commits only those paths), or undo each one with `git mv <new> <old>`. Never leave
   them staged on the default branch.

(Both scripts fall back to `scripts/` from a source checkout.) **If a script is missing, or `tidy-targets` is
unknown (an older install), skip this step** — it degrades open, same as the other machine gates; an older install must not
be blocked by a script it does not have. Include the tidy report in your output. A **collision**
(`done/<name>` already exists) is reported by the script, not fatal — surface it, do not fail the
handoff over it. Exit 2 means a plan is held because its Tracker still has open rows (`held (open Tracker rows): ...` lines, from Phase 3): show those lines; finish, park (`.caddis/parking-lot/<file>.md` in the row) or mark the rows `dropped: <reason>`, or set the plan status back. Do not fail the handoff over it.
Exit 1 with `the index already holds staged changes` means tidy moved nothing: row 8 is
`failed: index holds staged changes`. Report the paths; never unstage or commit them yourself (they may be
another session's). A file `--only` names moves even with an uncommitted edit (this session's status
flip): tidy stages its working copy at the new path. Only an `--all` sweep skips files with uncommitted edits.

After step 4, for each item this session closed (a phase `<plan>#<n>`, a plan slug, or a parking-lot slug), run `mentions` to check whether another relay's Next step still names it:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_workstreams.py" mentions --item "<item>" --except <name>
```
Print a `WARNING:` line per hit (`WARNING: relay <other> still names closed item <item> in its Next step`). Never edit another workstream's relay (`caddis_workstreams.py mentions` only reads).

## Step 5 — check the handover you just wrote

```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_gate.py" handover-check --doc .caddis/relay/<name>.md --max-chars 4000
```
(falls back to `scripts/caddis_gate.py` in a source checkout; degrades open when the script is
missing.) **Run it in the repo the handover is about** — a handover describing another repo will
report that repo's paths as missing, which is the tool being right about the wrong question.

It fails when the handover names a file that does not exist. The incoming session has **no other
source** for those paths, so it cannot tell a typo from a real file: one live handover sent an
incoming session looking for a prompt that was never written. Fix what it lists, then re-run.

It also notes any generated artefact committed before its generator last changed. That is advisory,
not blocking — but do not quote a report the note names without rebuilding it first.

## Step 6b — record usage and tidy session state
The Stop hook only writes the session-state file. These two used to run on every turn; they run
here, once:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/session_state.py" usage --session-id <session-id>
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/session_state.py" prune
```
`usage` finds this session's transcript by its id and appends one token-and-skill record to
`.caddis/usage-log.jsonl`, which `/usage-review` reads. Pass `--transcript <path>` if you know the
path and it is not under the Claude config folder. `prune` keeps the newest 8 files in
`.caddis/session-state/`; run it after Step 3c, which reads this session's file. Skip `prune` in a
shared checkout (Step 0). Include the
`[USAGE]` line in your output. Both always exit 0; if the script is missing, skip this step.

Then list old local state (falls back to `scripts/caddis_tidy.py`; skip if missing):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tidy.py" --prune --temp
```
It only lists: session-state files older than 7 days, logs over 5 MB to rotate, and (report
only, never deleted) orphan `.lock` files and lane worktrees older than 7 days. `--temp` adds the temp
folder: scratchpads under `<temp>/claude/` of ended sessions older than 7 days, and old folders that start
with a prefix caddis itself makes (each with its size and age). A folder with a link or a `.git` in it, or one a
live session may use, is kept and listed with the reason. Include its report. **Never add `--apply`
yourself**; deleting is the user's choice. If they ask, run `--prune --temp --apply`.

## Step 6c — KB index and standing violations
Both scripts fall back to `claude-harness/scripts/check_doc_coverage.py` and `scripts/caddis_tidy.py` in a
source checkout; a script that is missing is `skipped: <script> not installed`.

Checklist row 5, `kb-index` (in a shared checkout, run it in the Step 0 worktree, before the Step 0
`finish`; it edits `DOC-MAP.md`):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/check_doc_coverage.py" --reindex
```
The checkpoint runs the same reindex only when a KB note changed (row 5).

Checklist row 6, `violations-report` (all three only report; never fix files here):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_tidy.py" --check
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/check_doc_coverage.py"
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_budget.py" check --root . --report
```
`caddis_budget.py` lists each handoff-grown file over its size budget (`OVER <path>: ...; fix: <rule>`); the
`fix:` text is the one-line fix for that row.
List each violation they print with a one-line command that fixes it (for example `/caddis:kb` for an
un-indexed note, or `caddis_tidy.py --apply --only <path>` for a finished artifact in the wrong folder). A violation is
not a failure of the handoff: the row is `done` when all three ran. If a script is missing, the row is
`skipped: <script> not installed`.

## Step 6d — remove this session's own worktrees and scratch folders
Checklist row 12, `own-cleanup`. It runs in every checkout, a shared one too, after the Step 0 `finish`
(falls back to `scripts/caddis_created.py` in a source checkout; if the script is missing, or exits 2 because
it has no `cleanup`, the row is `skipped: not installed`):
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_created.py" cleanup --session-id <session-id> --apply
```
It reads only this session's record (`~/.caddis/sessions/<session-id>.created.jsonl`). A worktree goes only
when its PR is merged, `git status` is clean, it has no commits after the PR head, and every file its branch
changed equals `origin/<default>` (so a squash merge counts). Then its local and remote branch go too: each
only while its tip is still the merged work. A scratch folder goes after a full scan, links first.

It never removes: another session's worktree (it is not in this record), a roadmap runner's worktree, the
worktree this session is working in, one with uncommitted changes (untracked files count), one whose PR is
not merged or not found, one whose tree differs from `origin/<default>`, or anything through a
junction or symlink (a link is removed as a link; its target stays). It prints one line per entry (`REMOVED`, `KEPT
<path>: <reason>`, `GONE` or `FAILED <path>: <problem>`) and ends with
`[OWN-CLEANUP] removed <n>, kept <n>, gone <n>, failed <n>`. Include that summary line and each `KEPT` and
`FAILED` line in your report. It always exits 0: a kept or failed entry is not a failure of the row, which is
`done` when the script ran.

## Step 7 — push prompt (interactive only)
If this is an interactive session, ask the user every time — never reuse an earlier answer:
`Push this note for another machine? (y/N)`
Only on an explicit `y` in this session, run:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_relay_git.py" push <name> --user-said-yes
```
It publishes only `.caddis/relay/<name>.md` to `refs/caddis/relay/<name>` — never the branch, the
index or staged files — after the secret filter passes. Report its one-line result. Anything but
`y` means do nothing. Headless runs never ask and never push (the script also refuses headless).
On the other machine, `/catchup <name>` fetches it.

## Step 8 — the checklist report
Print this block, every row filled with `done`, `skipped: <reason>` or `failed: <error>`:

```
=== HANDOFF CHECKLIST ===
1 knowledge-transfer   done | skipped: <reason> | failed: <error>
2 plan-tracker         <same three forms>
3 relay                <same three forms>
4 tasks-file           <same three forms>
5 kb-index             <same three forms>
6 violations-report    <same three forms>
7 usage-record         <same three forms>
8 tidy-apply           <same three forms>
9 state-prune          <same three forms>
10 prune-list          <same three forms>
11 handover-check      <same three forms>
12 own-cleanup         <same three forms>
Shared checkout: yes|no <reason>
```

Then, in a shared checkout, `Docs PR needed:` with the `PR:` line and the file list from Step 0.

Step 9 prints after this report. It is the last output of the handoff.

## Step 9 — print the resume prompt (always the last output)
The owner should never have to ask for the resume prompt. After the checklist report, check for a
coordinator first.

**Coordinator check.** Step 3, point 1 also uses this check. When the repo has `.caddis/coordinator.md`,
find out if this session is the repo's coordinator:
1. Read the config. It must have `relay`:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_coordinate.py" config show --path . --json
   ```
   Exit 1, or no `relay`: this session is not treated as the coordinator here. Use the normal block.
2. Find the repo id `<R>` (`<account>` is the repo's GitHub account, from the repo's `AGENTS.md`):
   ```
   GH_TOKEN=$(gh auth token -u <account>) python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_coordinate.py" repo-id --json
   ```
   Keep `repo` as `<R>`.
3. Find this session's pid. Keep `pid`:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_coordinate.py" session --session-id <session-id> --json
   ```
4. Read the lock holder. It never takes or changes the lock:
   ```
   python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_coordinate.py" lock holder --repo <R> --json
   ```
5. This session is the coordinator when the holder's `sessionId` is this session's id, OR the holder's `pid`
   is this session's `pid` (the same coordinator process, for example after a `/clear` that never ran start).

When this session is the coordinator, `<name>` is the config's `relay`, and you add `--coordinator` to the
`resume-block` call below. The block then prints only `/clear`, `/rename coordinator` and
`/caddis:coordinate start`, and no resume prompt: `/caddis:coordinate start` reads the relay and its tasks
itself. `resume-block --coordinator` refuses (exit 1) a `--name` that is not the config's `relay`. In all
other cases (no `.caddis/coordinator.md`, no `relay`, `{"holder": null}`, another holder, an exit 1), run
`resume-block` as written.

Then run:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_fleet.py" resume-block --name <name> --session-id <session-id> --root .
```
`<name>` is the workstream name from Step 3. It reads the relay's `## Resume prompt` block verbatim, and
the session name (`session-state/<session-id>.name` when `whoami` wrote it, else the first 8 characters of
the id). It prints, and you print its output as it is, with nothing after it. Add `--new-name` only when the
owner asks for a new session name (see below). The default output is:
````
Model for next session: <model>, effort <effort>
=== RESUME ===
Session: <session name> (<session id>)
Workstream: <name>
Repo: <absolute repo root>
After /clear in this window, paste this:
```text
<the resume prompt on one line>
```
In a new terminal, paste this:
```bash
cd "<absolute repo root>"; claude --model <model> --effort <effort> --name <workstream> '<the resume prompt on one line>'
```
````
Print BOTH fenced blocks, each under its label line, with the label text unchanged. Never merge them, reorder
them, drop one, or add colour. The owner picks by what they do next:
- **Same window, after `/clear`:** paste only the first block (the prompt). The window keeps its name, folder
  and model.
- **New terminal:** paste the second block (the whole line). It changes to the repo, starts claude with the
  model, effort and the plain workstream name, and passes the same prompt.
`<model>` and `<effort>` come from `caddis_routing.py session` (Rules, "Model for the next session").
The `cd` makes the relay's repo-relative paths work from any terminal folder (`;`, not `&&`: Windows PowerShell 5.1 has no `&&`).
- **`--new-name` (only when the owner asks for a new session name).** The new terminal is then named
  `<role>-<MMDD>-<HH>`. Both copy blocks end with the announce sentence. It tells the new session to run
  `caddis_fleet.py whoami` with its new name, then `caddis_fleet.py peers`, and to send each named live peer in
  the same repo (the checkout and its worktrees) one `SendMessage`:
  `<name> started in <folder>: <next action>. No reply needed.` A session started from either block announces
  itself. The sentence names the stable launcher (`~/.caddis/bin/caddis_run.py`), because a new session cannot
  expand `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266` and a versioned plugin path is gone after the next update. Without
  `--new-name` the blocks have no announce sentence.
- **Fleet close.** When this handoff runs because a peer sent `FLEET CLOSE from <coordinator>`, add
  `--fleet`. The block then holds the relay's prompt in one fenced block and ends with
  `Start line: from the restart sheet`, with no copy blocks: the restart sheet is the only
  start line in a fleet close, and `/caddis:fleet-open` already greets the peers, so it has no announce
  sentence. The `FLEET-ACK` reply is a separate message and does not change.
- **Exit 1** (no `## Resume prompt` block, or no relay) prints nothing on stdout. The handoff is not
  complete: fix the relay (Step 3, point 5) and run the command again. Never write the block by hand.
- **Exit 1 without a capture decision.** `resume-block` prints
  `resume-block failed: relay has no ## Learnings captured section ...` (or another capture problem) on
  stderr and nothing on stdout. Do the Step 1 capture, rewrite the relay (Step 3, point 5), and run it
  again. The coordinator block does not check it.
- Workstream with no `whoami` record: the role (from `whoami`, else the workstream name) picks the model.
  Pass `--role <role>` to set another. With `--new-name` the role also names the new session.

## Rules
- **Script commands in persisted text.** In text a later session reads (the relay, its `## Resume prompt`, the
  tasks file), write `python "<home>/.caddis/bin/caddis_run.py" <script> ...` (`<home>` is the user's home folder, forward slashes), never the
  expanded plugin path. An expanded `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266` holds the plugin version and is gone after the next update.
  `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266` stays right in a command that runs now. `caddis_fleet.py resume-block` refuses a prompt that holds a
  versioned path.
- **Context rule.** Above 200k: checkpoint at the next card end when 2 or more cards are left; else finish
  the phase and run the full handoff. At the stop line (280k on a 1M window): finish the current card, then
  checkpoint at the first moment no agent or background command runs. On a smaller context window both lines
  are lower (60% and 75% of the window). A subagent gets no line. Then ask the owner for `/clear`. Each turn
  re-reads the whole conversation, so a long session costs more with every turn. The context_size hook prints
  the exact command at warn and at the stop line ("Checkpoint" above).
- **Model for the next session.** Take the model and effort from the session table:
  `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.266/scripts/caddis_routing.py" session --role <role>` prints `<model> <effort>`.
  The role is `orchestrator` to run an approved plan and `plan-writer` to write a plan or design.
  `resume-block` (Step 9) reads the same table: it prints `Model for next session: <model>, effort <effort>`
  as its first line and puts `--model <model> --effort <effort>` in the full line (the second copy block). Pass `--role plan-writer`
  for plan or design work. Do not print a second model line.
- **One next action, by priority ladder.** `## Next step` names exactly ONE action — not a menu. Pick it in
  order: (1) interrupted mid-phase work → finish + commit it; else (2) the active plan's next not-started
  phase; else (3) the top open question/decision. Everything else is context, not the next step.
- Only verified facts and real paths. Mark anything unconfirmed as `Unknown`.
- Update the plan's tracker rows too (status + last commit) — relay and tracker must agree. In a shared
  checkout, edit the Tracker in the Step 0 worktree, never in this checkout.
- Don't commit unless asked (the docs PRs that Step 0 and Step 4 open from their own worktrees are the
  exception). Report which `.caddis/relay/<name>.md` was written and the one next action.
- **Prune the Done section — two rules, both apply:**
  1. **Merge-based:** Phases already merged to `main` (confirmed by a tag or commit) must be compressed
     to a single line: `- **RW-N**: merged to main as vYYYY.MM.DD.N (<commit>) ✅`. Only the current
     in-progress phase keeps detailed bullets.
  2. **Count-based:** The Done section must contain at most **8 bullets total** after writing. If there
     are more, collapse the oldest into one summary line:
     `- [N prior milestones — see git log for full history]`
     Keep the 8 most recent bullets below it.
  Target: the relay stays at most 4,000 characters (handover-check enforces it). inject_relay.py caps injection at 120 lines as a
  safety net, but the file itself should never reach that ceiling.
