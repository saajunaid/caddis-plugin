/** The notes of one plan, with a field. The plan page shows it at its side. */
import { plural } from '../text';
import { addNote, changeNote, useNotes } from './api';
import { NoteField } from './NoteField';

export function PlanNotes({ repo, planId }: { repo: string; planId: string }): JSX.Element {
  const notes = useNotes();
  const mine = (notes.list?.notes ?? []).filter((n) => n.plan === planId);
  const done = mine.filter((n) => n.done).length;
  return (
    <section aria-label="Notes on this plan">
      <h2>Notes on this plan</h2>
      {notes.error && <p className="note-line bad" role="alert">{notes.error}</p>}
      {!notes.list && !notes.error && <p className="q">Loading…</p>}
      {mine.filter((n) => !n.done).map((n) => (
        <p key={n.id} className="my txt" data-testid="plan-note">
          {n.text}
          <button type="button" className="lk" onClick={() => void notes.run(() => changeNote(n.id, { done: true }))}>Done</button>
        </p>
      ))}
      {done > 0 && <p className="q"><a className="lk" href="#/notes">{plural(done, 'done note')}</a></p>}
      <NoteField key={planId} label="New note on this plan" save="Save note" onSave={(text) => notes.run(() => addNote({ text, repo, plan: planId }))} />
    </section>
  );
}
