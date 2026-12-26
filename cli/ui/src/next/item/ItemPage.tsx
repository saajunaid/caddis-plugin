import { useEffect, useRef, type CSSProperties } from 'react';
import { useHub } from '../hub';
import { Icon } from '../icons';
import type { PrView, WaitItem } from '../model';
import { DocBlocks, DocStatus, usePhaseDoc } from '../plans/PhaseDocView';
import { stepsOf, tally } from '../plans/derive';
import { SegmentBar } from '../plans/SegmentBar';
import { itemHref, outside, planHref } from '../route';
import { Gaps } from '../states';
import { ageText } from '../text';
import { Answers, ProdQuestion } from '../today/Answers';
import { WaitList } from '../today/Today';
import { CHECK_ICON, CHECK_WORD, LINK_TEXT, SOURCE_TITLE, afterOf, factOf, roadOf } from './detail';

/** Shown with the words of the source, so the table of facts does not say them again. */
const IN_SOURCE = new Set(['Your options', 'Advice', 'Asked by']);
const SHOWN_HERE = 5;

function Road({ item, pr }: { item: WaitItem; pr: PrView | undefined }): JSX.Element | null {
  const road = roadOf(item, pr);
  if (!road) return null;
  return (
    <ol className="road" aria-label="Where it is" style={{ '--n': road.length } as CSSProperties}>
      {road.map((s) => (
        <li key={s.name} className={s.state} aria-current={s.state === 'you' ? 'step' : undefined}>
          <i />
          <span>{s.state !== 'todo' && <Icon name={s.state} plain />}{s.name}</span>
        </li>
      ))}
    </ol>
  );
}

function Source({ item }: { item: WaitItem }): JSX.Element | null {
  const { text, options, lines, checks } = item.source;
  const isPr = item.kind === 'pr';
  if (!text && options.length === 0 && lines.length === 0 && checks.length === 0 && !isPr) return null;
  return (
    <section>
      <h2>{SOURCE_TITLE[item.kind] ?? 'What the hub knows'}</h2>
      {text && <p className="said">{text}</p>}
      {options.length > 0 && (
        <>
          <h3>Your options</h3>
          <ol className="aft" aria-label="Your options">{options.map((o) => <li key={o}>{o}</li>)}</ol>
        </>
      )}
      {lines.length > 0 && (
        <dl className="kv">{lines.map(([name, value]) => [<dt key={name}>{name}</dt>, <dd key={`${name}:`}>{value}</dd>])}</dl>
      )}
      {checks.length > 0 && (
        <>
          <h3>Checks</h3>
          <ul className="checks" aria-label="Checks">
            {checks.map((c, i) => (
              <li key={`${c.name}:${i}`}><Icon name={CHECK_ICON[c.result]} /><b>{c.name}</b><span>{CHECK_WORD[c.result]}</span></li>
            ))}
          </ul>
        </>
      )}
      {isPr && <p className="q">The hub does not hold the description of a pull request.</p>}
    </section>
  );
}

/** The commits of a release. The hub reads them from GitHub only when the owner asks. */
function GoesLive({ item }: { item: WaitItem }): JSX.Element {
  const { prod } = useHub();
  const box = useRef<HTMLElement>(null);
  const known = prod?.id === item.id && (prod.step === 'confirm' || prod.step === 'approving');
  useEffect(() => {
    if (known) box.current?.scrollIntoView?.({ block: 'nearest' });
  }, [known]);
  return (
    <section ref={box}>
      <h2>What goes live</h2>
      {known
        ? <ProdQuestion item={item} />
        : <p className="q">Not read yet. Press the approve button: the hub lists the commits here, with each database or permission change.</p>}
    </section>
  );
}

/** The plan step of a pull request, with its text. */
function Belongs({ step }: { step: NonNullable<PrView['step']> }): JSX.Element | null {
  const { model } = useHub();
  const plan = model.plans.find((p) => p.id === step.plan);
  const doc = usePhaseDoc(plan, step.key);
  if (!plan) return null;
  return (
    <section>
      <h2>What belongs to it</h2>
      <p><a className="lk" href={planHref(step.plan, step.key)}>Phase {step.key}: {step.title}</a>, in the plan {plan.name}</p>
      {doc.doc ? <DocBlocks doc={doc.doc} /> : <DocStatus load={doc} />}
    </section>
  );
}

function RepoContext({ item }: { item: WaitItem }): JSX.Element {
  const { model, now } = useHub();
  const waiting = model.waiting.filter((w) => w.repo === item.repo && w.id !== item.id);
  const blocked = model.blocked.filter((b) => b.repo === item.repo);
  const plans = model.plans.filter((p) => p.repo === item.repo);
  return (
    <section>
      <h3>{item.repo}</h3>
      {waiting.length === 0 && <p className="q">Nothing else needs you in this repo.</p>}
      <ul className="mini">
        {waiting.slice(0, SHOWN_HERE).map((w) => (
          <li key={w.id}><a href={itemHref(w.id)}><Icon name="you" /><span>{w.title}</span></a></li>
        ))}
        {blocked.slice(0, SHOWN_HERE).map((b) => (
          <li key={b.id}><a href={b.href ?? '#/blocked'}><Icon name="block" /><span>{b.title}. {b.why}</span></a></li>
        ))}
      </ul>
      {plans.length > 0 && (
        <ul className="mini pls" aria-label="Open plans here">
          {plans.slice(0, SHOWN_HERE).map((p) => {
            const counts = tally(stepsOf(p, model));
            return (
              <li key={p.id}>
                <a href={planHref(p.id)}>
                  <span>{p.name}</span>
                  <em>{p.changedAt ? ageText(p.changedAt, now, true) : ''}</em>
                  <SegmentBar counts={counts} />
                </a>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function Sheet({ item }: { item: WaitItem }): JSX.Element {
  const { model, prod, now, step, at, list } = useHub();
  const place = list.findIndex((w) => w.id === item.id) + 1;
  const pr = model.prs.find((p) => p.id === item.id);
  const confirm = prod?.id === item.id && (prod.step === 'confirm' || prod.step === 'approving');
  const facts = item.facts.filter(([name]) => !IN_SOURCE.has(name));
  const after = afterOf(item);
  return (
    <article className="sheet" aria-label="The full item" data-testid="sheet">
      <header className="sh">
        <a className="lk back" href="#/today"><Icon name="prev" plain />Today</a>
        <span className="pos">{place > 0 ? `${place} of ${list.length}` : 'Hidden'}</span>
        <button type="button" className="tb" aria-label="Previous item" disabled={place <= 1 || at !== null} onClick={() => step(-1)}>
          <Icon name="prev" plain />
        </button>
        <button type="button" className="tb" aria-label="Next item" disabled={place === 0 || place >= list.length || at !== null} onClick={() => step(1)}>
          <Icon name="next" plain />
        </button>
      </header>
      {/* A new item starts at the top. */}
      <div className="body" key={item.id}>
        <div className="mainc">
          <Gaps />
          <div className="kick">
            <Icon name={item.group === 'now' ? 'you' : 'pause'} /><span className={item.group === 'now' ? 't-you' : 't-pause'}>{item.label}</span>
            <span>{[item.repo, ageText(item.since, now, true)].filter(Boolean).join(', ')}</span>
            {item.group !== 'now' && <span>{item.group === 'older' ? 'Older, maybe finished' : 'Hidden here only'}</span>}
            {item.stale && <span className="sample">Old: the source does not answer</span>}
          </div>
          <h1>{item.title}</h1>
          {/* The words of a question stand below, as they were written. */}
          {item.kind !== 'question' && <p className="lead">{item.why}</p>}
          <Road item={item} pr={pr} />
          {factOf(item, 'Test on UAT') === 'Skipped' && (
            <p className="warn"><Icon name="block" plain /><span><b>UAT was skipped.</b> Nobody tested this release on UAT.</span></p>
          )}
          <Source item={item} />
          {facts.length > 0 && (
            <section>
              <h2>{item.kind === 'prod' ? 'What the hub checked' : 'The facts'}</h2>
              <dl className="kv">
                {facts.map(([name, value]) => [
                  <dt key={name}>{name}</dt>,
                  <dd key={`${name}:`}>{(value === 'Passed' || /^\d+ green$/.test(value)) && <Icon name="done" />}{value}</dd>,
                ])}
              </dl>
            </section>
          )}
          {item.answers[0]?.kind === 'prod' && <GoesLive item={item} />}
          {pr?.step && <Belongs step={pr.step} />}
          {item.url && (
            <p className="more-link"><a className="lk" href={item.url} {...outside(item.url)}>{LINK_TEXT[item.kind] ?? 'Open the source'}</a></p>
          )}
        </div>
        <aside className="sidec">
          <section>
            <h3>{after.title}</h3>
            <ol className="aft">{after.lines.map((l) => <li key={l}>{l}</li>)}</ol>
          </section>
          <RepoContext item={item} />
        </aside>
      </div>
      <footer className={confirm ? 'act cf' : 'act'}>
        <Answers item={item} />
        {confirm && <span className="sure"><b>Read what goes live above, then confirm.</b></span>}
        {!confirm && <span className="keys"><kbd>J</kbd> next <kbd>K</kbd> previous <kbd>Esc</kbd> back</span>}
      </footer>
    </article>
  );
}

/** The item of the address is not in the list. */
function Gone(): JSX.Element {
  const { model } = useHub();
  const first = model.waiting[0];
  const complete = model.gaps.length === 0;
  return (
    <div className="read solo">
      <article className="sheet" data-testid="sheet">
        <div className="body">
          <div className="mainc">
            <Gaps />
            <h1>{first ? 'This one is answered, or it is gone.' : complete ? 'Nothing needs you now.' : 'The hub found nothing that needs you.'}</h1>
            <p className="more-link">
              {first && <a className="lk" href={itemHref(first.id)}>Open the next one: {first.title}</a>}
            </p>
            <p className="more-link"><a className="lk" href="#/today">Back to Today</a></p>
          </div>
        </div>
      </article>
    </div>
  );
}

/** `#/item/<id>`: the list at the side, one item in full, and its answers at a fixed place. */
export default function ItemPage(): JSX.Element {
  const { model, selected } = useHub();
  if (!selected) return <Gone />;
  return (
    <div className="read">
      <aside className="side" aria-label="Needs you now">
        <h2>Needs you now <em>{model.waiting.length}</em></h2>
        <WaitList link />
      </aside>
      <Sheet item={selected} />
    </div>
  );
}
