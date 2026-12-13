# Executor playbook (wave executors)

Owner decision, 13 Dec 2026. `bot:wave` orchestrates. Executors do one phase each.

## Replies to a handoff
| Reply | When |
|---|---|
| `accepted <repo> <plan> phase <n>` | At once, when you are free. |
| `busy <repo> <plan> phase <n>` | You already hold a phase. Do not start the new one. |
| `wrong executor` | The `Model:` line is not one you take. |
| `taken by <who>` | The Tracker row is `done`, the `Executor:` line names another executor, or an open PR does it. |
| `needs owner: <question>` | A step needs the owner (agy bots always send this instead of asking). |
| `blocked: <reason>` | You cannot go on. Give the exact error. |
| `PR <n> <full-40-char-sha> gates: <summary>` | The PR is open and the local gates are green. Your part ends here. |

## Who takes what
| `Model:` line | Executor |
|---|---|
| `opus` | `wave-opus` (never an agy bot) |
| `sonnet` | `wave-sonnet` |
| `agy` / `carbon` | `wave-carbon`; `wave-neon` when `wave-carbon` is busy |
| `neon` | `wave-neon` |

## Worktree
`{{WORKTREES_ROOT}}/<repo>/<short-name>`, from `origin/<default>`. One per phase. Remove it, with its local and remote branch, after `wave` says `bot:core` merged the PR.

## Tests
Touched tests only, in the foreground, under 10 minutes, each in a heavy slot:
`python "<home>/.caddis/bin/caddis_run.py" caddis_heavy_slot.py run --slots 2 --kind tests -- <test command>`
