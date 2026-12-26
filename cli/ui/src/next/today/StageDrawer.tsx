import { useEffect, useRef, type ReactNode } from 'react';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { STATUS_LABEL, type BlockedItem, type WaitItem } from '../model';
import { Changes } from '../replay/Replay';
import { go, itemHref, outside, stageHref } from '../route';
import { activeIn, STAGES, type Card } from '../stages';
import { HideButton } from './Answers';
import { CheckBar, tones } from './Pipeline';

const FOCUSABLE = 'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary';
const close = (): void => go('#/today');

/** The rows of a list, under one heading for each group. No heading when there is one group. */
function Groups<T>({ items, by, row }: { items: T[]; by: (item: T) => string; row: (item: T) => JSX.Element }): JSX.Element {
  const names = [...new Set(items.map(by))];
  return (
    <>
      {names.map((name) => {
        const mine = items.filter((i) => by(i) === name);
        return (
          <section key={name}>
            {names.length > 1 && <h3>{name} <em>{mine.length}</em></h3>}
            <ul>{mine.map(row)}</ul>
          </section>
        );
      })}
    </>
  );
}

const cardRow = (c: Card): JSX.Element => (
  <li key={c.id}>
    <a className="row" href={c.href} {...outside(c.href)}>
      <Icon name={c.status} />
      <span>
        <b>{c.title}</b>
        <small>{c.label}. {c.sub}</small>
        {c.checks && c.checks.fail > 0 && <><CheckBar checks={c.checks} /><small className="red">Red: {c.checks.failed.join(', ')}</small></>}
      </span>
    </a>
  </li>
);
const blockedRow = (b: BlockedItem): JSX.Element => {
  const text = <><Icon name="block" /><span><b>{b.title}</b><small>{b.why}</small></span></>;
  return <li key={b.id}>{b.href ? <a className="row" href={b.href}>{text}</a> : <div className="row">{text}</div>}</li>;
};

const hiddenRow = (w: WaitItem): JSX.Element => (
  <li key={w.id}>
    <div className="row"><Icon name="pause" /><a href={itemHref(w.id)}><b>{w.title}</b><small>{w.repo}</small></a><HideButton item={w} className="lk" /></div>
  </li>
);

/** The panel at the right: one stage as a normal list, what is blocked, what is hidden, or what changed. */
export function StageDrawer(): JSX.Element | null {
  const { route, model } = useHub();
  const box = useRef<HTMLDivElement>(null);
  const open = route.drawer !== null;
  useEffect(() => {
    if (!open) return;
    const back = document.activeElement as HTMLElement | null;
    document.body.classList.add('dr');
    box.current?.focus();
    return () => {
      document.body.classList.remove('dr');
      back?.focus?.({ preventScroll: true });
    };
  }, [open]);
  if (!open) return null;

  const stage = STAGES.find((s) => s.id === route.args[0]) ?? STAGES[0]!;
  const cards = model.cards.filter((c) => c.stage === stage.id);
  let [title, tone, count, body]: [string, string, number | null, ReactNode] = [stage.name, stage.tone, activeIn(cards, stage.id).length, null];
  if (route.drawer === 'stage') {
    body = cards.length === 0 ? <p className="q">Nothing is in this stage now.</p>
      : <Groups items={cards} by={(c) => (stage.id === 'plan' ? c.sub : c.status === 'pause' ? STATUS_LABEL.pause : 'Now')} row={cardRow} />;
  } else if (route.drawer === 'blocked') {
    [title, tone, count] = ['Blocked', 'block', model.blocked.length];
    body = count === 0 ? <p className="q">No plan has a blocked step.</p> : <Groups items={model.blocked} by={(b) => b.plan} row={blockedRow} />;
  } else if (route.drawer === 'hidden') {
    [title, tone, count] = ['Hidden', 'pause', model.hidden.length];
    body = <><p className="q">Hidden here only. Nothing is deleted. An item comes back when it changes.</p><ul>{model.hidden.map(hiddenRow)}</ul></>;
  } else {
    [title, tone, count, body] = ['Since you last looked', 'run', null, <Changes key="changes" />];
  }
  /** Tab stays inside the panel while it is open. */
  const trap = (e: React.KeyboardEvent): void => {
    if (e.key !== 'Tab' || !box.current) return;
    const all = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const [first, last] = [all[0], all.at(-1)];
    const on = document.activeElement;
    if (e.shiftKey && (on === first || on === box.current)) last?.focus();
    else if (!e.shiftKey && on === last) first?.focus();
    else return;
    e.preventDefault();
  };
  return (
    <div id="drawer">
      <div className="veil" onClick={close} />
      <div className="dw in" ref={box} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} style={tones(tone)} onKeyDown={trap} data-testid="drawer">
        <header>
          <h2>{title} {count !== null && <b>{count}</b>}</h2>
          <button type="button" className="tb" onClick={close} aria-label="Close"><Icon name="close" plain /></button>
        </header>
        {route.drawer === 'stage' && (
          <nav className="dt" aria-label="Stages">
            {STAGES.map((s) => (
              <a key={s.id} href={stageHref(s.id)} aria-current={s.id === stage.id || undefined} style={tones(s.tone)}>
                {s.name.replace(' today', '')} <b>{activeIn(model.cards, s.id).length}</b>
              </a>
            ))}
          </nav>
        )}
        <div className="dbody">{body}</div>
      </div>
    </div>
  );
}
