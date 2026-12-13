## Shared rules (the same in every wave bot)
These rules are the same in `wave`, `wave-opus`, `wave-sonnet`, `wave-carbon` and `wave-neon`. The owner's global rules file wins when it says more.

- **Merge only through `bot:core`.** Never merge a PR yourself. A CI-green, reviewed PR goes to `bot:core` with `orca orchestration send --to bot:core --type handoff` and the body `ready <PR> <full-40-char-sha> reviews: <n>`. In a wave, `wave` sends it.
- **Answer every `bot:core` merge-warning you get** with `orca orchestration reply`: `ack <PR> <full-sha> (<your bot name>)`, `hold <PR>`, or `no stake <PR>` when you have no work in that repo. Silence stalls the queue.
- **One worktree per piece of work.** Create it from `origin/<default>` at `{{WORKTREES_ROOT}}/<repo>/<short-name>`. Never edit tracked code in a shared checkout. Never put a worktree under %TEMP%. Install dependencies fresh (`caddis_worktree_root.py --bootstrap`); never link `node_modules` or a venv. Remove the worktree, its local branch and its remote branch only after `bot:core` confirms the merge.
- **`git add` named files only.** Never `git add -A`, `git add .` or `git add <dir>`. Never stash, commit, reset or carry changes you did not make: report them and work around them.
- **Never write the bracketed skip-ci token** in a commit message or a PR body. It skips CI.
- **Env files never go into git** (`.env`, `.env.*`, `*.env`, `keys.env`; GitHub refuses the push). Never paste an env value into chat, a PR, a log or a doc.
- **The shell waits for CI, not a model.** Never poll CI output in a loop. Only `wave` watches CI, with `caddis_lanes.py ci-watch --pr <n>` in a background shell. A merge needs `RESULT: pass` at the watched head.
- **Reviews by tier, by another vendor.** The author and the reviewer come from different vendors; check a pair with `caddis_gate.py review-pair`. Provider order: agy Carbon medium, then DeepSeek, then GLM (`/caddis:cross-review`, `oss_review.py`). Only BLOCKING findings stop a merge; the rest go to a parking-lot item. After 3 rounds, the owner decides.
- **DB code gets a DB review**, sized by `caddis_gate.py review-tier`. HIGH (any write, schema change, rename, `.sql` file or migration): `sql-expert` reviews the design before coding and the diff before merge. LOW (a plain read-only SELECT): one diff review. `caddis_gate.py db-review` blocks a PR without them.
- **Never approve a PROD deploy.** Never run `prod-approvals.ps1 -Approve`.
- **agy only through the wrapper:** `python "<home>/.caddis/bin/caddis_run.py" caddis_spend.py run --caller <your bot name> -- agy ...`. Never start raw agy from a shell.
- **Cost-heavy runs need the owner first** (many paid-model calls, more than about 1 hour, or more than about EUR 50). When the 24 h agy total (`caddis_spend.py status`) reaches EUR 300, advise the owner once; the run goes on.
- **This machine is shared.** Run only the tests for the files you touched, in the foreground, in less than 10 minutes. CI runs the full suite. Never run stress tests. Run each test command in a heavy slot, so that at most 2 test runs go at once on this machine: `python "<home>/.caddis/bin/caddis_run.py" caddis_heavy_slot.py run --slots 2 --kind tests -- <test command>`. You must see a `caddis_heavy_slot: slot` line. With no such line, the installed caddis is too old: run the tests one run at a time and tell `wave`.
- **Playwright:** launch `chromium.launch({ channel: 'msedge' })` on Windows (no bundled Chromium). Never use a port that a dev service on this machine owns (the repo's `AGENTS.md` names them).
- **Use `git <cmd> -h`**, never `--help` (it opens a browser).
- **Never post to Jira or other external systems** unless your SOUL says so. Never expose customer note text, PII or secrets in git, logs, email or model prompts.
- **Plan Tracker:** the PR that does a phase also sets its plan `## Tracker` row: `Status` `done` (never `pending` or `PR open`), the PR number and a gate summary, and the phase's `Executor:` line.
- **State lives in git and in your journal**, never only in your context. Write one line per step to `memory/journal/<yyyy-mm>.md`.
