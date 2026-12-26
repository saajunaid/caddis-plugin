/** The search dialog, keyboard first. The shell mounts it when it is open: Ctrl K or the button in the top line. */
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { guideDocs, guideRefs } from '../learn/guides';
import { useWritten } from '../learn/written';
import { useNotes } from '../notes/api';
import { startReplay } from '../replay/Replay';
import { go } from '../route';
import { buildHits, findHits, type Command, type Hit } from './items';

const optId = (n: number): string => `find-opt-${n}`;

export default function Search({ onClose, onTheme }: { onClose: () => void; onTheme: () => void }): JSX.Element {
  const { model, state, prefs, setPrefs } = useHub();
  const { list } = useNotes();
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);

  const commands: Command[] = [
    { label: 'Change light and dark', icon: 'theme', run: onTheme },
    {
      label: 'Replay today',
      icon: 'play',
      run: () => {
        // The time line is under the pipeline, not under the board.
        setPrefs({ board: false });
        startReplay();
      },
    },
    { label: 'Write a note', icon: 'note', run: () => go('#/notes') },
    ...(['full', 'calm', 'off'] as const).map((effects): Command => ({ label: `Effects: ${effects}`, icon: 'fx', run: () => setPrefs({ effects }) })),
    { label: prefs.robot ? 'Hide the robot' : 'Show the robot', icon: 'fx', run: () => setPrefs({ robot: !prefs.robot }) },
    { label: prefs.board ? 'Show the depth' : 'Show as board', icon: prefs.board ? 'depth' : 'board', run: () => setPrefs({ board: !prefs.board }) },
  ];
  const written = useWritten().list;
  const guides = useMemo(
    () => [...guideRefs(guideDocs(state.guide)), ...(written ?? []).map(({ id, title }) => ({ id, title, entries: [] }))],
    [state.guide, written],
  );
  const hits = buildHits(model, list?.notes ?? [], guides, commands);
  const found = findHits(hits, query);
  const at = Math.min(active, found.length - 1);

  // Focus moves in before the first paint, and goes back when the dialog closes.
  useLayoutEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => back?.focus?.({ preventScroll: true });
  }, []);
  // Braces: a new Chrome returns a promise from scrollIntoView, and React would call it as the clean-up.
  useEffect(() => {
    document.getElementById(optId(at))?.scrollIntoView?.({ block: 'nearest' });
  }, [at]);

  const run = (hit: Hit | undefined): void => {
    if (!hit) return;
    onClose();
    if (hit.command) hit.command();
    else if (hit.action.kind === 'route') go(hit.action.href);
    else if (hit.action.kind === 'url') window.open(hit.action.url, '_blank', 'noopener,noreferrer');
  };
  const onKey = (e: KeyboardEvent): void => {
    const n = found.length;
    if (e.key === 'Enter') run(found[at]);
    else if (e.key === 'ArrowDown' && n) setActive((at + 1) % n);
    else if (e.key === 'ArrowUp' && n) setActive((at - 1 + n) % n);
    else if (e.key !== 'Tab') return;
    // Tab stays in the field: the arrows move in the list.
    e.preventDefault();
  };

  return (
    <div id="find" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="fb" role="dialog" aria-modal="true" aria-label="Search">
        <label>
          <Icon name="find" plain />
          <input
            ref={input}
            role="combobox"
            aria-label="Search"
            aria-expanded="true"
            aria-controls="find-list"
            aria-activedescendant={at >= 0 ? optId(at) : undefined}
            placeholder="Find an item, a plan, a step, a note or a guide"
            autoComplete="off"
            spellCheck={false}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={onKey}
          />
          <kbd>Esc</kbd>
        </label>
        <ul id="find-list" role="listbox" aria-label="Results">
          {found.map((h, i) => (
            <li key={h.id} role="presentation">
              <button
                type="button"
                id={optId(i)}
                role="option"
                aria-selected={i === at}
                tabIndex={-1}
                className={i === at ? 'on' : ''}
                onMouseMove={() => setActive(i)}
                onClick={() => run(h)}
              >
                <Icon name={h.icon} />
                <b>{h.label}</b>
                <span>{h.hint}</span>
              </button>
            </li>
          ))}
          {found.length === 0 && <li className="q" role="presentation">Nothing found.</li>}
        </ul>
      </div>
    </div>
  );
}
