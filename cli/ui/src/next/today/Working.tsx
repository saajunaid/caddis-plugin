import { useHub } from '../hub';
import { Icon } from '../icons';
import { outside } from '../route';
import { plural, repoName } from '../text';
import type { Chat } from '../work';

const NAMES = 6;

function Row({ chat: { state, name, age, text, repo, goal, href } }: { chat: Chat }): JSX.Element {
  const words = [
    <Icon key="i" name={state === 'you' ? 'you' : 'run'} />, <b key="b">{name}</b>, <em key="e">{age}</em>,
    <span key="s">{state === 'you' ? 'Waits for you. ' : ''}{text}</span>, <small key="g">{repoName(repo)}{goal ? `: ${goal}` : ''}</small>,
  ];
  return <li>{href ? <a href={href} {...outside(href)}>{words}</a> : <div>{words}</div>}</li>;
}

/** The chats that work, then the ones that wait for the owner, then the quiet ones in one line. */
export function Working(): JSX.Element {
  const { chats } = useHub().model;
  const busy = chats.filter((c) => c.state === 'run');
  const idle = chats.filter((c) => c.state === 'idle').map((c) => c.name);
  const shown = chats.filter((c) => c.state !== 'idle');
  return (
    <section className="working" aria-label="Working now" data-testid="working">
      <h3 className="t-run"><Icon name="run" />Working now <em>{busy.length}</em></h3>
      {busy.length === 0 && <p className="q">No chat works now.</p>}
      {shown.length > 0 && <ul className="wk">{shown.map((c) => <Row key={c.id} chat={c} />)}</ul>}
      {idle.length > 0 && (
        <p className="q">
          {plural(idle.length, 'chat')} {idle.length === 1 ? 'is' : 'are'} idle: {idle.slice(0, NAMES).join(', ')}{idle.length > NAMES ? ` and ${idle.length - NAMES} more` : ''}
        </p>
      )}
    </section>
  );
}
