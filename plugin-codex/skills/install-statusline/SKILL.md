---
name: install-statusline
description: Install the caddis status line into Claude Code and agy — one renderer, once per machine
---

# /install-statusline — set up the status bar

Wire the caddis status line into Claude Code and agy on this machine. One Python renderer serves
both hosts at **user scope**, so every project gets the same bar with no per-project copy to drift.

## What the user gets

Claude Code:

```
⌂ my-app | ⎇ main ●1 ?2 | ◆ Opus 5.6 high | ◉ ▰▰▰▱▱▱▱▱ 41% 412k | my-feature
```

agy (Antigravity):

```
◐ working | ◆ Neon high | ⌂ my-app | ⎇ main ●3 | ◉ ▰▱▱▱▱▱▱▱ 14% 84k | $0.42
```

- Pure Unicode glyphs, `|` between items, one line.
- Quiet when clean: a clean git tree shows `⎇ main` with no marks; missing live state or missing cost hides that item.
- Near the compaction limit (80% of the way there), the context item adds `<N>k to compact`. For Claude Code the
  limit follows `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`; without it, the window less a 33k reserve. agy sends no limit, so its bar has no count down.
- `<work>` comes from `.caddis/session-state/<session-id>.live.json`; with no such file there is no item. Claude Code bar only.
- Narrow terminals drop whole items, the least useful first, and never wrap.

## Run it

Find the renderer in this install and run the first path that exists:

- `${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_statusline.py`
- `claude-harness/scripts/caddis_statusline.py` (inside the caddis source repo)

Then:

```bash
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_statusline.py" --install          # both hosts
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_statusline.py" --install --host claude
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_statusline.py" --install --host agy
python "${HOME}/.codex/plugins/cache/caddis/caddis-codex/1.3.273/scripts/caddis_statusline.py" --install --dry-run # print, write nothing
```

`--install` does four things:

1. Copies the renderer to `~/.caddis/statusline.py` (backing up an existing copy to `~/.caddis/statusline.py.bak`).
2. Creates `~/.caddis/statusline.json` with the default toggles if missing; never overwrites an existing file.
3. Backs up each host's `settings.json` to `settings.json.bak-caddis-statusline`.
4. Sets `statusLine` in `~/.claude/settings.json` and `~/.gemini/antigravity-cli/settings.json` (plus `title` in agy), preserving all other keys. A host that is not installed is skipped.

Report the tool's output to the user and note that the bar appears on the **next** session.

## Verify

```bash
python ~/.caddis/statusline.py --check                        # what is wired where
python ~/.caddis/statusline.py --sample --profile claude      # preview, no host needed
python ~/.caddis/statusline.py --sample --profile agy
```

`--check` exits non-zero when a host's `statusLine` is missing or points elsewhere.

## Change the look

Edit `~/.caddis/statusline.json`. Every key is optional; a missing file uses defaults.

| key | default | what it controls |
|---|---|---|
| `color` | `true` | ANSI colour |
| `icons` | `true` | Unicode glyphs (plain BMP Unicode, not Nerd Font or emoji) |
| `progress_bar` | `true` | the `▰▰▰▱▱▱▱▱` context bar |
| `bar_width` | `8` | bar cells |
| `thinking` | `false` | show agy's `thinking` state |
| `git` | `true` | branch, staged/unstaged/untracked counts, ahead/behind |
| `separator` | `"\|"` | item separator |

Config changes apply on the next render with no reinstall.

## Notes for you, not the user

- Never hand-edit either `settings.json` to wire this. `--install` merges and writes back safely.
- To roll back the renderer, copy `~/.caddis/statusline.py.bak` back over `~/.caddis/statusline.py`.
