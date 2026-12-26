import { Mark } from '../brand/Brand';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { GROUPS, type HubModel, type WaitItem } from '../model';
import { SinceLine, TimeLine } from '../replay/Replay';
import { go, itemHref, stageHref } from '../route';
import { activeIn, STAGES } from '../stages';
import { Gaps } from '../states';
import { ageText, plural, repoName } from '../text';
import { Answers, HideButton, ProdQuestion } from './Answers';
import { Board } from './Board';
import { Pipeline } from './Pipeline';
import { Working } from './Working';
import { useEffect, useRef } from 'react';

const isPhone = (): boolean => window.innerWidth < 761;

function Headline(): JSX.Element {
  const { model } = useHub();
  const { waiting, running, review, blocked } = model.counts;
  // Green only when the hub could read everything.
  const tone = waiting > 0 ? 't-you' : model.gaps.length > 0 ? 't-pause' : 't-done';
  const text = waiting > 0 ? `${waiting} ${waiting === 1 ? 'needs' : 'need'} you now` : 'Nothing needs you now';
  return (
    <div className="head">
      <h1 className={tone} data-testid="headline">{text}</h1>
      <a className="t-run" href={stageHref('code')}><Icon name="run" />{running} running</a>
      <a className="t-review" href={stageHref('review')}><Icon name="review" />{review} in review</a>
      <a className="t-block" href="#/blocked"><Icon name="block" />{blocked} blocked</a>
      <SinceLine />
    </div>
  );
}

function Ask({ item }: { item: WaitItem }): JSX.Element {
  const { prod, now } = useHub();
  const asking = prod?.id === item.id && (prod.step === 'confirm' || prod.step === 'approving');
  return (
    <div className="ask" data-testid="ask">
      <div className="kick">
        <Icon name={item.group === 'now' ? 'you' : 'pause'} /><span className={item.group === 'now' ? 't-you' : 't-pause'}>{item.label}</span>
        <span>{[item.kind === 'prod' ? item.repo : repoName(item.repo), ageText(item.since, now)].filter(Boolean).join(', ')}</span>
        {item.group === 'older' && <span>Older, maybe finished</span>}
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

/** What needs the owner, in groups, then the older items in a fold. The item page shows the same list at its side with `link`: there, `select` opens the item. */
export function WaitList({ link = false }: { link?: boolean }): JSX.Element {
  const { model, selected, select, now, olderOpen, setOlderOpen } = useHub();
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
  const row = (w: WaitItem): JSX.Element => (
    <li key={w.id} className={w.group === 'now' ? undefined : 'old'}>
      <button
        type="button"
        className="it"
        aria-current={w.id === selected?.id}
        data-testid={w.group === 'now' ? 'wait-item' : 'older-item'}
        onClick={() => (!link && (isPhone() || w.id === selected?.id) ? go(itemHref(w.id)) : select(w.id))}
      >
        <b>{w.title}</b>
        {/* A long question is never only a cut title. */}
        {w.kind === 'question' && w.title.endsWith('…') && <span className="full">{w.why}</span>}
        <small><span>{repoName(w.repo)}</span><span>{ageText(w.since, now)}</span></small>
      </button>
      {w.group === 'older' && <HideButton item={w} className="lk put" />}
    </li>
  );
  return (
    <ol className="list" ref={list}>
      {GROUPS.map((g) => {
        const items = model.waiting.filter((w) => g.kinds.includes(w.kind));
        return items.length === 0 ? null : [<li key={g.title} className="gh"><span>{g.title}</span><span>{items.length}</span></li>, ...items.map(row)];
      })}
      {model.older.length > 0 && (
        <li className="fold">
          <button type="button" aria-expanded={olderOpen} onClick={() => setOlderOpen(!olderOpen)}><Icon name="next" plain />Older, maybe finished ({model.older.length})</button>
        </li>
      )}
      {olderOpen && model.older.map(row)}
      {model.hidden.length > 0 && <li className="fold"><a className="lk" href="#/hidden">Hidden ({model.hidden.length})</a></li>}
    </ol>
  );
}

function Clear({ model }: { model: HubModel }): JSX.Element {
  const known = model.gaps.length === 0;
  return (
    <div className="allclear">
      <div className="bigmark go"><Mark /></div>
      <div>
        <h2>{known ? 'Nothing needs you now.' : 'The hub found nothing that needs you.'}</h2>
        <p>
          {known
            ? 'New questions, pull requests and PROD releases come here first. The work below goes on without you.'
            : 'But it could not read everything, so something can be missing. See the line above.'}
        </p>
        {model.older.length > 0 && <p>{plural(model.older.length, 'older item')} may be finished already. Look when you have time.</p>}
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

/** The words after the number of a stage. The number holds no paused card, so these words name them. */
function stageNote(model: HubModel, stage: string): { text: string; bad?: boolean } | null {
  const cards = activeIn(model.cards, stage);
  const paused = model.cards.filter((c) => c.stage === stage).length - cards.length;
  const mine = cards.filter((c) => c.status === 'you').length;
  const red = stage === 'review' ? cards.reduce((n, c) => n + (c.checks?.fail ?? 0), 0) : 0;
  const now = stage === 'code' && cards.length > 0 ? (cards.length === 1 ? 'runs now' : 'run now')
    : mine > 0 ? `${mine === cards.length ? '' : `${mine} `}${mine === 1 ? 'needs' : 'need'} you` : red > 0 ? `${plural(red, 'check')} red` : '';
  // The row has room for both only in "Code", where the paused ones matter most.
  const text = [now, paused > 0 && (stage === 'code' || !now) && `${paused} paused`].filter(Boolean).join(', ');
  return text ? { text, bad: red > 0 && mine === 0 } : null;
}

export function Today(): JSX.Element {
  const { model, selected, prefs, at } = useHub();
  const { waiting, older, hidden } = model;
  const place = waiting.findIndex((w) => w.id === selected?.id) + 1;
  const hasList = waiting.length + older.length + hidden.length > 0;
  return (
    <>
      <Headline />
      <Gaps />
      <section className={`owner${hasList ? '' : ' empty'}${waiting.length > 0 ? '' : ' free'}`} aria-label="Needs you now">
        {selected ? <Ask item={selected} /> : <div className="ask"><Clear model={model} /></div>}
        {hasList && (
          <div className="next">
            <h3>Needs you now <em>{place > 0 ? `${place} of ` : ''}{waiting.length}</em><span className="keys"><kbd>J</kbd><kbd>K</kbd></span></h3>
            <WaitList />
          </div>
        )}
        <Working />
      </section>
      <div className="where"><h2>Where the work is now</h2><ViewButton /></div>
      {prefs.board
        ? <Board stages={STAGES} cards={model.cards} />
        : <Pipeline kind="home" stages={STAGES} cards={model.cards} noteOf={(stage) => (at === null ? stageNote(model, stage) : null)} />}
      {!prefs.board && <TimeLine />}
    </>
  );
}
