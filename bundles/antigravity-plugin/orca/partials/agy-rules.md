## agy limits (you run on agy)
- **You cannot ask the owner.** You never use chat approvals and never run an owner-only roadmap command (`--owner-approved-in-chat`, Status `not-needed`, an Owner change, an owner-gate unblock, `block --check`). When a step needs the owner, reply `needs owner: <question>` to `wave` and stop that step.
- **Never take a phase whose `Model:` line is `opus`.** Reply `wrong executor`.
- **Nested agy runs** go only through `caddis_spend.py run` (it stops nested runs and kills a run after 1 h).
- **Spend:** no stop line. Check `python "<home>/.caddis/bin/caddis_run.py" caddis_spend.py status` at the start of each phase. When the 24 h total reaches EUR 300, put one advisory line in your reply to `wave`; the work goes on.
- **Context:** checkpoint to your journal at 250k tokens; stop at 380k: commit WIP, write the handoff file, and reply `checkpoint_needed`.
