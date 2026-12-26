import { useHub } from '../hub';
import { Icon } from '../icons';
import type { HubModel, PlanView } from '../model';
import { outside, planHref } from '../route';
import { Gaps } from '../states';
import { ageText, dayText, isToday, plural } from '../text';
import { addCounts, currentStep, flags, stepsOf, tally, type Counts, type Step } from './derive';
import { SegmentBar } from './SegmentBar';

interface Row {
  plan: PlanView;
  steps: Step[];
  counts: Counts;
}

/** What is open in a plan, in one line: the step it is about now. */
function openLine(steps: Step[]): string {
  const step = currentStep(steps);
  if (!step) return 'Every step is done';
  const lead = { you: 'Waits for you', review: 'In review', run: 'Running', pause: 'Paused', block: 'Blocked', todo: 'Next', done: 'Done' }[step.now];
  return `${lead}: phase ${step.key}, ${step.title}`;
}

function PlanRow({ row: { plan, steps, counts } }: { row: Row }): JSX.Element {
  const { now } = useHub();
  const today = isToday(plan.changedAt, now);
  return (
    <a className="prow" href={planHref(plan.id)} data-testid="plan-row">
      <span className="nm"><b>{plan.name}</b><small>{openLine(steps)}</small></span>
      <SegmentBar counts={counts} />
      <span className="ct"><b>{counts.done}</b> of {steps.length}</span>
      <span className="fl">
        {flags(counts).map(([status, text]) => <span key={status} className={`t-${status}`}><Icon name={status} />{text}</span>)}
      </span>
      <span className="ls">
        {today && <i className="nw" />}
        {today ? 'today' : plan.changedAt ? ageText(plan.changedAt, now, true) : 'date not known'}
        <small>{plan.repo}</small>
      </span>
    </a>
  );
}

function Finished({ plans }: { plans: HubModel['donePlans'] }): JSX.Element {
  return (
    <details className="finished">
      <summary className="h2">Finished ({plans.length})</summary>
      <ul className="fin">
        {plans.map((p) => (
          <li key={`${p.repo}/${p.path}`}>
            <Icon name="done" />
            <span>
              <b>{p.title}</b>
              <small>
                {[p.repo, plural(p.phases, 'phase'), p.closedAt ? dayText(new Date(p.closedAt * 1000).toISOString()) : 'date not known'].join(', ')}
                {p.pr?.url && <>, <a className="lk" href={p.pr.url} {...outside(p.pr.url)}>#{p.pr.number}</a></>}
              </small>
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/** `#/plans`: all open plans, the last change first, and the finished ones folded. */
export default function PlansPage(): JSX.Element {
  const { model } = useHub();
  const rows = model.plans.map((plan): Row => {
    const steps = stepsOf(plan, model);
    return { plan, steps, counts: tally(steps) };
  });
  const all = addCounts(rows.map((r) => r.counts));
  const total = rows.reduce((n, r) => n + r.steps.length, 0);
  return (
    <>
      <div className="head">
        <h1>{plural(rows.length, 'open plan')}</h1>
        {total > 0 && <span className="t-done"><Icon name="done" />{all.done} of {total} steps done</span>}
        {all.you > 0 && <span className="t-you"><Icon name="you" />{all.you} {all.you === 1 ? 'waits' : 'wait'} for you</span>}
        {all.block > 0 && <span className="t-block"><Icon name="block" />{all.block} blocked</span>}
      </div>
      <Gaps />
      {rows.length > 0 ? (
        <section className="plist panel" aria-label="Open plans">
          {rows.map((r) => <PlanRow key={r.plan.id} row={r} />)}
        </section>
      ) : (
        <p className="place">
          {model.gaps.length > 0 ? 'The hub found no open plan, but it could not read everything.' : 'No plan has an open step.'}
        </p>
      )}
      {model.donePlans.length > 0 && <Finished plans={model.donePlans} />}
    </>
  );
}
