# The new hub

`/next` is the new hub. The present hub at `/` stays until the owner switches. Both use the same server, login and state.

## What a page reads

- `useHub()` (`hub.tsx`) gives everything: `model`, `selected`, `answer(i)`, `prod`, `at`, `prefs`, `route`.
- `model` (`model.ts`) is the only source of data. Do not read `state` when the model has the value. Add a missing value to
  `buildModel`, with a test.
- A value that is `null` is not known. Say so on the page.
- Words, dates and ages: `text.ts`. Icons: `icons.tsx`. Links: `route.ts` and nothing else.
- Styles: `style.css` already holds the classes of the design for every page. Status colours: `--you`, `--run` (text), `--f-you` (areas).

## How a page plugs in

1. Fill the stub. Each page is a default export and loads on demand from `Shell.tsx`.

| Part | Files | Route |
| --- | --- | --- |
| 2 | `item/ItemPage.tsx` | `#/item/<id>` |
| 2 | `plans/PlansPage.tsx`, `plans/PlanPage.tsx` | `#/plans`, `#/plan/<id>/<step>` |
| 3 | `notes/NotesPage.tsx`, `learn/LearnPage.tsx` | `#/notes`, `#/learn/<guide>` |
| 3 | `search/Search.tsx` | Ctrl K |
| 3 | `replay/Replay.tsx`, `replay/seen.ts` | on Today, `#/changes` |

2. Answers: draw `<Answers item={selected} />` from `today/Answers.tsx`. It has the buttons, the PROD question and the result.
   Never post an action from a page, and never show "approved" yourself.
3. Pipeline: `<Pipeline stages cards kind="plan" />` from `today/Pipeline.tsx` takes any stages and cards.
4. Replay: `setAt(ms)` moves every PR card to its stage of that moment (`stageAt` in `stages.ts`). `setAt(null)` is now.
5. Keys: the shell has J K Enter 1 2 Esc P Ctrl K. A page adds its own listener and calls `preventDefault()` when it uses a key;
   the shell ignores such a key.

## What counts

- `model.waiting` is what needs the owner now: a release, a chat, or something that changed in `NEEDS_YOU_MS`. The rest is
  `model.older`. The owner puts an older item away (`hide`); the server keeps its mark in `~/.caddis/hidden`.
- `work.ts` decides who works on what. A step "in progress" that no chat and no fresh pull request holds is `pause`: it is
  grey, behind the others, and no number counts it (`activeIn`).

## Rules

- CSP: no `style="..."` in HTML text and no inline script. The React `style` prop is fine.
- Tests: `sampleState()` in `test/ui/nextSample.ts` gives a full state with acme/shop data. Then `buildModel(state, items, now)`.
- Build: `vite.next.config.ts`, its own build, so the files of the present page do not change.
