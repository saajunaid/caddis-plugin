---
description: Print this session's task list (name, id, every task with its status)
argument-hint: [--open]
stage: continuity
disable-model-invocation: true
---

# /caddis:tasks — print this session's task list

Run this command (`<home>` is your home folder, with forward slashes):

```bash
python "<home>/.caddis/bin/caddis_run.py" session_state.py tasks-show
```

If `$ARGUMENTS` contains `--open`, pass `--open` to the command.

Print the command's output verbatim in a fenced code block, and nothing else.
