import type { Release } from '../../../../src/hub/prod.js';
import { useHub } from '../hub';
import { Icon } from '../icons';
import type { WaitItem } from '../model';

const WARNING = /^(Database change|Permission or workflow change|Changed files): /;
const split = (fact: string): [string, string] => {
  const at = fact.indexOf(': ');
  return at < 0 ? ['', fact] : [fact.slice(0, at), fact.slice(at + 2)];
};

/** What the server found when it checked the run: warnings first, then the facts and the commits that go live. */
export function ReleaseFacts({ release }: { release: Release }): JSX.Element {
  const warnings = release.facts.filter((f) => WARNING.test(f)).map(split);
  const facts = release.facts.filter((f) => !WARNING.test(f)).map(split);
  const commits = release.commits === null ? ['Not known. Open the run and look.'] : release.commits.length > 0 ? release.commits : ['None'];
  return (
    <>
      {warnings.map(([name, value]) => (
        <p key={name} className="warn"><Icon name="db" plain /><span><b>{name}.</b> {value}</span></p>
      ))}
      <dl className="facts">
        {facts.map(([name, value], i) => [<dt key={i}>{name}</dt>, <dd key={`${i}:`}>{value}</dd>])}
        <dt>Goes live</dt>
        <dd>{commits.map((c, i) => <div key={i}>{c}</div>)}</dd>
      </dl>
    </>
  );
}

/** The question and what the server found, while a release waits for its second answer. Nothing otherwise. */
export function ProdQuestion({ item }: { item: WaitItem }): JSX.Element | null {
  const { prod } = useHub();
  if (prod?.id !== item.id || (prod.step !== 'confirm' && prod.step !== 'approving')) return null;
  return (
    <div role="group" aria-label="Confirm the PROD release" data-testid="prod-confirm">
      <p className="sure"><b>Release {item.repo} to PROD now?</b> The hub reads GitHub again. It refuses if the run is not the newest one on main.</p>
      <ReleaseFacts release={prod.release} />
    </div>
  );
}

/** Put an older item away, or show it again. */
export function HideButton({ item, className = 'b' }: { item: WaitItem; className?: string }): JSX.Element {
  const { hide, at } = useHub();
  const words = item.group === 'hidden' ? 'Show again' : 'Not needed any more';
  return <button type="button" className={className} disabled={at !== null} aria-label={`${words}: ${item.title}`} onClick={() => void hide(item, item.group !== 'hidden')}>{words}</button>;
}

/** The buttons of one item and the result of the last press. Every page uses this one. */
export function Answers({ item }: { item: WaitItem }): JSX.Element {
  const { prod, answer, confirmProd, cancelProd, noteOf, at } = useHub();
  const mine = prod?.id === item.id ? prod : null;
  if (mine?.step === 'confirm' || mine?.step === 'approving') {
    const sent = mine.step === 'approving';
    return (
      <>
        <button type="button" className="b p" disabled={sent || at !== null} onClick={confirmProd} data-testid="prod-yes">
          {sent ? 'Sending to GitHub…' : 'Yes, release to PROD'}
        </button>
        {/* The focus goes to "Go back", so a second Enter never releases. */}
        <button type="button" className="b" autoFocus disabled={sent} onClick={cancelProd}>Go back<kbd>Esc</kbd></button>
      </>
    );
  }
  const note = mine?.step === 'refused' ? { text: mine.reason, tone: 'bad' } : noteOf(item);
  const inChat = item.answers[0]?.kind === 'copy' && item.kind !== 'waiting';
  return (
    <>
      {item.answers.map((a, i) => {
        const reading = a.kind === 'prod' && mine?.step === 'checking';
        return (
          <button
            key={a.label}
            type="button"
            className={i === 0 ? 'b p' : 'b'}
            disabled={at !== null || reading}
            onClick={() => answer(i)}
            data-testid={`answer-${i + 1}`}
          >
            {reading ? 'Reading GitHub…' : a.label}
            {!reading && <kbd>{i + 1}</kbd>}
          </button>
        );
      })}
      {item.group !== 'now' && <HideButton item={item} />}
      {note && <p className={`note-line ${note.tone}`} role="status" data-testid="answer-note">{note.text}</p>}
      {!note && (inChat || item.group === 'older') && (
        <p className="note-line">{[inChat && 'Answer this in a chat.', item.group === 'older' && '“Not needed any more” only hides it here.'].filter(Boolean).join(' ')}</p>
      )}
    </>
  );
}
