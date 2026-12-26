import { Icon } from '../icons';
import { outside, stageHref } from '../route';
import { activeIn } from '../stages';
import type { CSSProperties } from 'react';
import { tones, type PipeCard, type StageDef } from './Pipeline';

const SHOWN = 5;

/**
 * The flat view of the same cards, for people who do not want depth. `drawer`: a stage of Today has a list of all its
 * cards. The stages of a plan have none: the plan below lists every step.
 */
export function Board({ stages, cards, drawer = true }: { stages: StageDef[]; cards: PipeCard[]; drawer?: boolean }): JSX.Element {
  return (
    <section className="board" aria-label="Board" data-testid="board" style={{ '--n': stages.length } as CSSProperties}>
      {stages.map((s) => {
        const mine = cards.filter((c) => c.stage === s.id);
        return (
          <div key={s.id} className="bcol" style={tones(s.tone)}>
            <h3><span>{s.name}</span><b>{drawer ? activeIn(mine, s.id).length : mine.length}</b></h3>
            {mine.slice(0, SHOWN).map((c) => (
              <a key={c.id} className="bcard" href={c.href} {...outside(c.href)}>
                <span className="l1"><Icon name={c.status} />{c.label}</span>
                <b>{c.title}</b>
                <span className="su">{c.sub}</span>
              </a>
            ))}
            {mine.length === 0 && <p>Nothing here now</p>}
            {mine.length > SHOWN && (drawer ? <a className="lk" href={stageHref(s.id)}>All {mine.length}</a> : <p>{mine.length - SHOWN} more, in the plan below</p>)}
          </div>
        );
      })}
    </section>
  );
}
