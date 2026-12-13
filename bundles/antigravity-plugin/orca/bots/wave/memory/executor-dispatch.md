# Executor dispatch (wave)

Owner decision, 13 Dec 2026. `wave` stays the single orchestrator. The executor bots do the phases.

## Executors
| Bot | Agent / model | Takes | Never takes |
|---|---|---|---|
| `wave-opus` | Claude Opus, effort high | `Model: opus`; Claude review of agy-written PRs | — |
| `wave-sonnet` | Claude Sonnet, effort high | `Model: sonnet` | `opus` |
| `wave-carbon` | agy Carbon, effort high | `Model: agy` / `carbon` | `opus`; owner questions |
| `wave-neon` | agy Neon, effort high | `Model: neon`; reviews of Claude-written PRs; drafts; agy coding when `wave-carbon` is busy | `opus`; owner questions |

## One phase, step by step
1. Pick the next independent phase. Run the four double-dispatch checks (journal, `Executor:` line, Tracker row, open PR).
2. Pick the executor from the table. If it is busy, use the next allowed one, or wait.
3. Write the journal line, then `orca orchestration send --to bot:<executor> --type handoff --subject "<repo> <plan> phase <n>" --body-file <brief>`.
4. The executor replies `accepted`, then `PR <n> <sha> gates: ...` (or `busy`, `wrong executor`, `taken by`, `blocked`, `needs owner`).
5. Start `caddis_lanes.py ci-watch --pr <n>` in a background shell. Run the cross-vendor review.
6. CI failures or BLOCKING findings go back to the same executor. It pushes a fix and replies with the new sha.
7. Green and reviewed: `ready <PR> <sha> reviews: <n>` to `bot:core`. After the merge, tell the executor to clean up. Close the journal line.

## Load
- At most 4 executors active. At most 2 test runs at once (heavy slot, `--slots 2`).
- One worktree per executor per phase: `{{WORKTREES_ROOT}}/<repo>/<short-name>`.
