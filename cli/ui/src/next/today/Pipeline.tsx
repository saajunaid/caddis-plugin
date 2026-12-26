import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as Press } from 'react';
import { FX } from '../fx/fx.js';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { STATUS_LABEL, type Checks } from '../model';
import { robot } from '../robot/robot';
import { go, stageHref } from '../route';
import { activeIn, stageAt, type Card } from '../stages';
import { clockText } from '../text';
import { assemble, cardOf, placeCards, playMoment, SHOWN, stageUnder, travel, type Lanes, type Layout } from './place';

export interface StageDef {
  id: string;
  name: string;
  /** `--<tone>` for text and `--f-<tone>` for areas. */
  tone: string;
}
/** A card of the home page or of a plan. A plan can have its own stages. */
export type PipeCard = Omit<Card, 'stage'> & { stage: string };

export const tones = (tone: string): CSSProperties => ({ '--c': `var(--${tone})`, '--f': `var(--f-${tone})` }) as CSSProperties;

/** The cards of each stage, now or at a moment of the past. In the past only pull requests move: the hub knows their times. */
export function lanesAt(stages: StageDef[], cards: PipeCard[], at: number | null): Lanes {
  const lanes: Lanes = new Map(stages.map((s) => [s.id, []]));
  for (const card of cards) {
    const stage = at === null || !card.times ? card.stage : stageAt(card.times, at);
    if (stage === null) continue;
    const past = at !== null && card.times !== null;
    const status = !past ? card.status : stage === 'done' ? 'done' : stage === 'tests' ? 'run' : 'review';
    const sub = !past ? card.sub : stage === 'done' ? `Merged ${clockText(card.times!.merged)}` : `Opened ${clockText(card.times!.opened)}`;
    lanes.get(stage)?.push(past ? { ...card, stage, status, sub, checks: null } : card);
  }
  return lanes;
}

export function CheckBar({ checks }: { checks: Checks }): JSX.Element {
  const { pass, fail, run } = checks;
  return (
    <span className="chk" role="img" aria-label={`${pass} checks passed, ${fail} red, ${run} still run`}>
      {Array.from({ length: pass + fail + run }, (_, i) => <i key={i} className={i < pass ? '' : i < pass + fail ? 'f' : 'r'} />)}
    </span>
  );
}

function CardView({ card, fresh, onOpen }: { card: PipeCard; fresh: boolean; onOpen: () => void }): JSX.Element {
  const total = card.checks ? card.checks.pass + card.checks.fail + card.checks.run : 0;
  return (
    <button
      type="button"
      className={card.status === 'todo' ? 'card dash' : card.status === 'pause' ? 'card old' : 'card'}
      data-card={card.id}
      data-testid="card"
      style={tones(card.status)}
      aria-label={`${card.label}, ${card.title}, ${STATUS_LABEL[card.status]}`}
      onClick={onOpen}
    >
      {fresh && <i className="nw" title="Changed since you last looked" />}
      <span className="l1"><Icon name={card.status} /><span>{card.label} <span className="bt">{card.title}</span></span></span>
      <span className="ti">{card.title}</span>
      <span className="su">{total > 0 && card.checks && <CheckBar checks={card.checks} />}{card.sub}</span>
    </button>
  );
}

/** One assemble effect for each visit. */
let assembled = false;
const HOVER_OPEN_MS = 90;
const HOVER_CLOSE_MS = 160;
const SWIPE_PX = 44;

interface Props {
  kind: 'home' | 'plan' | 'other';
  stages: StageDef[];
  cards: PipeCard[];
  /** Words after the number of a stage. */
  noteOf?: (stage: string) => { text: string; bad?: boolean } | null;
}

/**
 * The pipeline in depth. React draws the cards; `placeCards` gives them their place, and that code alone writes their
 * position, so a card stays mounted and moves when its stage changes.
 */
export function Pipeline({ kind, stages, cards, noteOf }: Props): JSX.Element {
  const { at, setAt, seenAt, moment, endMoment, prod, prefs, route } = useHub();
  const root = useRef<HTMLElement>(null);
  const layout = useRef<Layout | null>(null);
  const before = useRef(new Map<string, string>());
  const touch = useRef<{ x: number; y: number } | null>(null);
  const hover = useRef(0);
  const lanes = useMemo(() => lanesAt(stages, cards, at), [stages, cards, at]);
  const [fan, setFan] = useState<string | null>(null);
  const [front, setFront] = useState(() => Math.max(0, kind === 'home' ? 1 : stages.findIndex((s) => (lanes.get(s.id)?.length ?? 0) > 0)));

  const latest = useRef({ stages, lanes, front, fan });
  latest.current = { stages, lanes, front, fan };

  // After each change of the data: note who moved, give the places, then play the way as an effect.
  useLayoutEffect(() => {
    const pipe = root.current;
    if (!pipe) return;
    const first = layout.current === null;
    const moved: { card: PipeCard; from: DOMRect; stage: number; depth: number }[] = [];
    const now = new Map<string, string>();
    stages.forEach((s, stage) => lanes.get(s.id)!.forEach((card, depth) => {
      // A card behind the first ones is not on the page, so it has no place to start from.
      if (depth < SHOWN) now.set(card.id, s.id);
      const old = before.current.get(card.id);
      const el = !first && FX.on() && old && old !== s.id && depth < SHOWN ? cardOf(pipe, card.id) : null;
      if (el && moved.length < 3) moved.push({ card, from: el.getBoundingClientRect(), stage, depth });
    }));
    before.current = now;
    layout.current = placeCards(pipe, stages, lanes, { front, fan, instant: first });
    if (first && kind === 'home' && !assembled && FX.on()) {
      assembled = true;
      // The data can change while the parts fly in: the cards go where they belong then.
      assemble(pipe, () => {
        const v = latest.current;
        if (pipe.isConnected) layout.current = placeCards(pipe, v.stages, v.lanes, { front: v.front, fan: v.fan, instant: false });
      });
    }
    const l = layout.current;
    if (l) for (const m of moved) travel(pipe, l, m.card, m.from, m.stage, m.depth, m.card.id === moment);
    if (moment && now.get(moment) === 'done') {
      const wide = l && !l.camera && FX.on();
      if (wide) playMoment(pipe);
      const at5 = l ? 5 * (l.cardWidth + l.gap) : 0;
      const height = pipe.querySelector('.stages')!.getBoundingClientRect().top - pipe.getBoundingClientRect().top;
      robot()?.fly('Release approved.', wide ? { x: at5, w: l.cardWidth, rem: l.rem, h: height - 0.2 * l.rem } : null);
      endMoment();
    }
  }, [stages, lanes, front, fan, kind, moment, endMoment, prefs.effects]);

  useEffect(() => {
    let timer = 0;
    const again = (): void => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (root.current) layout.current = placeCards(root.current, stages, lanes, { front, fan, instant: true });
      }, 120);
    };
    window.addEventListener('resize', again);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('resize', again);
    };
  }, [stages, lanes, front, fan]);

  // The picture for the flight down the PROD lane is made while the owner reads the question.
  const asking = prod?.step === 'confirm';
  useEffect(() => {
    if (asking && kind === 'home') robot()?.arm();
    // A refused approval has no flight: its picture goes at once.
    else if (prod?.step !== 'approving' && !moment) robot()?.disarm();
  }, [asking, prod, moment, kind]);
  useEffect(() => () => robot()?.disarm(), []);

  // The pointer over a stack opens it like a fan. A list or a moment of the past closes it.
  const still = at !== null || route.drawer !== null;
  useEffect(() => {
    if (still) return setFan(null);
    /** What the running timer opens or closes. More moves with the same answer do not start it again. */
    let wanted = fan;
    const on = (e: PointerEvent): void => {
      const pipe = root.current;
      if (e.pointerType === 'touch' || !pipe || !layout.current) return;
      const inside = fan !== null || pipe.contains(e.target as Node);
      const next = inside ? stageUnder(pipe, stages, lanes, layout.current, fan, e.clientX, e.clientY) : null;
      if (next === wanted) return;
      wanted = next;
      window.clearTimeout(hover.current);
      if (next !== fan) hover.current = window.setTimeout(() => setFan(next), next ? HOVER_OPEN_MS : HOVER_CLOSE_MS);
    };
    document.addEventListener('pointermove', on, { passive: true });
    return () => {
      window.clearTimeout(hover.current);
      document.removeEventListener('pointermove', on);
    };
  }, [stages, lanes, fan, still]);

  useEffect(() => {
    if (fan === null) return;
    const key = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      e.preventDefault();
      setFan(null);
    };
    const press = (e: PointerEvent): void => {
      if (!(e.target as Element).closest('.card, .more')) setFan(null);
    };
    // In the capture phase: an open fan takes Esc before the shell does.
    document.addEventListener('keydown', key, true);
    document.addEventListener('pointerdown', press);
    return () => {
      document.removeEventListener('keydown', key, true);
      document.removeEventListener('pointerdown', press);
    };
  }, [fan]);

  const move = (to: number): void => {
    setFan(null);
    setFront(Math.min(stages.length - 1, Math.max(0, to)));
  };
  const openCard = (card: PipeCard, stage: number, depth: number, touched: boolean): void => {
    const id = stages[stage]!.id;
    if (layout.current?.camera && stage !== front) return move(stage);
    if (touched && depth > 0 && fan !== id) return setFan(id);
    if (card.href.startsWith('#')) go(card.href);
    else window.open(card.href, '_blank', 'noopener,noreferrer');
  };
  const openStage = (stage: number): void => {
    const id = stages[stage]!.id;
    if (layout.current?.camera && stage !== front) move(stage);
    else if (kind === 'home') go(stageHref(id));
    else setFan(fan === id ? null : id);
  };
  const isTouch = useRef(false);
  const swipe = (e: Press): void => {
    const start = touch.current;
    touch.current = null;
    if (!start || !layout.current?.camera) return;
    const [dx, dy] = [e.clientX - start.x, e.clientY - start.y];
    if (Math.abs(dx) > SWIPE_PX && Math.abs(dx) > 1.4 * Math.abs(dy)) move(front + (dx < 0 ? 1 : -1));
  };
  /** On Today a paused card is not counted. A plan counts all its steps. */
  const countOf = (id: string): number => (kind === 'home' ? activeIn(lanes.get(id)!, id) : lanes.get(id)!).length;
  const more = fan ? (lanes.get(fan)?.length ?? 0) - SHOWN : 0;

  return (
    <section
      ref={root}
      className={`pipe ${kind}`}
      style={{ '--n': stages.length } as CSSProperties}
      aria-label="Pipeline"
      data-testid="pipeline"
      onPointerDown={(e) => {
        isTouch.current = e.pointerType === 'touch';
        touch.current = isTouch.current ? { x: e.clientX, y: e.clientY } : null;
      }}
      onPointerUp={swipe}
    >
      {at !== null && (
        <div className="clock"><b>{clockText(new Date(at).toISOString())}</b><button type="button" className="lk" onClick={() => setAt(null)}>Back to now</button></div>
      )}
      <div className="world">
        <div className="box">
          <div className="floor">
            {stages.map((s) => {
              const lit = countOf(s.id) > 0;
              const live = s.tone === 'run';
              return <i key={s.id} data-floor={s.id} style={tones(s.tone)} className={[live && 'live', lit && 'lit'].filter(Boolean).join(' ')} />;
            })}
          </div>
          {stages.map((s) => lanes.get(s.id)!.length === 0 && <span key={s.id} className="none" data-empty={s.id}>Nothing here now</span>)}
          {stages.flatMap((s, k) => lanes.get(s.id)!.slice(0, SHOWN).map((card, i) => (
            <CardView
              key={card.id}
              card={card}
              fresh={at === null && seenAt !== null && card.changedAt !== null && Date.parse(card.changedAt) > Date.parse(seenAt)}
              onOpen={() => openCard(card, k, i, isTouch.current)}
            />
          )))}
          <button type="button" className="more" onClick={() => (kind === 'home' && fan ? go(stageHref(fan)) : setFan(null))}>
            {more} more {kind === 'home' ? 'in the full list' : 'in the plan below'}
          </button>
        </div>
      </div>
      <div className="stages">
        {stages.map((s, k) => {
          const count = countOf(s.id);
          const paused = lanes.get(s.id)!.length - count;
          const note = count + paused > 0 ? noteOf?.(s.id) : null;
          return (
            <button
              key={s.id}
              type="button"
              className={count === 0 ? 'zero' : ''}
              style={tones(s.tone)}
              aria-label={`${s.name}, ${count}${paused > 0 ? `, and ${paused} paused` : ''}. Open the list`}
              aria-current={k === front}
              data-testid={`stage-${s.id}`}
              onClick={() => openStage(k)}
            >
              <span>{s.name}</span> <b>{count}</b><em className={note?.bad ? 't-block' : ''}>{note?.text}</em>
            </button>
          );
        })}
      </div>
    </section>
  );
}
