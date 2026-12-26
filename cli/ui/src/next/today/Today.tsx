import { Mark } from '../brand/Brand';
import { useHub } from '../hub';
import { Icon, type IconName } from '../icons';
import { GROUPS, type HubModel, type WaitItem } from '../model';
import { SinceLine, TimeLine } from '../replay/Replay';
import { go, itemHref, stageHref } from '../route';
import { prNote, STAGES } from '../stages';
import { Gaps } from '../states';
import { ageText, plural, repoName } from '../text';
import { Answers, ProdQuestion } from './Answers';
import { Board } from './Board';
import { Pipeline } from './Pipeline';
import { useEffect, useRef } from 'react';

const isPhone = (): boolean => window.innerWidth < 761;

function Headline(): JSX.Element {
  const { model } = useHub();
  const { waiting, running, review, blocked } = model.counts;
  const text = waiting > 0 ? `${waiting} ${waiting === 1 ? 'waits' : 'wait'} for you` : model.gaps.length > 0 ? 'Nothing found' : 'All clear';
  return (
    <div className="head">
      <h1 className={waiting > 0 ? 't-you' : 't-done'} data-testid="headline">{text}</h1>
      <a className="t-run" href={stageHref('code')}><Icon name="run" />{running} running</a>
      <a className="t-review" href={stageHref('review')}><Icon name="review" />{review} in review</a>
      <a className="t-block" href="#/blocked"><Icon name="block" />{blocked} blocked</a>
      <SinceLine />
    </div>
  );
}

/** The three rows under the headline on a phone, with a few words each. */
function PhoneRows(): JSX.Element {
  const { model } = useHub();
  const names = (stage: string): string => model.cards.filter((c) => c.stage === stage).slice(0, 2).map((c) => c.title).join(', ');
  const red = model.prs.filter((p) => p.stage === 'review').slice(0, 2).map((p) => `#${p.number}: ${prNote(p).toLowerCase()}`).join(', ');
  const plans = [...new Set(model.blocked.map((b) => b.plan))];
  const rows: { href: string; icon: IconName; title: string; text: string }[] = [
    { href: stageHref('code'), icon: 'run', title: `${model.counts.running} running`, text: names('code') || 'No work runs now' },
    { href: stageHref('review'), icon: 'review', title: `${model.counts.review} in review`, text: red || 'No pull request is in review' },
    { href: '#/blocked', icon: 'block', title: `${model.counts.blocked} blocked`, text: plans.length > 0 ? `In ${plans.slice(0, 2).join(', ')}` : 'Nothing is blocked' },
  ];
  return (
    <nav className="stat" aria-label="Work now">
      {rows.map((r) => (
        <a key={r.icon} href={r.href}><Icon name={r.icon} /><b className={`t-${r.icon}`}>{r.title}</b><span>{r.text}</span></a>
      ))}
    </nav>
  );
}

function Ask({ item }: { item: WaitItem }): JSX.Element {
  const { prod, now } = useHub();
  const asking = prod?.id === item.id && (prod.step === 'confirm' || prod.step === 'approving');
  return (
    <div className="ask" data-testid="ask">
      <div className="kick">
        <Icon name="you" /><span className="t-you">{item.label}</span>
        <span>{[item.kind === 'prod' ? item.repo : repoName(item.repo), ageText(item.since, now)].filter(Boolean).join(', ')}</span>
        {item.stale && <span className="sample">Old: the source does not answer</span>}
      </div>
      <h2><a href={itemHref(item.id)}>{item.title}</a></h2>
      <div className="scroll">
        {!asking && (
          <>
            <p className="why">{item.why}</p>
            <dl className="facts">
              {item.facts.map(([name, value]) => [<dt key={name}>{name}</dt>, <dd key={`${name}:`}>{value}</dd>])}
            </dl>
          </>
        )}
        <ProdQuestion item={item} />
      </div>
      <div className="acts">
        <Answers item={item} />
        {!asking && <a className="lk rd" href={itemHref(item.id)}>Read it in full<kbd>Enter</kbd></a>}
      </div>
    </div>
  );
}

/** The groups of waiting items. The item page shows the same list at its side with `link`: there, `select` opens the item. */
export function WaitList({ link = false }: { link?: boolean }): JSX.Element {
  const { model, selected, select, now } = useHub();
  const list = useRef<HTMLOListElement>(null);
  // Keep the chosen row in view, without a scroll of the page.
  useEffect(() => {
    const box = list.current;
    const row = box?.querySelector<HTMLElement>('[aria-current=true]');
    if (!box || !row || box.scrollHeight <= box.clientHeight) return;
    const [a, b] = [row.getBoundingClientRect(), box.getBoundingClientRect()];
    const heading = 34;
    if (a.top < b.top + heading) box.scrollTop -= b.top + heading - a.top;
    else if (a.bottom > b.bottom - 28) box.scrollTop += a.bottom - b.bottom + 28;
  }, [selected?.id]);
  return (
    <ol className="list" ref={list}>
      {GROUPS.map((g) => {
        const items = model.waiting.filter((w) => g.kinds.includes(w.kind));
        return items.length === 0 ? null : [
          <li key={g.title} className="gh"><span>{g.title}</span><span>{items.length}</span></li>,
          ...items.map((w) => (
            <li key={w.id}>
              <button
                type="button"
                className="it"
                aria-current={w.id === selected?.id}
                data-testid="wait-item"
                onClick={() => (!link && (isPhone() || w.id === selected?.id) ? go(itemHref(w.id)) : select(w.id))}
              >
                <b>{w.title}</b>
                <small><span>{repoName(w.repo)}</span><span>{ageText(w.since, now)}</span></small>
              </button>
            </li>
          )),
        ];
      })}
    </ol>
  );
}

function Clear({ model }: { model: HubModel }): JSX.Element {
  const known = model.gaps.length === 0;
  return (
    <div className="allclear">
      <div className="bigmark go"><Mark /></div>
      <div>
        <h2>{known ? 'Nothing waits for you.' : 'The hub found nothing that waits.'}</h2>
        <p>
          {known
            ? 'New questions, pull requests and PROD releases come here first. The work below goes on without you.'
            : 'But it could not read everything, so something can be missing. See the line above.'}
        </p>
        <p><a className="lk" href="#/plans">Look at all plans</a></p>
      </div>
    </div>
  );
}

export function ViewButton(): JSX.Element {
  const { prefs, setPrefs } = useHub();
  return (
    <button type="button" className="tb vw" onClick={() => setPrefs({ board: !prefs.board })}>
      <Icon name={prefs.board ? 'depth' : 'board'} plain />{prefs.board ? 'Show the depth' : 'Show as board'}
    </button>
  );
}

/** The words after the number of a stage. */
function stageNote(model: HubModel, stage: string): { text: string; bad?: boolean } | null {
  const cards = model.cards.filter((c) => c.stage === stage);
  if (stage === 'code' && cards.length > 0) return { text: cards.length === 1 ? 'runs now' : 'run now' };
  const mine = cards.filter((c) => c.status === 'you').length;
  if (mine > 0) return { text: `${mine === cards.length ? '' : `${mine} `}${mine === 1 ? 'waits' : 'wait'} for you` };
  const red = cards.reduce((n, c) => n + (c.checks?.fail ?? 0), 0);
  return stage === 'review' && red > 0 ? { text: `${plural(red, 'check')} red`, bad: true } : null;
}

export function Today(): JSX.Element {
  const { model, selected, prefs, at } = useHub();
  const place = model.waiting.findIndex((w) => w.id === selected?.id) + 1;
  return (
    <>
      <Headline />
      <Gaps />
      <PhoneRows />
      <section className={selected ? 'owner' : 'owner empty'} aria-label="Waits for you">
        {selected ? <Ask item={selected} /> : <div className="ask"><Clear model={model} /></div>}
        {selected && (
          <div className="next">
            <h3>Waits for you <em>{place} of {model.waiting.length}</em><span className="keys"><kbd>J</kbd><kbd>K</kbd></span></h3>
            <WaitList />
          </div>
        )}
        <div className="blocked">
          <h3 className="t-block"><Icon name="block" />Blocked <em>{model.blocked.length}</em></h3>
          <ul className="blk">
            {model.blocked.map((b) => (
              <li key={b.id}><a href={b.href ?? '#/blocked'}><b>{b.title}.</b> <small>{b.why}</small></a></li>
            ))}
            {model.blocked.length === 0 && <li className="q">No plan has a blocked step.</li>}
          </ul>
        </div>
      </section>
      <div className="where"><h2>Where the work is now</h2><ViewButton /></div>
      {prefs.board
        ? <Board stages={STAGES} cards={model.cards} />
        : <Pipeline kind="home" stages={STAGES} cards={model.cards} noteOf={(stage) => (at === null ? stageNote(model, stage) : null)} />}
      {!prefs.board && <TimeLine />}
    </>
  );
}
