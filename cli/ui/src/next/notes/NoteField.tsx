/** The parts that the notes page and the notes of a plan share: the field, and the choice of a link. */
import { useState, type ReactNode } from 'react';
import type { HubModel } from '../model';
import { plural, repoName } from '../text';
import { MAX_NOTE_BYTES, textBytes } from './api';

export interface Link {
  repo: string | null;
  plan: string | null;
}

export const NO_LINK: Link = { repo: null, plan: null };
const value = (l: Link): string => JSON.stringify([l.repo, l.plan]);

/** The words of a link, for example "shop, basket". */
export function linkText(model: HubModel, link: Link): string {
  const plan = link.plan ? (model.plans.find((p) => p.id === link.plan)?.name ?? link.plan.split('/').pop()!) : null;
  return [link.repo ? repoName(link.repo) : null, plan].filter(Boolean).join(', ');
}

export function LinkSelect({ model, link, onChange }: { model: HubModel; link: Link; onChange: (link: Link) => void }): JSX.Element {
  const repos = [...new Set([...model.plans, ...model.prs].map((x) => x.repo))].sort();
  const known = [NO_LINK, ...repos.map((repo) => ({ repo, plan: null })), ...model.plans.map((p) => ({ repo: p.repo, plan: p.id }))];
  // A link to a plan that is done now stays a choice, so that an edit does not drop it.
  const gone = known.some((k) => value(k) === value(link)) ? null : link;
  return (
    <select
      className="pick"
      aria-label="Link to"
      value={value(link)}
      onChange={(e) => {
        const [repo, plan] = JSON.parse(e.target.value) as [string | null, string | null];
        onChange({ repo, plan });
      }}
    >
      <option value={value(NO_LINK)}>No link</option>
      {gone && <option value={value(gone)}>{linkText(model, gone)}</option>}
      {repos.map((repo) => (
        <optgroup key={repo} label={repo}>
          <option value={value({ repo, plan: null })}>{repoName(repo)}, no plan</option>
          {model.plans.filter((p) => p.repo === repo).map((p) => (
            <option key={p.id} value={value({ repo, plan: p.id })}>{p.name}</option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

interface Props {
  label: string;
  save: string;
  initial?: string;
  placeholder?: string;
  autoFocus?: boolean;
  /** Between the field and the button: the choice of a link. */
  children?: ReactNode;
  /** True: the text is saved, so the field can be empty again. */
  onSave: (text: string) => Promise<boolean>;
  onCancel?: () => void;
}

/** A text field with its button. Ctrl Enter saves. The text stays in the field when the save fails. */
export function NoteField({ label, save, initial = '', placeholder, autoFocus, children, onSave, onCancel }: Props): JSX.Element {
  const [text, setText] = useState(initial);
  const [busy, setBusy] = useState(false);
  const size = textBytes(text.trim());
  const over = size > MAX_NOTE_BYTES;
  const ready = !busy && !over && text.trim() !== '';
  const submit = (): void => {
    if (!ready) return;
    setBusy(true);
    void onSave(text).then((ok) => {
      setBusy(false);
      if (ok) setText(initial);
    });
  };
  return (
    <form
      className="nf"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <textarea
        aria-label={label}
        placeholder={placeholder}
        autoFocus={autoFocus}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            submit();
          } else if (e.key === 'Escape' && onCancel) {
            e.preventDefault();
            onCancel();
          }
        }}
      />
      {over && <p className="note-line bad">The note is larger than 20 KB: {plural(size - MAX_NOTE_BYTES, 'byte')} too many.</p>}
      {children}
      <span className="nfb">
        <button type="submit" className="b" disabled={!ready}>{save}</button>
        {onCancel && <button type="button" className="lk" onClick={onCancel}>Cancel</button>}
      </span>
    </form>
  );
}
