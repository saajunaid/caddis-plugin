---
name: cross-review
description: Cross-vendor code review of the current diff — a second-vendor model (agy Carbon by default; DeepSeek, GLM or any OpenAI-compatible endpoint) reviews your changes to catch bugs a same-vendor reviewer misses
---

# /caddis:cross-review — a second-vendor set of eyes on your diff

Run a cross-vendor review of the current changes with a DIFFERENT model family than the one that wrote them
(default **agy Carbon** since 2026-10-21 — it needs no key; DeepSeek and GLM are fallbacks). Use after a phase
is green and before you commit, or for a second opinion on a risky diff. This is the *cross-vendor*
complement to the `code-review` skill (in the optional caddis-extras plugin), not a replacement.

## Step 0 — check the key BEFORE reading the diff

```bash
python "$TOOL" --check-config      # resolve $TOOL first, see "Run it" below
```

Exit 0 means ready; it prints which providers are available (agy-carbon needs no key, only agy on PATH and caddis_spend.py). **Exit 3 means nothing is configured —
STOP and ask the user now.** Do not proceed to the review, and do not silently skip it.

Ask with `AskUserQuestion`: which provider to set up (DeepSeek, GLM, or another OpenAI-compatible
endpoint), then write the key they give you to `~/.caddis/keys.env` as `DEEPSEEK_API_KEY=<key>` (or
the matching variable) and re-run the check. **The keys file lives outside every git repo, so it
cannot be committed by accident. Never put a key in the repo, in a command, or in your reply.**

**Why asking is the fix, and why the script does not do it.** This used to fail at the point of use
— mid-task, with a commit pending, which is the worst moment to go hunting for a credential. A
command that fails once at an inconvenient moment does not get retried, so the safety check is
quietly lost and nothing records that it was lost. But `oss_review.py` also runs headless, from CI
and from `claude -p` sessions, where a prompt on stdin does not ask a question — it hangs forever.
So the script answers *"is it configured?"* and **you** do the asking.

If a key exists for a different provider than the one requested, the error names it and gives you
the exact flag (`--provider glm`). Read the message before concluding anything is missing.

**Key precedence:** `REVIEW_API_KEY` > the provider's own env var (`DEEPSEEK_API_KEY` /
`GLM_API_KEY`) > `OSS_API_KEY` > the keys file (`~/.caddis/keys.env`, overridable via
`CADDIS_KEYS_FILE`). Details: the `coding/cross-review` skill and the **Providers & keys** guide.

## Run it
Resolve the tool path deterministically — check only these two exact locations, in order, and
**never search the filesystem for it** (see Rules below):
```bash
# THE PLUGIN COPY WINS. It is the one `caddis update` refreshes; a vendored copy is a snapshot
# of whatever caddis shipped the day someone copied it, and it never updates again.
if [ -f "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.279/scripts/oss_review.py" ]; then
  TOOL="${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.279/scripts/oss_review.py"
  # A vendored copy that DIFFERS is a live hazard, not a curiosity — say so, do not stay silent.
  if [ -f ".github/tools/oss_review.py" ]      && ! diff -q ".github/tools/oss_review.py" "$TOOL" >/dev/null 2>&1; then
    echo "[cross-review] WARNING: .github/tools/oss_review.py differs from the caddis copy and is"
    echo "               being IGNORED. Delete it, or keep the local change deliberately."
  fi
elif [ -f ".github/tools/oss_review.py" ]; then
  TOOL=".github/tools/oss_review.py"   # no plugin present — the vendored copy is all there is
else
  echo "oss_review.py not found at either known location — report this and stop. Do NOT search for it."
  exit 3
fi
```

> **Why the plugin copy is first.** It used to be second. On 2026-08-10 a repo ran a stale vendored
> `oss_review.py` and got `REVIEW: CLEAN` on a database write path that was never reviewed. The bug
> had been fixed on 2026-08-01 — the fix just never reached the caller, because a file someone
> copied weeks earlier silently won. `caddis_gate.py vendor-drift` now fails on the same condition.
```
python "$TOOL" $ARGUMENTS                                # pass the user's flags THROUGH, raw
python "$TOOL"                                           # no arguments: agy Carbon eyes on the working tree
```

**`$ARGUMENTS` goes through raw, and must not be re-prefixed.** Callers are told to type the flag
themselves — `feature-plan.md` emits `/caddis:cross-review --range main..HEAD` into every plan it
writes. This line used to prefix the flag itself, which turned that into a doubled
`--range --range main..HEAD` and made every plan-emitted call fail. Whatever the user typed is already a complete flag list:

```
/caddis:cross-review                          -> the working tree, agy Neon high
/caddis:cross-review --range main..HEAD       -> that range
/caddis:cross-review --provider glm           -> GLM eyes
/caddis:cross-review --author agy --tier 2    -> Claude Opus reviews agy-written code
/caddis:cross-review --author claude          -> agy Neon high reviews Claude-written code
```
Optional: `--base-url <url>`, `--model <id>` (env always overrides the preset).

**A large diff is batched, not refused.** Over `REVIEW_MAX_DIFF_CHARS` (default 60,000) the tool splits
on whole-file boundaries and reviews each batch, and the verdict is CLEAN only if every batch is. agy gets
the prompt on stdin (stream-json), not on the command line, so agy batches follow only
`REVIEW_MAX_DIFF_CHARS`, the same as every other provider. Exit **4** means a **single file** over the
60,000 ceiling, or more batches than the cap. When you see it, review that one file separately, not a
narrower `--range`; don't raise `--max-diff-chars` blind.

**The verdict is the last line.** Only the last non-empty line of the reply counts, and it must be
exactly `REVIEW: CLEAN` or `REVIEW: BLOCKING`. A reply that quotes the marker earlier and ends some other
way has no verdict (exit 4). An explicit `--range` with no changes is exit **3** (a review of nothing is not
CLEAN); the working tree with no changes is still CLEAN. When the secret filter drops some files, the
output ends with `REVIEW-SCOPE: PARTIAL (<n> file(s) excluded by the secret filter: <names>)` and then the
overall `REVIEW:` line. The exit code does not change, but the excluded files were **not reviewed**: say so,
and never report the result as a full CLEAN.

**Do not alternate providers on a schedule.** The order is the owner policy (21 Oct 2026): **agy Carbon,
then DeepSeek, then GLM** (`REVIEW_ORDER` in `oss_review.py`). A named `--provider` goes first; on a provider failure
(HTTP 429, any 5xx, a timeout, a connection error, an empty reply) the tool moves to the next one in
that order and prints which provider gave the verdict. A provider with no key is skipped. agy runs
through `caddis_spend.py run` (usage log, time limit, depth guard; no spend cap); if it refuses (exit 75), agy is skipped. On a 429 the tool
waits for `Retry-After` once (at most 60 s); it never splits the diff because of a 429 or an empty
reply. A custom endpoint (`--base-url`/`--model`) never falls back. Name a provider only when you have
a reason.

**Change the default.** The first provider comes from `--provider`, then the process env `REVIEW_PROVIDER`, then
`REVIEW_PROVIDER` in `~/.caddis/keys.env`, then agy (`agy-carbon`). The others follow in `REVIEW_ORDER`. To make DeepSeek the default again, add `REVIEW_PROVIDER=deepseek` to ~/.caddis/keys.env.

**Pick the agy model.** `--agy-model <id>` (or `REVIEW_AGY_MODEL`, in the env or in `~/.caddis/keys.env`) sets the first agy model. The flag wins over the env, and the env wins over the keys file. The default is `gemini-4-neon-high`. A bad id exits 4.
`REVIEW_AGY_FALLBACK` is a comma list of agy models tried after the first one. The default is `gemini-4-carbon-medium` (owner decision, 20 Nov 2026). Neon high scored 1.5625 against Carbon medium 1.533, a tie. Neon high finished 20 of 20 runs; Carbon medium did not run in 4 of 20 and hit 429s. Neon high took 432 s against 782 s and costs USD 3/15 per 1M tokens against Carbon USD 4/20 from 1 Dec 2026. Report: `.caddis/reviews/2026-11-19-neon-high-benchmark.md`. An empty value (`REVIEW_AGY_FALLBACK=`) means none and beats the keys file. The tool moves to the next agy model on ANY failure of the current one: a quota error, an error status, a stall or a timeout. On a quota error (`RESOURCE_EXHAUSTED`, `code 429`, `TPM quota`) it prints `agy <model> rate-limited (429); trying <next>`. On any other failure it prints `agy <model> failed (<reason>); trying <next>`. A model that failed and has a next model is not called again in the same run. The last agy model is skipped for the rest of the run only after a quota error; after any other failure, the next batch tries it again.
A caddis_spend refusal or a missing agy skips agy and moves to the next provider. After the last agy model, the order goes on to DeepSeek and GLM. The "reviewed by" line names the agy model that gave the verdict. agy has a 5-minute stream idle timeout, and the tool has no way to lengthen it. Carbon high stalled on it; Neon high did not in 20 runs.

## Interpret the exit code
- **0 — REVIEW: CLEAN** → no blocking issues. Proceed.
- **1 — REVIEW: BLOCKING** → read the printed findings, then **FIX each blocking item** (or explicitly
  justify why one is a false positive). Fix it, then re-review only the fix diff. After 3 rounds, ask the owner (rule 3).
- **4 — error** → no verdict parsed, or a git/endpoint failure. Read stderr; do NOT treat as clean.
- **3 — could not run** → no key (see Prerequisite), the secret filter refused, an explicit `--range` has
  no changes, a same-vendor review refused (`--author` and the chosen provider share a vendor), or every provider
  failed (429, 5xx, timeout, empty reply). Read stderr. A provider failure is not a verdict: re-run later.

## Three rules: one attempt, one review
1. **Think before you send.** Before a task goes to any coder, write its edge cases and check the facts it depends on (one query or one file read).
2. **Run it before review.** The coder runs only the tests of the files it touched, in the foreground, each command under 10 minutes (split into parts if needed). Name the exact commands in the task. Never start the full suite in the background and never wait on a monitor for it: CI runs the full suite on every PR. Then run the change once on real data.
3. **Review by tier.** Run `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.279/scripts/caddis_gate.py" review-tier --range <base>...HEAD` (add `--plan <plan> --phase <N>` inside a plan; no `TIER:` line means tier 2).
   Tier 0: gates only. Tier 1-small: your self-check only. Tier 1: one review by another vendor; stop at
   the first CLEAN. Tier 2: one review by another vendor (two only when the owner asks). Fix blocking findings only;
   park the rest. Re-review only the fix diff, and only when the fix changed logic. After 3 rounds, ask the owner.
   Each round uses a fresh reviewer: a new agent or a new `/caddis:cross-review` run. Never continue an earlier round's reviewer (no SendMessage).

**Area reviewers.** `review-tier` also prints an `AREA:` line. For each name on it, dispatch that subagent once, at the end of the phase, after the tier review.
- `security-analyst`: review `git diff <base>...HEAD`.
- `sql-expert` (or the reviewer set in `[db_review] reviewer`): it comes from the `DB:` line and runs in the DB DIFF step; its `blocking` findings are blocking. An ETL reviewer (`data-engineer`) runs only when the repo sets `[db_review] etl_reviewer`.
  For the DB reviewer, run `python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.279/scripts/caddis_gate.py" db-review --stage diff --print-brief` and paste its output into the reviewer's prompt: it holds the SQL Server load checklist.
- `ui-design-reviewer`: give it the app URL from the phase exit gate, or the run command in `.caddis/PROJECT-FACTS.md`. If no app is running, write `UI review skipped: no running app` in the review file.
- Security findings of `critical` or `high` severity are blocking. UI findings that break use or WCAG AA are blocking. Fix them under the same 3-round limit. Park all other findings in the parking lot.
- `AREA: none`: run nothing extra.

A diff over the batch ceiling is split into batches. Each batch prompt lists every file in the
change, so a batch does not report the others as missing.

## On a PR: record the review

On a PR, the required `review-check` reads review records, not `.caddis/reviews/` files. After the verdict, push, then post the record:

```bash
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.279/scripts/caddis_gate.py" review-record --pr <n> --repo <owner/repo> \
  --reviewer <provider-or-agent> --verdict CLEAN|BLOCKING [--summary-file <file>]
```

- The record names the pushed head. A push after the record makes it stale: review again and record again.
- The command refuses a dirty tree and a head that is not the PR head. Then it re-runs `review-check`.
- Area reviewers (`security-analyst`, `ui-design-reviewer`) and `sql-expert` record under their own names.
- A `.caddis/reviews/` file is a copy only. It never counts.

## Rules
- Read-only second opinion — the tool never edits, commits, or pushes. YOU apply fixes in the main thread.
- Treat exit **3 or 4** as blocking-unknown, never as approval (the tool is fail-closed by
  design). 3 = could not run, 4 = ran and produced nothing usable. **Exit 2 is not
  emitted by this tool** — across caddis 2 always means an advisory note, and a review
  has no advisory verdict.
- A different vendor means a different style; weigh its findings on merit, don't cargo-cult them.
- Save review notes in `.caddis/reviews/`, never in `.caddis/parking-lot/`: that folder holds only items to do later, one item per file, `type: parking-lot` (`/caddis:park`).
- **Never use `find`, `Get-ChildItem -Recurse`, or any other filesystem-wide search to locate
  `oss_review.py`.** Check only the two paths above. On Git Bash under Windows, `find /` (or any
  search rooted at `/`) walks every mounted drive, not just the repo — it can hang or take minutes.
  If neither path exists, stop and report it; don't go hunting for the file.
