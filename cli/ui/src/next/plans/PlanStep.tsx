import type { CSSProperties } from 'react';
import { Icon } from '../icons';
import { STATUS_LABEL, type PlanView, type PrView, type Status } from '../model';
import { itemHref, outside, planHref, replace } from '../route';
import { prNote } from '../stages';
import { clockText, dayText } from '../text';
import { CheckBar } from '../today/Pipeline';
import { barLabel, percent, type Step, type Timeline } from './derive';
import { DocBlocks, DocStatus, usePhaseDoc } from './PhaseDocView';
import type { SideFact } from './phaseDoc';

/** The facts that every step shows, also when the hub does not know them. */
const ALWAYS: SideFact[] = ['Agent', 'Model', 'Risk', 'Way back'];
const SOMETIMES: SideFact[] = ['Database', 'Needs'];
/** A label stands before the point when there is more room there. */
const LABEL_FLIPS_AT = 60;
/** Percent of the bar column that a label needs beside the bar. With less on both sides it is left out. */
const LABEL_ROOM = 9;

const when = (iso: string): string => `${dayText(iso)}, ${clockText(iso)}`;

function TimeBar({ step, line }: { step: Step; line: Timeline }): JSX.Element {
  const bar = line.bars.get(step.key)!;
  const points = [...bar.merged, ...bar.segments.flatMap((s) => [s.from, s.to])];
  // The numbers stand after the bar, or before it when the bar ends near the right edge.
  const [start, end] = [percent(line, Math.min(...points)), percent(line, Math.max(...points))];
  const before = end > LABEL_FLIPS_AT && start >= LABEL_ROOM;
  return (
    <span className="bar" role="img" aria-label={barLabel(step)}>
      {bar.segments.map((s) => (
        <i key={`${s.from}${s.tone}`} className={s.tone} style={{ left: `${percent(line, s.from)}%`, width: `${percent(line, s.to) - percent(line, s.from)}%` }} />
      ))}
      {bar.merged.map((at) => <i key={at} className="m" style={{ left: `${percent(line, at)}%` }} />)}
      {points.length > 0 && (before || 100 - end >= LABEL_ROOM) && (
        <small style={before ? { right: `calc(${100 - start}% + 12px)` } : { left: `calc(${end}% + 12px)` }}>
          {step.pulls.map((p) => `#${p.number}`).join(', ')}
        </small>
      )}
    </span>
  );
}

function PrRow({ pr }: { pr: PrView }): JSX.Element {
  const merged = pr.stage === 'done';
  const times = [
    pr.times.opened && `Opened ${when(pr.times.opened)}`,
    pr.times.testsGreen && `tests green ${when(pr.times.testsGreen)}`,
    pr.times.reviewed && `reviewed ${when(pr.times.reviewed)}`,
    pr.times.merged && `merged ${when(pr.times.merged)}`,
  ].filter(Boolean);
  return (
    <li>
      <b>#{pr.number}</b>
      <span>
        <a className="lk" href={pr.url} {...outside(pr.url)}>{pr.title}</a>
        <small>{times.length > 0 ? times.join(', ') : 'Times not known'}</small>
      </span>
      <em className={merged ? 't-done' : 't-review'}>{merged ? 'Merged' : pr.draft ? 'Draft' : prNote(pr)}</em>
      {!merged && pr.checks.pass + pr.checks.fail + pr.checks.run > 0 && <CheckBar checks={pr.checks} />}
      {!merged && pr.checks.failed.length > 0 && <small className="red">Red: {pr.checks.failed.join(', ')}</small>}
    </li>
  );
}

function Body({ plan, step }: { plan: PlanView; step: Step }): JSX.Element {
  const load = usePhaseDoc(plan, step.key);
  const facts = load.doc?.facts ?? {};
  // The roadmap data has the model and the risk also for a step with no text.
  const known: Partial<Record<SideFact, string>> = { ...facts, Model: facts.Model || step.model, Risk: facts.Risk || step.risk };
  const missing = step.prs.filter((n) => !step.pulls.some((p) => p.number === n));
  const repo = plan.repo.includes('/') ? plan.repo : null;
  return (
    <div className="phb">
      <div>
        {step.why && <p className="nt">{step.why}</p>}
        {step.waits && (
          <p className="nt"><a className="lk" href={itemHref(step.waits.id)}>This phase waits for you: {step.waits.title}</a></p>
        )}
        {load.doc ? <DocBlocks doc={load.doc} /> : <DocStatus load={load} />}
        {step.prs.length > 0 && (
          <>
            <h4>Pull requests</h4>
            <ul className="prl">
              {step.pulls.map((pr) => <PrRow key={pr.number} pr={pr} />)}
              {missing.map((n) => (
                <li key={n}>
                  <b>#{n}</b>
                  <span>
                    {repo ? <a className="lk" href={`https://github.com/${repo}/pull/${n}`} target="_blank" rel="noreferrer noopener">Open on GitHub</a> : 'No link'}
                    <small>The hub no longer holds this pull request.</small>
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      <dl className="facts">
        {[...ALWAYS, ...SOMETIMES.filter((k) => known[k])].map((k) => [
          <dt key={k}>{k}</dt>,
          <dd key={`${k}:`} className={known[k] ? undefined : 'q'}>{known[k] || 'not known'}</dd>,
        ])}
        <dt>In the plan</dt>
        <dd>{step.tracker || 'not known'}</dd>
        {step.milestone && (
          <>
            <dt>Milestone</dt>
            <dd>{step.milestone}</dd>
          </>
        )}
      </dl>
    </div>
  );
}

interface Props {
  plan: PlanView;
  step: Step;
  open: boolean;
  line: Timeline | null;
  /** The state this device saw at the last visit, when it is not the state now. */
  change?: { from: Status; since: string };
}

/** One step of the plan document. A press opens it in place; the address holds which one is open. */
export function PlanStep({ plan, step, open, line, change }: Props): JSX.Element {
  const here = step.now === 'run' || step.now === 'you';
  const was = change && change.from !== step.now ? change.from : null;
  return (
    <section className={['ph', change && 'chg', open && 'open', here && 'here'].filter(Boolean).join(' ')} id={`ph-${step.key}`} style={{ '--f': `var(--f-${step.now})` } as CSSProperties}>
      <button type="button" className="phr" aria-expanded={open} data-testid="step" onClick={() => replace(planHref(plan.id, open ? '-' : step.key))}>
        <span className="no">{step.key}</span>
        <span className="nm">
          {step.title}
          {change && <small><i className="nw" />Changed since {change.since}</small>}
          {step.why && !open && <small>{step.why}</small>}
        </span>
        <span className={`stt t-${step.now}`}>{was && <><s>{STATUS_LABEL[was]}</s> </>}<Icon name={step.now} />{STATUS_LABEL[step.now]}</span>
        {line && <TimeBar step={step} line={line} />}
      </button>
      {open && <Body plan={plan} step={step} />}
    </section>
  );
}
