---
description: Merge an already-green, already-reviewed PR behind an explicit deploy-confirm, monitor the deploy, validate prod, then clean up the branch — only on green.
argument-hint: [PR number or URL — else inferred from the current branch's open PR]
stage: ship
daily: true
---

# /ship-merge — the reviewed lane, half 2: green PR → deployed → cleaned up

The deliberate second door. `/ship-pr` produced a reviewable artifact and stopped; this command
takes an **already-green, already-reviewed** PR through the one irreversible step — on these repos
**merge == deploy** — then watches the deploy, validates prod, and cleans up the branch **only
after** the deploy is confirmed green.

This command **never creates a PR** — that is `/ship-pr`'s job. A single create-and-merge shot
would recreate exactly what PRs exist to prevent: the ceremony of review with none of the pause.

Argument: **$ARGUMENTS** (PR number/URL; if empty, infer the current branch's open PR). An optional
strategy word (`squash` | `merge` | `rebase`) overrides the detected merge strategy.

## Step 0 — Detect the lane, resolve the PR

- **Gitea lane** — `.gitea/workflows/` exists: PR state + merge via the Gitea API; deploy
  monitoring via the `deploy-local` skill.
- **GitHub lane** — `.github/workflows/` (no `.gitea/`): `gh pr view/merge`, `gh run watch`
  (the `gh-cli` skill).
- **Local-only lane** — no forge, no PR concept: **refuse** and stop. There is nothing to merge.

Resolve the target PR from `$ARGUMENTS`, else the current branch's open PR. No open PR → report
that and point at `/ship-pr`. Read `AGENTS.md` + the workflow file(s) for the repo's real deploy
job names and default branch — never assume.

## Step 0b — Is this checkout safe to move?

<!-- checkout-safety: keep byte-identical in ship-pr and ship-merge; a test pins it -->
Some steps below move the files of this checkout (`git rebase`, `switch`, `checkout <branch>`, `pull`, `merge`,
`stash`, `reset --hard`). Before the first of them, run:
```
python "<home>/.caddis/bin/caddis_run.py" caddis_checkout_guard.py shared --root .
```
It prints `SHARED: yes <reason>` or `SHARED: no` and exits 0. It says yes when the repo's `AGENTS.md` has a line
`Shared checkout: yes` (a dev service serves from this checkout), or when `git status` lists a change. With no
`--own-files`, every change counts as another session's. A linked worktree is never shared.

- **On `SHARED: no`,** do the steps as written, in this checkout.
- **On `SHARED: yes`,** never move this checkout. Leave its changes as they are, and report them. Instead:
  - **Rebase:** `git worktree add --detach "$(python "<home>/.caddis/bin/caddis_run.py" caddis_worktree_root.py rebase-<name> --record --purpose "rebase <name>")" <branch>`, then
    `git -C <worktree> rebase origin/<default>` and `git -C <worktree> push --force-with-lease origin HEAD:<branch>`.
  - **Pull a branch to test it:** `git fetch origin`, then
    `git worktree add --detach "$(python "<home>/.caddis/bin/caddis_run.py" caddis_worktree_root.py test-<name> --record --purpose "test <name>")" origin/<branch>` (for the default branch,
    `origin/<default>`), and run the gates there. Install dependencies fresh with `python "<home>/.caddis/bin/caddis_run.py" caddis_worktree_root.py --bootstrap` (run in the worktree); never link `node_modules` or a venv.
  - **Clean up after a merge:** do not switch or pull. Run `git fetch --prune`, then
    `git fetch origin <default>:<default>`: it fast-forwards the default branch with no checkout. Git refuses when a
    checkout has the default branch out; then leave it and report it. Delete the local feature branch only when no
    checkout has it out.
  - Remove each worktree you made when its step ends: `git worktree remove <worktree>`.

`<name>` is the branch name with each `/` written as `-`. `caddis_worktree_root.py` prints the path of a new worktree:
`$CADDIS_WORKTREE_ROOT/<repo>/<short-name>`, else `<parent of the main checkout>/.worktrees/<repo>/<short-name>`. Never `%TEMP%`: Windows
cleanup can empty it. `--record --purpose "<why>"` also writes the path to this
session's created list (`caddis_created.py`), so `/handoff` can remove the worktree later. The caddis guard checks only the `Shared checkout: yes` line in
`AGENTS.md`, not a dirty tree: with that line, it asks before a tree move, and denies it in a headless session.
<!-- /checkout-safety -->

## Step 1 — Refuse unless green + mergeable + reviewed

All of, per the repo's own rules:
- **Required checks green** (including the scope-guard check when the repo has one).
- **Mergeable** — no merge **conflicts** against the default branch.
- **Reviewed** — if the repo configures **required** reviewers/approvals, they must be satisfied.
  On a solo repo with none configured, Step 2's explicit human confirm IS the review gate.

If anything fails: report **exactly what is missing** (which check is red, which review is absent,
whether it conflicts) and **stop**. Never merge around a red or a rule.

## Step 2 — Explicit human-confirm gate (the deploy warning)

In one message, print this warning and the rollback line below it:

> Merging PR #N will **DEPLOY** `<head-sha>` to prod via the pipeline. Confirm to proceed.

Rollback line: list the plans this PR changed (GitHub lane: `gh pr diff <pr> --name-only`; Gitea lane: `git fetch origin <head-sha>` then `git diff --name-only origin/<default>...<head-sha>`; keep the `.caddis/plans/` files). Print only the `**Rollback:**` lines of the phases this PR touches, as `Rollback: <trigger> - <revert path>`. No line found: print `Rollback: not stated - the owner decides; a rollback is a revert PR through the queue.`
Only after both are printed, wait for confirmation.

This is the one irreversible, outward-facing step. Approval here **does not carry over** to any
future run — ask every time, even for the same PR five minutes later.

## Programme triggers

Small work that does not meet a trigger skips its block.

**Trigger: Always, when the repo deploys on push.** No merge while a push run on the default branch is in progress. Check `gh run list --branch <default> --event push --status in_progress`; if a run is listed, wait for it. `python "<home>/.caddis/bin/caddis_run.py" caddis_merge_chain.py` does this check.

**Trigger: A peer session is known.** A relay or a SessionStart warning names another session on this repo. Before the merge, send each named peer session a message (SendMessage or the peer channel). It is a notice, never a request for permission.

**Trigger: Always, when the repo deploys on push.** After the merge, run `python "<home>/.caddis/bin/caddis_run.py" caddis_prod_check.py <sha>` with the repo's profile, `.caddis/prod-check.toml`. The script resolves a short SHA to the full SHA first, or refuses with exit 4. A repo with no profile gets items 1 and 2 only, and the script says so.

**Trigger: Two or more reviewed green PRs wait to merge.** Each separate merge costs update-branch, CI and deploy, and puts every other open PR behind the default branch (measured on one fleet repo, 10 Oct 2026: about 15 to 20 minutes per PR, about 2 hours for six). Combine them into one release PR:
1. Merge their branches into one release branch made from `origin/<default>`. Resolve overlaps once.
2. Run the full gates once, in an environment that matches CI's install.
3. Open ONE release PR that links each component PR (their review and test evidence stays on them).
4. After it merges, close each component PR with a link to the release PR.

Keep separate: work that needs its own owner approval, a schema or DDL change that may need its own revert, and docs-only PRs. Still one merge at a time.

## Step 3 — Merge

`<head-sha>` is also the commit that CI passed: GitHub lane, the `HEAD:` line of a `ci-watch --pr <pr>` run that printed
`RESULT: pass`. With no such run for this head, run `python "<home>/.caddis/bin/caddis_run.py" caddis_lanes.py ci-watch --pr <pr>`
first. A cancelled, failed or unfinished check is never a pass. If the head moved, run `ci-watch` again.

Re-read PR head and merge state before merging (GitHub lane):
```bash
gh pr view <pr> --json headRefOid,mergeStateStatus
```
Merge only when `headRefOid` equals `<head-sha>` (the head that Step 1 found green and Step 2's
confirmation named) and `mergeStateStatus` is `CLEAN` (or `HAS_HOOKS`/`UNSTABLE` only if the repo's
own rules allow it). Otherwise stop and report: a new push needs a fresh Step 1 and a fresh confirm.
A check report is a signal, not proof.

Use the repo's configured **merge strategy** — read it from repo settings (Gitea repo settings API /
`gh repo view --json squashMergeAllowed,mergeCommitAllowed,rebaseMergeAllowed`) and `AGENTS.md`;
an explicit argument wins. Options: **squash**, **merge-commit**, **rebase-merge**. **Don't assume** —
if detection is inconclusive, say so and use merge-commit (never silently squash someone's history).

Then merge:
- GitHub: `gh pr merge <pr> --match-head-commit <head-sha>` (the full SHA) with `--squash` (squash), `--merge`
  (merge-commit) or `--rebase` (rebase-merge). GitHub refuses the merge if the head moved.
- Gitea: call the Gitea PR merge API with the chosen strategy and `head_commit_id: <head-sha>`.

Record the merge SHA.

## Step 4 — Monitor the deploy

The merge lands on the default branch and triggers the pipeline. Watch it via the lane's skill:
- Gitea: `lint_and_test` → `frontend_checks` (if present) → **`deploy_prod`** → `release_metadata`
  → `notify` (`deploy-local` skill §monitoring; classify + minimum-fix on failure).
- GitHub: wait for the deploy run on the default branch outside the Claude session via `ci-watch`:
  ```bash
  python "<home>/.caddis/bin/caddis_run.py" caddis_lanes.py ci-watch --run <run-id>
  ```
  Exit codes: **0** pass → continue; **1** fail → read `FAILING:` and the gh output, classify, apply the minimum source fix; **3** could not tell → stop, report, and **skip cleanup** (Step 6). This step already watches the run with `--run`, so do not watch it again; write no "still waiting" turns.
  Fallback when `caddis_lanes.py` is not available: watch in-session with `gh run watch <run-id> --exit-status` on the default branch (`gh-cli` skill). If the workflow has a deploy job, watch it through; if CI-only, note that no deploy occurs.

## Step 5 — Post-deploy validation

- Prod/target checkout **SHA matches the merge commit**.
- Services (NSSM or equivalent) **Running**; **health** endpoint green.
- Version endpoint shows the expected SHA/CalVer, when exposed.
If validation is red, report immediately; do not
attempt a silent re-deploy — and **skip cleanup** (Step 6).

## Step 5b — Tracker page sync

Run it only when the merge is done and Step 5 is green (or the repo has no deploy). Skip it when deploy validation failed.
```
python "<home>/.caddis/bin/caddis_run.py" caddis_tracker.py sync-all --root <repo root>
```
It syncs only the opted-in roadmaps and plans whose files changed since their last sync, so most merges make no Confluence call. Exit 0: put its `TRACKER` lines in the report. Any other exit: put one line `WARN: tracker sync exit <n> - <first output line>` in the report and go on. The tracker sync never blocks the merge or the cleanup.

## Step 6 — Branch cleanup — only after a confirmed-green deploy

**Only after** Step 5 is green:
- In a linked worktree (an Orca one included), skip the switch, the pull and the local branch delete:
  git cannot switch to a branch the main checkout holds. Delete only the remote branch here; the last
  step removes an Orca worktree with its local branch.
- Run `git status --short`. If it shows changes you did not make, do not switch, stash, reset or commit:
  leave them, report them, and stop cleanup here.
- In a shared checkout (Step 0b says `SHARED: yes`), do not switch or pull. Clean up as Step 0b says:
  `git fetch --prune`, `git fetch origin <default-branch>:<default-branch>`, then delete the branches.
- `git fetch --prune`, then switch to the default branch and fast-forward it to the merge commit.
- Delete the **remote** feature branch; delete the **local** feature branch (for a squash merge, compare
  the branch tree with the merged tree first, not ancestry).
- Drop the `backup/<branch>-preship` ref `/ship-pr` created.
- If `.caddis/roadmaps/` exists, iterate every `<slug>` directory under `.caddis/roadmaps/` and run the 1-line reconcile step (Confluence `--stories` sync is owner-authorised; Jira stays off unless explicitly instructed):
  ```bash
  python "<home>/.caddis/bin/caddis_run.py" caddis_roadmap.py reconcile --roadmap <slug> --apply --stories
  ```
  To inspect it in the hub: `caddis hub open`, repo, Roadmap tab.

If deploy validation failed: **skip cleanup** entirely and say so — never delete a branch whose
work may need re-work.

## Step 7 — Report

```
PR:            #<n> <title> — merged (<strategy>) as <merge-sha>
Deploy:        <job ✓ / ✗ per job>
Prod SHA:      matches merge ✓ | MISMATCH
Health:        green ✓ | red — reported, cleanup skipped
Tracker:       <TRACKER lines> | WARN: tracker sync exit <n> - <line>
Cleanup:       remote branch ✗ deleted / local ✗ deleted / backup ref dropped | SKIPPED (<why>)
```

## Step 8 — Remove this Orca worktree (the last action)

Only when cleanup ran (it was not skipped), this session works in a linked worktree, and `orca` is on PATH. Do this
after the report is printed: Orca stops this session when it removes the worktree. Run it from the main checkout,
in one command:
```
(cd "<main checkout>" && python "<home>/.caddis/bin/caddis_run.py" caddis_tidy.py --hygiene --apply --orca-only \
  --repo-root "<main checkout>" --worktree "<this worktree>" --session-cwd "<this worktree>" \
  --own-terminal "$ORCA_TERMINAL_HANDLE")
```
The parentheses keep this session in its own folder when the result is `KEPT`.
It acts only on an Orca-managed worktree that is merged (the same proof as `caddis_tidy.py --hygiene`) and clean, with
no Orca terminal open in it except this session's own. It deletes the local and remote branch first, then removes
the worktree with `orca worktree rm` (never `--force`). Any other case prints `KEPT` and the reason, and changes
nothing. A `KEPT` worktree is removed later by the Orca sweep at the next session start, after its terminal closes.
This step never fails the merge: if it prints `FAILED`, say so in one line and stop.

## Rules
- Never merge without: green required checks **and** the explicit human deploy-confirm.
- Never delete a branch before its deploy is validated green.
- Never `git add -A`, `git add .` or `git add <dir>`, even after reading `git status`: stage named files only (the guard denies all three, and `git add -u` and `git commit -a`). Commit with `git commit -m "..." -- <files>`, after `git diff --cached --name-only` shows only those files. Never edit a workflow file to make a gate pass.
- Local-only lane: no PR, no merge — refuse.
- Gitea lane: tag-triggered runs after `release_metadata` are expected; verify `deploy_prod` is **skipped** in them.

## Skill reference
Gitea deploy monitoring, prod validation, failure triage: the `deploy-local` skill (ships in the optional `caddis-extras` plugin — enable it with `claude plugin enable caddis-extras`).
GitHub `gh pr merge` / `gh run` usage: the `gh-cli` skill.
