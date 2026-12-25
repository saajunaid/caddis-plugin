---
name: feature-plan
description: Create a phased, TDD-structured implementation plan that acts as the durable spine for multi-session work
---

# /feature-plan — phased plan (the durable spine)

Create an implementation plan for: **$ARGUMENTS**

If `$ARGUMENTS` is empty, ask what to plan and stop.

The plan file is the **durable spine of the harness** — it must let any future session (or another
agent, on any tool) resume with zero re-discovery. Optimize for that.

This command is the only plan writer in caddis. The task-level shape, Global Constraints, Review Focus and
the self-review checklist are adapted from obra/superpowers `writing-plans` 7.0.0 (MIT); see NOTICE.md.

## Headless mode
When the invocation contains the marker **`HEADLESS RUN RULES`**, **or `CADDIS_HEADLESS` is set in
the environment** (the caddis OSS launchers export it on claude's `-p`/`--print`) — a non-interactive
caller spawned this session and no human is present, so the scope-check questions and any interview are
**suspended and forbidden**. This mode exists for one-line ideas: the card may be a short title with **no
description**, and there may be **no codebase, PROJECT-FACTS, or prior PRD** to read. That is expected —
write a complete best-effort plan anyway.

Absolute rules in this mode (they override everything below):

> **The same policy exists in `/caddis:prd`, and the two are deliberately NOT identical.**
> Each is specialised to the artefact its command writes — where the output goes, and
> where an unresolved decision is recorded. **Do not merge them, and do not replace
> either with a pointer:** headless mode is precisely when no human is present and the
> session will not go and read another command to find its own rules.

- **NEVER ask a question, request clarification, or end your turn with questions.** Replying with a list
  of scoping questions is a hard failure. Never use AskUserQuestion, never pause, never wait for input.
- **A bare title (or PRD path) is sufficient input.** Where information is missing, invent a reasonable,
  conventional interpretation, state it explicitly as an assumption in `## Constraints & decisions`, and
  proceed. Making an explicit assumption is ALWAYS correct; asking is ALWAYS wrong here. If you feel you
  lack information, **write an assumption and continue** — never ask.
- **Every unresolved decision becomes an `[TECH-DECISION OPEN]` note** (inline in the relevant phase) or
  a bullet under `## Constraints & decisions` — never a question to the user.
- **Honor the caller's output path and slug** (falling back to `.caddis/plans/<feature-slug>.md`);
  set `feature: <slug>` in the frontmatter to that slug.
- **Do not write `jira_epic`, `jira_component`, `jira_affects_version`, `jira_granularity`, `jira_summary`, `confluence_parent`, `confluence_tracker` or `confluence_tracker_parent`** (Step 1b is interactive only). Add the assumption: no Jira
  Epic or Confluence page was given (headless). Add `jira_epic:`, `jira_granularity: plan`, and `jira_summary:` later to sync the Story with `/caddis:jira` (and `jira_affects_version:` when the project requires Affects Version/s, plus `confluence_parent:` for `/caddis:stories`).
- **Always write the plan file, then end with exactly one fenced `json` highlights block** — nothing
  after it:
  ```json
  {"artifact":"<artifact_dir>/<slug>.md","summary":"<=280 chars>","open_questions":<int>}
  ```

The only acceptable final output in this mode is the written plan plus its highlights block — never
questions. Everything below applies in both modes; only the interview/scope questions are skipped.

## Step 1 — Scope check
Read the relevant code first (don't guess). **Ground in the workspace scan:** if `.caddis/PROJECT-FACTS.md`
exists (setup-project-ai extracts it — run/test/build commands, env-var names, CI/deploy workflows, entry
points), read it first. It's a free, token-zero project fingerprint that anchors the plan in what actually
exists instead of assumed. If the work fits comfortably in one session, say so and offer to just do it
instead of planning. Only produce a plan for genuinely multi-phase work.

**Check upstream first when the plan builds on Claude Code behaviour** (hooks, headless `claude -p`, permission
modes, subagents, worktrees, plugins and skills, Remote Control, background sessions). Read
`.caddis/kb/claude-code-upstream-watch.md` if the repo has it, and the latest Claude Code changelog for that area
(Improvements, Bug fixes, In development). Do not plan a fix or a workaround for something Claude Code has already
changed, fixed or announced; cite the release in **Constraints & decisions** instead.

### Evidence gate — do not write plan content while a BLOCKER is unresolved
This is the direct counter to the failure
mode that makes a plan dangerous: **you write the spec, so you cannot see its gaps.** A phase built
on guessed field names or an imagined API is confidently wrong, passes every completeness check,
and only fails at the exit gate — or worse, doesn't.

Before writing any phase, tier each item:
- **BLOCKER** — stop and ask the user. Do not plan around it.
- **WARNING** — proceed, but the affected phases carry a stated assumption.
- **OPTIONAL** — note its absence and continue.

| # | Evidence | Tier |
|---|---|---|
| E1 | A mockup / wireframe / screenshot of the target UI, and is it frozen? | BLOCKER for UI-heavy work, WARNING otherwise |
| E2 | A real data sample on the CURRENT schema, so field names are read not guessed | BLOCKER for any data binding, WARNING if a typed DTO/interface defines it |
| E3 | The API contract for anything you will call — real request/response shapes | BLOCKER when integrating something you did not write |
| E4 | Scaffold inventory: what already exists that these phases must fit into | WARNING — `.caddis/PROJECT-FACTS.md` fills this for free if present |

**Free head-start:** `.caddis/PROJECT-FACTS.md` pre-fills E4 plus the run/test/build commands, env-var
names and CI workflows at zero token cost — and grounds the `## Risks` table in what the scan actually
shows rather than boilerplate.

**If a PRD exists for this feature, read it FIRST.** Look for `.caddis/prd/<feature-slug>.md`.
`/caddis:prd` ends by suggesting `/feature-plan <feature>`, and until now nothing on this side ever
opened the file — so the whole chain's first handoff depended on the model happening to look. Carry
its functional requirements into phases (they are written *"so a test can verify it"*, which is
exactly what a phase's exit gate needs) and its `## Open questions` into `## Constraints & decisions`.
A headless pipeline that plans straight from a bare title while a complete PRD sits on disk is the
failure this closes.

## Step 1b — Jira Epic and Confluence page (interactive only)
Skip this step in headless mode. Ask the user one self-contained AskUserQuestion with these two questions:
- "Is there a Confluence HLA or HLSA page for this project? Give its URL."
- "Is there a Jira Epic for this work? Give its key, for example ABC-123 (and optional Jira component, if the project uses components)."

Only when the user gives a Jira Epic, add a third question to the same AskUserQuestion: "Should this work get a Confluence tracker page for managers (swimlanes, status, target dates as estimates, open decisions)? Give the URL of the tracker page, or write 'under <URL>' to create it under that page."

Handle the three scenarios cleanly:
1. **Epic known up front.** Write `jira_epic: <KEY>`, `jira_component: <component>` (only when the project uses components and the user named one; matched case-insensitively to Jira's canonical name), `jira_affects_version: <version>` (optional; required when the Jira project's Story create screen requires Affects Version/s), `jira_granularity: plan`, and a clean stakeholder-readable `jira_summary: <plain-English title>` into the plan frontmatter. Step 3b syncs the single plan-level Jira Story (`caddis-<plan>-plan`), and `/caddis:implement` keeps it updated after each Tracker commit.
2. **Epic added later retroactively.** Add `jira_epic: <KEY>`, `jira_component:` (if applicable), `jira_granularity: plan`, and `jira_summary:` to the plan frontmatter at any time, then run `python "<home>/.caddis/bin/caddis_run.py" caddis_jira.py sync-stories --plan "<plan path>" --dry-run` (and without `--dry-run` to write). That creates and links the Jira Story and stamps `jira_story: <KEY>` in frontmatter without re-planning.
3. **Ad-hoc work with no Epic.** Omit all `jira_*` fields from frontmatter. Every Jira command prints `SKIPPED: no jira_epic` and exits 0 with zero prompts and zero noise.

Write `confluence_parent: <URL>` only when the user gave one (legacy/optional: with both `jira_epic` and `confluence_parent`, `/caddis:stories` can also publish phases to a Confluence page).

Write `confluence_tracker: <URL>` for a page URL, or `confluence_tracker_parent: <URL>` for 'under <URL>'. No answer: write neither. The first merge after the plan lands creates or updates the page (`caddis_tracker.py sync-all`).

## Step 2 — Design phases
Break the work into **independently completable** phases (~30–60 min each, clear exit gate). Each phase
follows the harness loop: **RED → GREEN → REFACTOR → VERIFY → COMMIT**. Front-load risk.

**Derive risks from the workspace scan** (PROJECT-FACTS + a quick look), not generic boilerplate: **no test
setup** → every phase carries regression risk, build its tests first; **no CI/deploy workflow** → the only
gate is local, say so; **auth / migration / secret-handling** in scope → flag security/structural risk on
those phases. Put what the scan actually shows into the plan's `## Risks` table.

Before writing the plan, consider dispatching the **preflight** subagent to validate your assumptions
(paths, symbols, APIs, primitives) against the codebase — it routinely catches wrong assumptions early.

### Assign a model and an effort per phase (don't default everything to the priciest)
Match capability to each phase's difficulty — not one model for the whole plan. Every `**Model:**` line
names the model AND the effort, in this form:
`**Model:** <model>, effort <low|medium|high> — <one-line reason tied to this phase's difficulty>`.
Take the default from the session table. It prints `<model> <effort>`:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_routing.py" session --role <role>
```
(Source checkout: `claude-harness/scripts/caddis_routing.py`.) Pick the role by the phase:
- `mechanical-phase` — mechanical, fully specified phases that repeat an existing pattern.
- `coding-phase` — standard code with a clear spec and literal tests.
- `critical-phase` — novel architecture, tricky algorithms, security-sensitive or judgment-heavy seams;
  also recommend a `code-reviewer` pass.
- `measure` — measurement and screenshot work.
The table also holds the session roles `orchestrator`, `plan-writer` and `coordinator`. Use Claude Code's
evergreen `/model` aliases (`haiku`, `sonnet`, `opus`) so a line never rots as model names change.
`/model fable` is RARE: long-horizon work that cannot verify itself, at about 2× opus's rate-limit burn.
Change the default only with a reason on the line. `max` effort is manual escalation, never a planned
default. If the command fails, write the model and the effort by hand and say why.

**Escalation.** Escalate to Opus through a SMALL subagent (by-reference brief, reply ≤ 10 lines), never `/model opus` mid-session (the prompt cache is per model, so a switch at 200k re-writes the whole cache), when: a card fails again after its one fix card; a measurement fails a rule (isolate the cause first, then give the owner options); a plan amendment changes the design, not only facts; a risk-high phase reaches review. A fresh Opus session only to write a new plan or a redesign.

### Route a phase by task and risk (routing v3, owner 27 Nov 2026)
Give every phase a task type and a risk, then ask the router. It reads `routing.toml` (shipped beside
`caddis_routing.py`; overrides in `~/.caddis/routing.toml`, then `<repo>/.caddis/routing.toml`) and makes no model call:
```
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_routing.py" route --task <task> --risk <low|medium|high|critical> [--context-tokens N] --json
```
It prints the agent, model, effort, reviewer, `review_mode`, `escalation_next` and `human_approval`. Write that model
on the `**Model:**` line and that reviewer on the review line. The table:

| Task | Primary | Escalation |
|---|---|---|
| `implement_feature`, `ui`, `write_tests`, `small_fix`, `bulk_mechanical_edit`, `bug_sweep` | `gemini-4-carbon-high` | `gemini-4-neon-high`, then `opus` high |
| `plan_architecture`, `root_cause_analysis` | `gemini-4-neon-high` (risk low or medium) | `opus` high |
| `hard_reasoning` | `gemini-4-neon-xhigh` | `opus` high |
| `merge_conflict` | `gemini-4-neon-high` | `opus` high |
| `critical_seam`, `db_high`, `security_rbac_pii`, `governance_gate` | `opus` high | none |
| `mockup` (also `ui_mockup`) | `gemini-4-carbon-high` | `sonnet` high, then `opus` high |
| `classify`, `explore`, `commit_pr_text`, `ci_summary` | `gemini-4-hydrogen-low` | `gemini-4-carbon-medium` |

- Risk high or critical sends every coding, plan, RCA and reasoning task to `opus` high.
- Hydrogen (`gemini-4-hydrogen-low` only) does read-only tasks. It never codes, writes tests, sweeps bugs, reviews or
  runs a bot. `lane-check` refuses a Hydrogen `--model` on a phase.
- Over 400K context tokens the route leaves Neon (512K cap) for Carbon high (1M) or `opus`.
- To trial Neon high as the coding primary, set `[trial] coding_model = "gemini-4-neon-high"` in an override.
- A mockup gets a `sonnet` high design review (`warm-editorial-ui`) and `ui-design-reviewer` screenshots.

**Review by risk.** low: deterministic gates only (lint, types, tests). medium: the proven pair may be the same
vendor: Carbon author -> `gemini-4-neon-high`, Neon high or xhigh author -> `gemini-4-carbon-medium`, `sonnet` ->
`opus`, `opus` -> `gemini-4-neon-high`. A model never reviews its own output. `gemini-4-carbon-high`,
`gemini-4-neon-medium` and every Hydrogen model never review. high and critical: always another vendor (agy author ->
`sonnet`, `opus` at critical; Claude author -> `gemini-4-neon-high`, then `gemini-4-carbon-medium`), plus `sql-expert`
for `DB: HIGH`. critical also needs the owner's approval. Check a pair with
`python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_gate.py" review-pair --author-model <m> --reviewer-model <m> --risk <r>
[--allow-same-vendor-cross-model]`.

**Verify the launch.** agy can fall back to another model without a word. After a launch, run
`python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_routing.py" verify-launch --requested <model> --effective <the model the
run reports>`. Exit 1 means the wrong model ran: stop and relaunch, and never count its result.

**Telemetry.** Add `--task-type <task> --risk <risk>` (and `--escalations N`, `--review-findings N` when known) after
`--caller` on a `caddis_spend.py run` Lane line. The usage log keeps them for the routing evaluation.

### Size rule: a phase fits one sitting
One agy card ≤ 6 files; one phase ≤ 12 files and ≤ 6 cards or tasks. Bigger: split (7a, 7b, each with a
Tracker row) or mark `**Programme phase:** yes — <why>`. A phase that grows past 6 cards during work is
split in the Tracker first.

### Assign an execution LANE per phase (which harness runs it — not just which model)
A tier can be served by an OSS provider instead of Anthropic (cheat sheet:
`docs/guide/multi-model-workflow.md` (in the caddis **source** repo — `docs/` is not shipped inside the installed plugin); wiring: the caddis repo's `.caddis/plans/model-access.md`):
- **claude** (default) — this session, `/model <alias>` as above. Required for judgment-heavy,
  security-sensitive, or novel-architecture phases.
- **glm-headless** — mechanical, fully-specced phases run on GLM without touching Claude quota:
  `claude-glm -p "/caddis:implement <plan-path> — Phase N only"` (from the repo root, on the
  feature branch). The local-coder gate below exists exactly so these phases survive a weaker
  implementer — a phase may only take this lane if it passes that gate.
- **codex-sol / codex-astra / agy / glm (via caddis_lanes)** — select one of these five task types
  and its default chain:
  - `backend`: `glm`, `codex-sol`, `claude`
  - `hard`: `claude`, `codex-astra`
  - `ui`: `claude`, `codex-astra`
  - `tests`: `codex-sol`, `glm`, `claude`
  - `docs`: `agy`, `glm`, `claude`
  Use `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_lanes.py" run --plan <plan-path> --phase N
  --type <type>` as the launch command. The chains are defaults, not limits on Claude: while Claude
  has budget, give any phase the `claude` lane. Override chains and model pins per project in
  `.caddis/config.toml` `[lanes.chains]` and `[lanes.models]`.

**Evidence standard — never plan a load test on a shared host.** Prove timing robustness with
event-driven fakes, ordering assertions and an A/B check that fails against the racy version. A phase
must never ask for CPU burners, stress tests, load tests or "every core". `caddis_lanes.py` refuses
this wording. The host guard kills runaway agent processes. On 2026-09-13, 32 all-core busy loops
froze CI on the dev box.

- **review lane (every phase that touches code)** — the reviewer is chosen by the author:
  `/caddis:cross-review --range main..HEAD --author <agy|claude> --tier <TIER>`. Agy-written code gets Claude
  (Sonnet; Opus at tier 2). Claude-written code gets agy Neon high (Carbon medium if it fails). A same-vendor review never runs,
  except at risk medium for a proven pair: add `--allow-same-vendor-cross-model --risk medium --author-model <model>`
  (see "Route a phase by task and risk"). The tool refuses that flag at risk high or critical.

**The `Lane:` line is a routing directive read by `/caddis:implement`, not a note.** An interactive
session that is handed a phase belonging to another lane spawns that lane rather than absorbing the
work; a headless one records the deviation in the Tracker. Write the launch command out in full, per
phase — it is executed verbatim.

**Choose each phase's Lane from the routing table.** Run
`python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_routing.py" show --json`. A phase the orchestrator
does itself (verification, measurement, release judgement) uses the `critical` role. A phase whose
Implementer line says "light" uses `light`. Every other phase uses `coding`. Take the first model
of that role and write its Lane line as follows:

- `opus`: `claude — /model opus`
- `sonnet`: `claude — /model sonnet`
- `claude`: `claude — this session`
- `codex`: codex — `codex exec --ephemeral --sandbox workspace-write "HEADLESS RUN RULES. Read <plan path> and its Constraints. Implement Phase N only in the current checkout. Do not switch or create branches, commit, push, or edit files outside this phase. Run its exit gate and report the literal result."`
- `agy`: agy — `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_spend.py" run --caller lane-pN -- agy --model <agy-model-id> --mode accept-edits --dangerously-skip-permissions --add-dir . --print-timeout 40m --output-format json -p "HEADLESS RUN RULES. Read <plan path> and its Constraints. Implement Phase N only in the current checkout. Do not switch or create branches, commit, push, or edit files outside this phase. Run its exit gate and report the literal result."`

Replace `<plan path>` and `N` (also in `lane-pN`) with this plan's path and phase number. Replace
`<agy-model-id>` with the id that `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_routing.py" agy-model --effort <the effort
on this phase's Model line>` prints (it reads `AGY_MODEL_BY_EFFORT`; no effort gives `gemini-4-carbon-high`). Never type
a model id from memory: it rots. Keep `--model <id>` BEFORE `-p` (agy reads `--model` only before `--print`). Without it
agy runs its own default model, not the routed one (a downstream run, 2026-11-18: 7 of 7 lane runs had no `--model`, ran the
wrong model and hit the print timeout). Keep `--print-timeout 40m`: a 3-task TDD phase needs it, and `caddis_spend.py`
kills a run at 60 minutes. The agy line always starts with `caddis_spend.py run`: it logs the call's usage and sets its time limit (there is no spend cap), and
`caddis_gate.py lane-check` refuses a bare `agy` Lane line and an agy Lane line with no `--model` (it warns on a
`--print-timeout` under 40m). This form, not `caddis_lanes.py run`, is the plan Lane line: `caddis_lanes.py run` also
picks the model, hides the desktop and watches for idle, but it makes its own worktree and needs `check`/`accept` steps
that `/caddis:implement` runs only for a `caddis_lanes.py` Lane line, so it does not fit a line run verbatim in this
checkout. If the routing command fails
or exits 3, use `claude — this session` and state the reason in that phase. When a phase has cards, a
prompt for one card names it by reference ("then Phase N card B"). Never paste card text into a prompt.

#### A phase may take a no-escalation lane only if its exit gate would fail on a spec error
`glm-headless` cannot escalate: it does what the phase says. So completeness is only half the test —
the other half is whether being **wrong** would be caught. Ask literally: *"if the instruction I just
wrote were wrong, would this phase's exit gate go red?"*
- **Yes** → pure logic with literal assertions: a parser, a computed value, an API shape assertion
  (*"`expected_slots` returns exactly 96 and 1440"*). Safe for a no-escalation lane.
- **No** → user-facing copy, nav/menu entries, status or badge flags, ordering, wording, config
  defaults — anything whose only proof is a human looking at it. **Not safe, however completely it
  is specified.**

This is the failure the completeness gate cannot see, because **you wrote the spec**: if you could
see the gap you would have filled it. Live case — a phase spelled out to 10 literal steps across 8
files passed every bullet of the local-coder gate, and the spec itself was wrong twice (it shipped an
internal repo path into stakeholder-facing copy, and set a `live` status flag that suppressed the
framework's own "Soon" badge). `tsc` clean, 632/632 tests green, cross-review CLEAN, exit gate
satisfied. A headless run following it literally would have committed both, entirely green.

### Choose how each phase's tasks run (`Execution:`)
Write one `Execution:` line per phase, next to its `Lane:` and model lines. A fixed rule picks it:
- **`Execution: per-task`** when the phase has 3 or more tasks that consume each other's interfaces,
  OR when a mistake would be costly: security, data loss, money, merges or deploys, concurrency.
- Otherwise `Execution: inline`.

`inline` means today's behaviour: one implementer does the whole phase. `per-task` means the executor
gives each task a fresh implementer (on the phase's model tier and lane). There is no model review
between tasks. Each phase gets ONE review, by ONE reviewer of another vendor, at the end of the phase
(`review-tier` and `/caddis:cross-review`). A fix is re-checked only when it fixes a blocking finding
and changes logic.

A `per-task` phase is split into tasks. Each task must have:
- **`Files:`** — every file to create, modify and test, with exact paths.
- **`Interfaces:`** — `Consumes:` (what it uses from earlier tasks) and `Produces:` (what later tasks
  use): exact names, parameters and return types. An implementer sees only its own task; this block is
  how it learns the names that its neighbours use.
- **Steps** — write the failing test (its name, its assertions and the exact values from the spec); run
  it, expected FAIL; implement the named signature; run it, expected PASS; commit with named files.

A task is the smallest unit that has its own test cycle and is worth its own review. Put setup, config
and docs steps in the task whose deliverable needs them. An `inline` phase may keep the lighter shape of
the phase template.

### Group phases into MILESTONES — only when the plan is big enough
**Add milestones when the plan has ~8+ phases OR spans multiple sessions.** Below that, phases and a
Tracker are enough; a three-phase feature gains nothing from ceremony.

A milestone is **a group of phases that ship together**. It answers "what lands when this is done?",
which is the question a long plan otherwise leaves the executor guessing at.

```markdown
### Milestone M2 — <name>  (phases 4-7)
**Ships:** <what actually lands — a version, a PR, a deploy>
**Gate:** <the check that must pass before it ships>
**Boundary:** handoff + fresh session before M3
```

Then give every phase a `**Milestone:** M2` line and add a `Milestone` column to the Tracker, so a
resuming session can see at a glance which group it is in and what remains before the next ship.

### Flag high-risk phases (`risk:` — a marker, not a mechanism)
Each phase may carry **`risk: normal|high`** (default `normal` — omit the line unless the phase is
`high`), meaning only "this is a phase where a wrong answer is expensive" — security/authz, a
correctness-critical algorithm, an ambiguous spec, or an irreversible change. It selects no model and
implies no fan-out. It has one effect: the roadmap/plan runner reviews a finished `risk: high` phase
twice (`caddis_review.py --plan --phase --runs 2`), gives it one fix session on blocking
findings, and stops `BLOCKED review` when findings remain. Roadmap mode reviews before it publishes the PR. Do not emit orchestration, lane fan-out, or
`Workflow` scripts from this command; the runtime decision rules and the intent→model map live in one
place, the `agent-orchestration` skill's *Multi-model fan-out* section.

### DB phases: DB review, load checklist, measured facts
A **DB phase** is a phase that touches a `.sql` file, an `alembic`, `migrations` or `migration` path, or
code with SQL or a DB call: `CREATE`/`ALTER`/`DROP` `INDEX`/`TABLE`, `INSERT INTO`, `DELETE FROM`, `MERGE`,
`TRUNCATE TABLE`, `sp_rename`, `OPENJSON`, `BULK INSERT`, `cursor.execute`, `executemany`, SQLAlchemy `text()`.
`caddis_gate.py db-plan-check` uses the same list.

- **DB review.** Every DB phase has `**DB review:** design + diff - <reviewer>`. The default reviewer is
  `sql-expert` (or the `[db_review] reviewer`). An ETL reviewer joins only when the repo sets `[db_review] etl_reviewer`.
  The design review runs at the start of the phase in
  `/caddis:implement`. The diff review runs at the end, and again at the PR if the files changed. A phase that names
  DB keywords but ships no DB code writes `**DB review:** none - <reason>`.
- **Low-risk phase.** LOW = a read-only `SELECT` literal; every write is HIGH. A phase that only reads (a plain
  `SELECT` string passed straight into `cursor.execute` or `text()`) may write `**DB review:** diff - sql-expert`.
  It gets one diff review, no design review, and no DB checklist. `db-plan-check` fails that line when the phase text
  names any write (`INSERT INTO`, `UPDATE`), `CREATE`/`ALTER`/`DROP`, `sp_rename`, `DELETE FROM`, `MERGE`,
  `TRUNCATE TABLE`, `OPENJSON`, `BULK INSERT`, `executemany`, a `.sql` file or a migrations path. At review time
  `review-tier` prints `DB: ... (low, diff only)` or `DB: ... (high)` from the real diff. An f-string, a variable,
  concatenation, a SQL string not passed in a visible call, or any mix is high, and a high diff needs the design review.
- **DB checklist.** Every DB phase has a `**DB checklist:**` line with one bullet per key below. Answer each key for
  THIS phase, or write `n/a - <reason>`:
  - `stats`: which tables get `UPDATE STATISTICS ... WITH SAMPLE <n> PERCENT` (FULLSCAN only for small tables) after each load, append or large delete, and when.
  - `index-options`: every index build names `SORT_IN_TEMPDB = ON` and `MAXDOP = <n>`. Add `ONLINE = ON` and `RESUMABLE = ON` where the edition allows (Enterprise, Azure SQL). For a large DELETE+INSERT, disable then rebuild the nonclustered indexes only above a stated delta share.
  - `fragmentation`: which loads leave an index fragmented (unordered keys), and the REORGANIZE or REBUILD step and its threshold.
  - `log-volume`: log volume per step in FULL recovery or an availability group (index builds stay fully logged; SORT_IN_TEMPDB moves only the sort), batch size, log-backup cadence, and the log-space guard.
  - `tempdb`: tempdb use (sorts, SORT_IN_TEMPDB, spills) and version store (snapshot or RCSI readers, ONLINE builds), with the size check.
  - `locks`: locks during a swap (Sch-M on drop, rename or `ALTER SCHEMA ... TRANSFER`), `SET LOCK_TIMEOUT <ms>` and a retry with backoff, and lock escalation on large DML.
  - `lost-objects`: what a drop/recreate or rename loses, and the step that restores each: permissions, triggers, constraints (FK, CHECK, DEFAULT), identity seed, compression, partition scheme, extended properties.
  - `dependents`: dependent views, procedures, functions and synonyms: `sp_refreshview` or `sp_refreshsqlmodule` after the swap (also on the stop and failure path), and schema-bound objects that block the drop.
  - `source-read`: how the source is read: isolation level (READ COMMITTED, SNAPSHOT; the NOLOCK risk), statements or cursors held open across batches, the sort cost of ORDER BY or keyset reads, and the index hint that keeps the plan stable.
  - `run-lock`: what stops two runs at once (`sp_getapplock` or a lock row), and what a crash leaves behind.
- **Measured facts.** A fact that the design depends on and that only PROD can give (column types, row counts,
  edition, recovery model) is a `**Requires measured:** <key> - <fact, where and how to measure>` line. The phase is
  not done until its Tracker Notes hold `measured <key>=<value>`. `caddis_gate.py measured-check` (also inside
  `tracker-vs-git`) fails the phase otherwise.

## Step 3 — Write the plan to `.caddis/plans/<feature-slug>.md`

Create `.caddis/plans/` if it doesn't exist.

```markdown
---
type: plan
status: draft
feature: <feature-slug>
jira_epic: <KEY>
jira_component: <component, when applicable>
jira_affects_version: <version, when applicable>
jira_granularity: plan
jira_summary: <clean stakeholder-readable title>
confluence_parent: <URL of the HLA or HLSA page>
confluence_tracker: <URL of the tracker page, or confluence_tracker_parent: <URL>>
creation-agent: caddis
Original Author: Claude Code
Creation Date: <YYYY-MM-DDTHH:MM:SSZ>
Creating Model: <model-id>
---

# <Feature> — Implementation Plan
**Created:** <ISO date>  •  **Status:** Phase 1 of N  •  **Spine for:** <one-line goal>

## Goal
<2–3 sentences: what we're building and why.>

## Current state
<What exists now that's relevant — cite real files/symbols verified against the codebase.>

## Constraints & decisions
- <key tech decision + rationale>

## Global Constraints
<The project-wide requirements: version floors, dependency limits, naming and copy rules, platform needs.
One line each, with the exact values copied from the spec or PRD. Every phase's requirements include
this section.>

## Review Focus
<Up to five inputs or failure modes that the spec implies but no task test exercises, most likely first.
One line each: the input or condition, and the behaviour a user expects. Each line gets a test, added
to the phase or task that owns the code. Write "none found" only after you checked.>

## Phases

**Session rules for the orchestrator** (measured 24-25 Oct 2026: long Opus sessions re-read 400-600k tokens
on every turn). Keep the context small: subagent replies under about 200 words, full reports in files,
never paste or tail large outputs. Context rule: Above 200k: checkpoint at the next card end when 2 or more
cards are left; else finish the phase and run the full handoff. At the stop line (280k on a 1M window):
finish the current card, then checkpoint at the first moment no agent or background command runs. On a
smaller context window both lines are lower (60% and 75% of the window). A subagent gets no line. (The
checkpoint is the "Checkpoint" section of `/caddis:handoff`; the context_size hook prints its exact command.) At each phase end that ends a sitting, write the full handoff. Run the phase review as
`/caddis:cross-review --range <base>..HEAD`. Send a task marked mechanical (literal tests, moves, deletes,
renames) to agy through `caddis_spend.py run`. Run one `ci-watch` per PR head; on a queued-run timeout watch
that run once with `--run <id>`; write no "still waiting" turns.

### Phase 1 — <name>  ⏳
> ⚠️ **Switch model/lane BEFORE starting this phase** — the *active* model does the work, not the
> one named here. Lane `claude`: run `/model <alias>`. Lane `glm-headless`: run the exact command below.
**Milestone:** M1  *(omit on plans without milestones)*
**Model:** <model>, effort <low|medium|high> — <one-line rationale tied to this phase's difficulty>  *(default: `caddis_routing.py session --role <role>`; the orchestrator runs on the `orchestrator` row, plans and designs on the `plan-writer` row)*
**Lane:** claude — this session  |  glm-headless — `claude-glm -p "/caddis:implement <this plan's path> — Phase 1 only"`
**Type:** backend | hard | ui | tests | docs  *(required when the Lane runs through caddis_lanes.py)*
**Execution:** inline | per-task  *(the rule in Step 2; per-task phases list their tasks below)*
**Session:** continue | **fresh** (start a new session for this phase — note why: lane change / heavy context)
**Programme phase:** yes — <why>  *(omit unless the phase breaks the size rule: one agy card ≤ 6 files; one phase ≤ 12 files and ≤ 6 cards or tasks)*
**Depends on:** Phase <x>  *(optional: write it only when this phase does NOT need the phase before it; name the phase it does need, or "nothing". It is not a wave marker: the executor picks waves at run time, `/caddis:implement` "Waves")*
**Risk:** high — token-verification seam; a wrong answer here is a silent auth bypass  *(omit this line when normal)*
**DB review:** design + diff - sql-expert  *(DB phases only; or "none - <reason>")*
**DB checklist:**  *(DB phases only; the 10 keys above, each answered)*
**Requires measured:** <key> - <fact>  *(only when the design depends on a PROD fact)*
**Rollback:** <trigger> - <revert path>  *(deploy phases only: a phase whose merge deploys. Trigger = the signal that starts a rollback, such as "health check red for 5 minutes". Revert path = "revert PR through the queue" or the named script. /caddis:ship-merge Step 2 prints it)*
**Goal:** <one sentence>
**Touches:** `<files>`
**TDD:**
  - RED: failing test(s) — `<test file>::<case>` asserting <behavior>
  - GREEN: <minimal implementation>
  - REFACTOR: <what to clean if needed>
**Verify (subagents):** dispatch `tester` (must return passed), then `code-reviewer` (verdict: approved)
**Cross-review:** `/caddis:cross-review --range main..HEAD` → REVIEW: CLEAN
**Exit gate:** <specific, testable — e.g. "GET /api/x returns 200 with {shape}", not "tests pass">
**Commit:** `<conventional commit message>`
**Then:** update the Tracker row (status + hash). If this phase ends the session, WRITE the handoff
yourself (relay + Tracker) before stopping — do not hand back "run `/caddis:handoff`" as the next action.

#### Task 1.1 — <name>  *(per-task phases only)*
**Files:** create `<path>` · modify `<path>` · test `<test path>`
**Interfaces:**
  - Consumes: `<name>(<params>) -> <return type>` from Task <N.M>, or "none"
  - Produces: `<name>(<params>) -> <return type>`
**Steps:**
  1. Write the failing test `<test path>::<case>`: assert `<call>` == `<exact value from the spec>`.
  2. Run `<literal test command>`: expected FAIL (<the reason, not an import error>).
  3. Implement `<name>(<params>) -> <return type>` in `<path>`.
  4. Run `<literal test command>`: expected PASS.
  5. Commit: `git add <named files>` then `git commit -m "<message>" -- <named files>`.

### Phase 2 — <name>  🔲
<same structure>

## Execution protocol (standing rules — this plan is the memory, not anyone's head)
Script commands in the plan text (these rules, task commands, exit gates) are written
`python "<home>/.caddis/bin/caddis_run.py" <script> ...` (`<home>` is the user's home folder, forward
slashes), never the expanded plugin path: a later session runs them after an update, when a versioned
`.../caddis/caddis/<version>/` folder is gone. The one exception is a Lane launch line, which
`caddis_gate.py lane-check` validates in its own form (above).

Three rules: one attempt, one review.
1. **Think before you send.** Before a task goes to any coder, write its edge cases and check the facts it depends on (one query or one file read).
2. **Run it before review.** The coder runs only the tests of the files it touched, in the foreground, each command under 10 minutes (split into parts if needed). Name the exact commands in the task. Never start the full suite in the background and never wait on a monitor for it: CI runs the full suite on every PR. Then run the change once on real data.
3. **Review by tier.** Run `python "<home>/.caddis/bin/caddis_run.py" caddis_gate.py review-tier --range <base>...HEAD` (add `--plan <plan> --phase <N>` inside a plan; no `TIER:` line means tier 2).
   Tier 0: gates only. Tier 1-small: your self-check only. Tier 1: one review by another vendor; stop at
   the first CLEAN. Tier 2: one review by another vendor (two only when the owner asks). Fix blocking findings only;
   park the rest. Re-review only the fix diff, and only when the fix changed logic. After 3 rounds, ask the owner.
   Each round uses a fresh reviewer: a new agent or a new `/caddis:cross-review` run. Never continue an earlier round's reviewer (no SendMessage).

- **agy runs:** at most 2 agy runs at once, staggered (start the second a few minutes after the first); more
  runs raise the chance of a stall and a timeout. A phase with 3 or more TDD tasks needs `--print-timeout 40m` on its
  agy Lane line (a 20m limit killed 7 of 7 such runs, a downstream run, 2026-11-18).
- One phase at a time: read this plan → run the phase on its **Lane** → RED→GREEN→VERIFY→CROSS-REVIEW→
  COMMIT → update the **Tracker** row. The Tracker is the resume signal for every future session.
  An `Execution: per-task` phase runs task by task: a fresh implementer per task, and no model
  review between tasks. One cross-review, by one other vendor, runs at the end of the phase.
- **Session boundaries:** the executor WRITES the handoff (durable `relay.md` + Tracker) after any
  phase that ends a sitting — it performs the work, it does not suggest the command. Start a FRESH
  session (or `/clear`) before any phase marked `Session: fresh`, before a lane change, or when the
  context rule says so (Session rules above: checkpoint above 200k at a card end, the full handoff at a
  phase end). Resume with exactly: `read <this plan's path> and implement the next ⏳ phase`.
- **Run to a boundary, not to a phase.** The executor implements phase after phase, committing each,
  and stops only at a marked boundary. Do not plan a stop after every phase — that is the friction
  this structure exists to remove.
- **The five halts, and nothing else:**
  1. **A milestone boundary** — its `Gate:` passed and it is ready to ship.
  2. **A phase marked `Session: fresh`** — context is heavy or the work changes shape.
  3. **After a `risk: high` phase** — *after*, never before. The phase is executed and committed
     normally; the halt stops anything being **built on top of it** before a human has looked. Blast
     radius stays one reviewable, revertable commit. Halting *beforehand* buys nothing: the phase has
     to be executed either way, and a well-specced high-risk phase is as executable as any other.
     One exception: when the session prompt says the runner reviews `risk: high` phases (the
     runner's `plan-resume-prompt.md` says so), the runner's review gate replaces this halt: the
     session ends `STATUS: CONTINUE`, and the runner reviews the phase twice before anything builds
     on it. A headless marker (`CADDIS_HEADLESS=1`) alone does not lift the halt.
  4. **A failed or blocked phase** — tests red, exit gate unmet, or the plan turned out wrong. Stop;
     do not build on it.
  5. **The checkpoint after the 200k warning** — at a card end, when 2 or more cards are left in the
     phase (`/caddis:handoff`, "Checkpoint"). Interactive sessions only: a headless session never
     checkpoints; at the stop line it ends `BLOCKED context <n>`.
- **A lane change is NOT a halt.** `/caddis:implement` spawns the assigned lane itself and verifies
  the result. It used to need a human only because the routing was inert.
- **At every halt, leave both:** the executor PERFORMS the handoff (writes `relay.md`, updates the
  Tracker) and then prints the **halt block** — the single thing the human acts on. A next action of
  "do a handoff" / "update the relay" is a DEFECT, not a handoff: it names the work instead of doing
  it, and the context needed to do it is gone the moment the session ends:
  ```
  === HALT — <one-line reason> ===
  Done:    phases 4-7 (M2) · commits <sha>, <sha>
  Blocked: <what, or "nothing">
  You:     /clear, then paste ↓
           read <plan path> and implement Phase 8
  ```
  A run that trails off without this costs a human the work of reconstructing where it got to.
- **Ship gate:** NEVER push or merge to main from a phase — phases only commit to the feature branch.
  When all phases are ✅: `/caddis:ship-pr` (stops at green CI), then STOP and wait for the human's
  explicit go before `/caddis:ship-merge`.
- **Finish:** after the last phase, run `caddis_lanes.py finish --plan <plan>`; the plan is not done
  until it prints `LEFTOVERS: 0` (merged lane worktrees and branches removed, unmerged or dirty ones
  reported, feature branch pushed; merging to main stays with `/caddis:ship-merge`).
- **No load wording** — no phase asks for a CPU burner, stress test, load test or "every core"; prove
  timing by design.

## Affected files
| File | Action |
|---|---|

## Risks
| Risk | Mitigation |
|---|---|

## Tracker (update as you go — this is the resume signal)
| Phase | Milestone | Model | Lane | Status | Commit | Cross-review | Notes |
|---|---|---|---|---|---|---|---|
| 1 | M1 | mid | claude | not started | — | — | |

Notes holds "measured <key>=<value>" for each Requires measured key of the phase.
```

`jira_epic`, `jira_component`, `jira_affects_version`, `jira_granularity`, `jira_summary`, `confluence_parent`, `confluence_tracker` and `confluence_tracker_parent`: Only when Step 1b gave them. Leave out a line that has no answer.

Status words (one vocabulary, `scripts/caddis_status.py`): done is `done`, `merged`, `✅`, `☑`, `✔` or `✓`;
`in progress`, `blocked` and `moved` name the other states; anything else (`not started`, `☐`) is to do. A cell
that says `pending` is never done.

The plan's frontmatter `status:` is a different axis from these cells. Use only the known words:
`draft` (being written), `proposed` (written, not agreed), `ready` (agreed, waiting), `current` (work is under
way), then `done` or `superseded`. Never `in-progress`, `active` or `wip`: `check_doc_coverage.py` warns on
them and suggests the nearest known word.

## Per-symbol grep preflight (before the plan is committed)
Check every name a card gives: each symbol, file, line number and CSS variable. Use one grep per name
(Grep, or `git grep -n`) before you commit the plan. Fix the card when a name or a line number differs.
The orchestrator re-checks a card's names the same way, one grep per name, before it sends the card.

## Plan quality gate — local-coder ready (MANDATORY)
The plan must be executable by a **low-capability local coder model** (the planner→coder handoff: a
strong model plans, a cheaper/local model implements). The plan carries the intelligence; the coder
only follows it. Before finishing, verify every phase against this gate — a phase that fails it is not
done:
- **Exact paths** — every file to create/edit is named in full (no "the relevant service file").
- **Exact symbols** — function/class/component names and signatures are spelled out, not described.
- **Pre-decided judgment** — no "choose an approach", "use a suitable library", or open options left to
  the coder. If there's a decision, make it here with the rationale.
- **Explicit data bindings** — exact field paths / response shapes the code must read or produce.
- **Copy-paste verification** — each phase's exit gate is a literal command to run + expected output,
  not "tests pass".
- **No abbreviation** — never "etc.", "similar to Phase 1", "and so on". Write every item in full.
- **Model tier named** — every phase names a tier (cheap/mid/frontier/ultra) + a one-line rationale; no
  phase silently defaults to the most expensive model. Default mid; frontier/ultra only where justified.
- **Lane + reviewer named** — every phase names its execution lane (`claude`, `glm-headless`, or a
  `caddis_lanes.py` lane with its `**Type:**`, with the literal launch command for every non-claude
  phase) and a cross-review provider that is a different vendor than the implementer. A glm-headless
  phase MUST pass every bullet of this gate — that lane has no slack for reasoning out gaps.
- **Launch command is spawnable** — every `glm-headless` phase's command carries **`-p`** (or
  `--print`) and ends with **`— Phase N only`**. Both are load-bearing, not style: the launchers set
  `CADDIS_HEADLESS` *only* on `-p`, and that variable is the guard that stops a spawned session
  spawning another one forever; the `Phase N only` suffix is what stops the child running to the end
  of the plan. The command is executed verbatim by a model with no slack to notice a missing flag,
  and `/caddis:implement` now refuses a command without `-p` rather than running it.
- **Execution named** — every phase has an `Execution:` line set by the rule in Step 2, and every task
  of a `per-task` phase has `Files:`, `Interfaces:` and its five steps.
- **caddis_lanes command carries --phase** — a `caddis_lanes.py` launch command must name `--phase N`
  and `--type`; lane-check refuses one without `--phase`.
- **Gate-detectable** — if this phase's instruction were WRONG, its exit gate would go red. A phase
  whose gates pass either way (copy, nav entries, badges, ordering, wording, config defaults) must
  not take a lane that cannot escalate, no matter how completely it is specified. Every other bullet
  here checks that the spec is COMPLETE; only this one checks that a mistake would be noticed.
- **DB phases** - `python "<home>/.caddis/bin/caddis_run.py" caddis_gate.py db-plan-check --plan <plan>` exits 0.
- **Rollback named** — every deploy phase has a `**Rollback:**` line.

If any phase relies on the implementer *reasoning out* a gap, close the gap in the plan now.

**Self-review (run it yourself after you write the plan, then fix what it finds in place):**
- **Spec coverage** — each requirement in the spec or PRD maps to a phase or task. Add a task for a gap.
- **Step scan** — no step that decides nothing ("TBD", "handle edge cases", "add validation", a name
  that no task defines). No full function body that the signature and the tests already determine.
- **Name consistency** — a name, signature or field in a later task matches the one an earlier task's
  `Produces:` defines.
- **Review Focus coverage** — each Review Focus line has its test in the task that owns the code.
- **Proportion** — a plan several times longer than its spec is a transcript of the code. Replace the
  bodies with signatures, test names and assertions.

A `risk: high` phase gets two independent review runs: run by the roadmap/plan runner automatically (from caddis-next Phase 11), and by hand in an interactive `/caddis:implement` run (`caddis_review.py --plan <plan> --phase <n> --runs 2`, from Phase 10). Only a `blocking` finding fails that review (exit 1); `should-fix` and `nit` findings go on a follow-up list and do not stop the merge. A phase gets 3 completed review rounds (a run that did not complete uses none); the 4th ends with exit 5, "stop, the owner decides". The advisory hub is retired; do not plan a separate validation session.

## Programme triggers

Small work that does not meet a trigger skips its block.

**Trigger: Always.** The plan's own Tracker is its row of record: give every phase one Tracker row, and when the repo has a roadmap (`caddis_roadmap.py list` prints a slug), name the plan in a roadmap milestone through `/caddis:roadmap` (a docs PR). Work the plan defers on purpose goes to a parking-lot item with `/caddis:park`, and its Tracker row names the file. Open items live in three stores (the 3-store model): the session task list, parking-lot items, and the roadmap and Tracker. The older to-do and repo-backlog stores are retired: do not create them.

**Trigger: The plan records a decision.** Record it with `/caddis:decide`.

## Step 3b — Offer to sync the Jira Story (interactive only)
Skip this step in headless mode, and skip it when the plan frontmatter has no `jira_epic:` (running `sync-stories` on such a plan prints `SKIPPED: no jira_epic` and exits 0).
Run the tool-agnostic launcher (works identically in Claude Code and `agy`):

```
python "<home>/.caddis/bin/caddis_run.py" caddis_jira.py sync-stories --plan "<plan path>" --dry-run
```

- Exit 0: show the planned `CREATE` / `UPDATE` / `UNCHANGED` row(s), then ask one AskUserQuestion: "Sync the Jira Story to the Epic now? `/caddis:implement` keeps it updated after each phase." On yes, run the same command without `--dry-run` (it stamps `jira_story: <KEY>` in frontmatter). On no, print `Jira: not synced - run python "<home>/.caddis/bin/caddis_run.py" caddis_jira.py sync-stories --plan "<plan path>" later`.
- Any non-zero exit, of the dry run or of the write (3 = no Jira keys or network failure; 1 or 4 = leak lint or bad input; see `/caddis:jira`): print `Jira: not synced - exit <n> - <first output line>` and go on to Step 4. Never print the token. The plan is still done.

Only when the plan frontmatter also carries `confluence_parent` (legacy/optional): offer to preview and publish with `python "<home>/.caddis/bin/caddis_run.py" caddis_stories.py sync --plan "<plan path>" --dry-run` (same yes/no confirmation; warn and continue on non-zero exit; never print the token).

The plan is a draft and may change after preflight. Publish only on the user's yes.

## Step 4 — Report
Output the plan path (`.caddis/plans/<feature-slug>.md`), the phase list (one line each, with each
phase's model tier + lane + execution), confirm the local-coder gate passed (or list the phases that need
tightening), and: *"To start: `read the plan and implement Phase 1`. To resume later: `/handoff` at
session end, then `read relay.md` next time. The plan's Execution protocol carries every command —
nothing to memorize."*

Do not start implementing — this command only produces the plan.
