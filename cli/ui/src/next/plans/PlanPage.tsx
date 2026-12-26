import { useEffect, useMemo, useState, type CSSProperties } from 'react';
import { isTyping } from '../../shell/keys';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { overlayLabel, type PlanDecision, type PlanOverlay } from '../../repo/roadmap';
import { STATUS_LABEL, type PlanView } from '../model';
import { PlanNotes } from '../notes/PlanNotes';
import { sinceText, useChangedSteps } from '../replay/Replay';
import { itemHref, planHref, replace } from '../route';
import { Gaps } from '../states';
import { ageText, dayText } from '../text';
import { Board } from '../today/Board';
import { Pipeline } from '../today/Pipeline';
import { ViewButton } from '../today/Today';
import {
  PLAN_STAGES, TONE_WORD, axisOf, currentStep, decisionsOf, flags, percent, planCards, stepsOf, tally, timeline,
  type Step, type Timeline, type Tone,
} from './derive';
import { Inline } from './PhaseDocView';
import { PlanStep } from './PlanStep';

function Crumb({ repo }: { repo: string | null }): JSX.Element {
  return (
    <div className="crumb">
      <a className="lk" href="#/plans"><Icon name="prev" plain />All plans<kbd>P</kbd></a>
      {repo && <span>Plan in {repo}</span>}
    </div>
  );
}

/** The address names a plan that is not open: finished, or not known. */
function NoPlan({ id }: { id: string }): JSX.Element {
  const { model } = useHub();
  const done = model.donePlans.find((p) => id === `${p.repo}/${p.path.split('/').pop()?.replace(/\.md$/, '')}`);
  return (
    <>
      <Crumb repo={done?.repo ?? null} />
      <Gaps />
      <div className="head"><h1>{done ? 'This plan is finished.' : 'This plan is not open.'}</h1></div>
      <p className="place">
        {done
          ? `${done.title}: ${done.phases} phases${done.closedAt ? `, closed ${dayText(new Date(done.closedAt * 1000).toISOString())}` : ''}.`
          : 'The hub has no open plan with this name. It can be finished, renamed, or in a repo that the hub does not read.'}
      </p>
    </>
  );
}

function Head({ plan, steps, overlay }: { plan: PlanView; steps: Step[]; overlay: PlanOverlay | null }): JSX.Element {
  const counts = tally(steps);
  return (
    <div className="phead">
      <div>
        <h1>{plan.name}</h1>
        <p>{plan.goal ? <Inline text={plan.goal} /> : plan.path === null ? 'A roadmap names this plan. The hub does not have its file.' : plan.title}</p>
        {!plan.goal && <p className="q">Goal: not known.</p>}
        {overlay && <p className="q">Step states {overlayLabel(overlay)}, not merged yet.</p>}
      </div>
      <div className="sum">
        <span className="t-done"><Icon name="done" />{counts.done} of {steps.length} done</span>
        {flags(counts).map(([status, text]) => <span key={status} className={`t-${status}`}><Icon name={status} />{text}</span>)}
        {counts.todo > 0 && <span className="t-todo"><Icon name="todo" />{counts.todo} {STATUS_LABEL.todo.toLowerCase()}</span>}
      </div>
    </div>
  );
}

/** J and K open the next and the previous step. */
function useStepKeys(plan: PlanView | undefined, shown: Step[], open: string | null): void {
  useEffect(() => {
    if (!plan) return;
    const down = (e: KeyboardEvent): void => {
      const by = e.key === 'j' ? 1 : e.key === 'k' ? -1 : 0;
      if (!by || e.ctrlKey || e.metaKey || e.altKey || isTyping(e.target) || document.querySelector('[role=dialog]')) return;
      const at = shown.findIndex((s) => s.key === open);
      const next = shown[at < 0 ? 0 : at + by];
      if (!next) return;
      e.preventDefault();
      replace(planHref(plan.id, next.key));
    };
    document.addEventListener('keydown', down);
    return () => document.removeEventListener('keydown', down);
  }, [plan, shown, open]);
}

function Legend({ line }: { line: Timeline }): JSX.Element {
  const tones = new Set([...line.bars.values()].flatMap((b) => b.segments.map((s) => s.tone)));
  return (
    <div className="key">
      {(Object.keys(TONE_WORD) as Tone[]).filter((t) => tones.has(t)).map((t) => <span key={t}><i className={t} />{TONE_WORD[t]}</span>)}
      <span><i className="m" />Merged</span>
      <span>Times of pull requests, from GitHub</span>
    </div>
  );
}

/** How many decisions of the plan file show before the rest folds. */
const SHOWN = 6;

/** The decisions of the plan file, then the owner's clicks in the hub on the pull requests of the plan. */
function Decided({ plan }: { plan: PlanView }): JSX.Element {
  const { state } = useHub();
  const clicks = decisionsOf(plan, state);
  const written = plan.decisions ?? [];
  const older = written.slice(0, -SHOWN);
  const row = (d: PlanDecision, i: number): JSX.Element => (
    <li key={i}><Inline text={d.text} />{d.date && <span className="when">{d.date}</span>}</li>
  );
  return (
    <>
      {older.length > 0 && (
        <details className="finished">
          <summary>{older.length} earlier</summary>
          <ul className="dec">{older.map(row)}</ul>
        </details>
      )}
      <ul className="dec">
        {written.slice(-SHOWN).map(row)}
        {clicks.map((d) => (
          <li key={d.at + d.title}><b>{d.title}</b><span>{[dayText(d.at), d.text].filter(Boolean).join(', ')}</span></li>
        ))}
      </ul>
      {plan.decisions === null && <p className="q">Decisions in the plan file: not known.</p>}
      {plan.decisions?.length === 0 && <p className="q">The plan file has no “Owner decisions” list.</p>}
    </>
  );
}

function Side({ plan, steps }: { plan: PlanView; steps: Step[] }): JSX.Element {
  const { now } = useHub();
  const waits = steps.filter((s) => s.waits);
  return (
    <aside className="mar">
      {waits.length > 0 && (
        <section>
          <h2>Waits for you</h2>
          <ul className="mini">
            {waits.map((s) => <li key={s.key}><a href={itemHref(s.waits!.id)}><Icon name="you" /><span>{s.waits!.title}</span></a></li>)}
          </ul>
        </section>
      )}
      <section>
        <h2>What you decided</h2>
        <Decided plan={plan} />
      </section>
      <section>
        <h2>Plan facts</h2>
        <dl className="facts">
          <dt>Repo</dt>
          <dd>{plan.repo}</dd>
          <dt>Last change</dt>
          <dd>{plan.changedAt ? `${dayText(plan.changedAt)}, ${ageText(plan.changedAt, now, true)}` : 'not known'}</dd>
          <dt>Steps</dt>
          <dd>{steps.length}</dd>
        </dl>
      </section>
      <PlanNotes repo={plan.repo} planId={plan.id} />
    </aside>
  );
}

function Plan({ plan, asked }: { plan: PlanView; asked: string | undefined }): JSX.Element {
  const { model, now, prefs, seenAt } = useHub();
  const changed = useChangedSteps(plan.id);
  const since = seenAt ? sinceText(seenAt, now) : '';
  const [chosen, setFilter] = useState<'all' | 'open' | 'changed'>('all');
  // With no change left there is no "Changed since" button, so its filter is off.
  const filter = chosen === 'changed' && changed.size === 0 ? 'all' : chosen;
  const steps = useMemo(() => stepsOf(plan, model), [plan, model]);
  const cards = useMemo(() => planCards(plan, steps), [plan, steps]);
  const line = timeline(steps, now);
  // With no step in the address, the one the plan is about now is open. "-" closes all.
  const open = asked ?? currentStep(steps)?.key ?? null;
  const shown = filter === 'all' ? steps : steps.filter((s) => (filter === 'open' ? s.now !== 'done' : changed.has(s.key)));
  useStepKeys(plan, shown, open);
  useEffect(() => {
    if (asked) document.getElementById(`ph-${asked}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [asked]);
  return (
    <>
      <Crumb repo={plan.repo} />
      <Gaps />
      <Head plan={plan} steps={steps} overlay={plan.overlay} />
      {prefs.board ? <Board stages={PLAN_STAGES} cards={cards} drawer={false} /> : <Pipeline key={plan.id} kind="plan" stages={PLAN_STAGES} cards={cards} />}
      <div className="split">
        <article className={line ? 'doc panel' : 'doc nod panel'} aria-label="The plan" style={{ '--p': line ? percent(line, Math.min(now, line.to)) / 100 : 1 } as CSSProperties}>
          <div className="dtop">
            <div className="flt" role="group" aria-label="Show">
              <button type="button" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>All phases</button>
              <button type="button" aria-pressed={filter === 'open'} onClick={() => setFilter('open')}>Open only</button>
              {changed.size > 0 && (
                <button type="button" aria-pressed={filter === 'changed'} onClick={() => setFilter('changed')}>Changed since {since}</button>
              )}
            </div>
            <ViewButton />
            {line && (
              <div className="axis bar" aria-hidden="true">
                {axisOf(line).map((t) => <span key={t.at} style={{ left: `${percent(line, t.at)}%` }}>{t.label}</span>)}
              </div>
            )}
          </div>
          <div className="phs">
            {line && <div className="line" aria-hidden="true" />}
            {shown.map((s) => (
              <PlanStep key={s.key} plan={plan} step={s} open={s.key === open} line={line} change={changed.has(s.key) ? { from: changed.get(s.key)!.from, since } : undefined} />
            ))}
            {shown.length === 0 && <p className="place">No step is open.</p>}
          </div>
          {line && <Legend line={line} />}
        </article>
        <Side plan={plan} steps={steps} />
      </div>
    </>
  );
}

/** `#/plan/<id>/<step>`: one plan as a document. */
export default function PlanPage(): JSX.Element {
  const { model, route } = useHub();
  const [id = '', step] = route.args;
  const plan = model.plans.find((p) => p.id === id);
  return plan ? <Plan key={plan.id} plan={plan} asked={step} /> : <NoPlan id={id} />;
}
