/** Notes, `#/notes` and `#/notes/<id>`. The text of a note is shown as text, never as HTML. */
import { useEffect, useState } from 'react';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { go, planHref } from '../route';
import { dayText, plural } from '../text';
import { addNote, changeNote, deleteNote, restoreNote, useNotes, type Note, type Notes } from './api';
import { LinkSelect, linkText, NO_LINK, NoteField, type Link } from './NoteField';

/** The first line is the title, the rest is the text. */
export const splitNote = (text: string): [string, string] => {
  const [first = '', ...rest] = text.split('\n');
  return [first, rest.join('\n').trim()];
};

function NoteRow({ note, notes, chosen, onDeleted }: { note: Note; notes: Notes; chosen: boolean; onDeleted: (id: string) => void }): JSX.Element {
  const { model } = useHub();
  const [edit, setEdit] = useState<Link | null>(null);
  const [title, rest] = splitNote(note.text);
  const where = linkText(model, note);
  if (edit) {
    return (
      <article className="note" id={`n-${note.id}`}>
        <NoteField
          label="Change the note"
          save="Save changes"
          initial={note.text}
          autoFocus
          onCancel={() => setEdit(null)}
          onSave={async (text) => {
            const ok = await notes.run(() => changeNote(note.id, { text, ...edit }));
            if (ok) setEdit(null);
            return ok;
          }}
        >
          <LinkSelect model={model} link={edit} onChange={setEdit} />
        </NoteField>
      </article>
    );
  }
  return (
    <article className={`note${chosen ? ' on' : ''}${note.done ? ' old' : ''}`} id={`n-${note.id}`} data-testid="note">
      <header>
        <b>{title}</b>
        {note.done && <span className="t-done"><Icon name="done" />Done</span>}
      </header>
      {rest && <p className="txt">{rest}</p>}
      <p className="q">
        <span>
          {where && (note.plan ? <a className="lk" href={planHref(note.plan)}>{where}</a> : where)}
          {where && ', '}
          {dayText(note.created)}
        </span>
        <button type="button" className="lk" onClick={() => void notes.run(() => changeNote(note.id, { done: !note.done }))}>
          {note.done ? 'Open again' : 'Mark as done'}
        </button>
        <button type="button" className="lk" onClick={() => setEdit({ repo: note.repo, plan: note.plan })}>Edit</button>
        <button
          type="button"
          className="lk"
          onClick={() => void notes.run(() => deleteNote(note.id)).then((ok) => ok && onDeleted(note.id))}
        >
          Delete
        </button>
      </p>
    </article>
  );
}

export default function NotesPage(): JSX.Element {
  const { model, route } = useHub();
  const notes = useNotes();
  const [link, setLink] = useState<Link>(NO_LINK);
  const [deleted, setDeleted] = useState<string | null>(null);
  const [showDone, setShowDone] = useState(false);
  const chosen = route.args[0] ?? null;
  const all = notes.list?.notes ?? [];
  const open = all.filter((n) => !n.done);
  const done = all.filter((n) => n.done);
  const found = all.find((n) => n.id === chosen);

  useEffect(() => {
    if (found?.done) setShowDone(true);
  }, [found?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  // A done note is on the page only after "show done": then it can be scrolled to.
  const onPage = found !== undefined && (!found.done || showDone);
  useEffect(() => {
    if (onPage) document.getElementById(`n-${found.id}`)?.scrollIntoView?.({ block: 'center' });
  }, [found?.id, onPage]); // eslint-disable-line react-hooks/exhaustive-deps

  const row = (n: Note): JSX.Element => <NoteRow key={n.id} note={n} notes={notes} chosen={n.id === chosen} onDeleted={setDeleted} />;
  return (
    <>
      <div className="head">
        <h1>{notes.list ? plural(open.length, 'note') : 'Notes'}</h1>
        <span className="q">Ideas and problems that are not a plan yet</span>
      </div>
      <div className="nts">
        <section className="panel" aria-label="Notes" aria-busy={!notes.list && !notes.error}>
          {notes.error && (
            <p className="note note-line bad" role="alert">
              {notes.error} <button type="button" className="lk" onClick={() => void notes.reload()}>Try again</button>
            </p>
          )}
          {deleted && (
            <p className="note q" role="status">
              The note is deleted.
              <button type="button" className="lk" onClick={() => void notes.run(() => restoreNote(deleted)).then((ok) => ok && setDeleted(null))}>Undo</button>
            </p>
          )}
          {!notes.list && !notes.error && <p className="note q">Loading…</p>}
          {notes.list && all.length === 0 && <p className="note q">No note yet. Write the first one.</p>}
          {chosen && notes.list && !found && (
            <p className="note q">That note is not there. <button type="button" className="lk" onClick={() => go('#/notes')}>All notes</button></p>
          )}
          {open.map(row)}
          {done.length > 0 && (
            <p className="note q">
              <button type="button" className="lk" aria-expanded={showDone} onClick={() => setShowDone(!showDone)}>
                {showDone ? 'Hide' : 'Show'} {plural(done.length, 'done note')}
              </button>
            </p>
          )}
          {showDone && done.map(row)}
          {notes.list && notes.list.unread > 0 && (
            <p className="note q">{plural(notes.list.unread, 'file')} in the notes folder could not be read.</p>
          )}
          {notes.list && notes.list.more > 0 && <p className="note q">{plural(notes.list.more, 'older note')} not shown.</p>}
        </section>
        <aside className="mar">
          <section className="panel cmp">
            <h2>Write a note</h2>
            <NoteField
              label="New note"
              save="Save note"
              placeholder="One idea or one problem."
              onSave={async (text) => {
                const ok = await notes.run(() => addNote({ text, ...link }));
                if (ok) setDeleted(null);
                return ok;
              }}
            >
              <LinkSelect model={model} link={link} onChange={setLink} />
            </NoteField>
          </section>
        </aside>
      </div>
    </>
  );
}
