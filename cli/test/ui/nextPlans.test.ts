import { describe, expect, it } from 'vitest';
import { deriveInbox } from '../../ui/src/inbox/derive';
import { afterOf, roadOf } from '../../ui/src/next/item/detail';
import { buildModel, type HubModel, type PlanView, type PrView, type WaitItem } from '../../ui/src/next/model';
import {
  axisOf, barOf, currentStep, decisionsOf, flags, percent, planCards, PLAN_STAGES, stepsOf, tally, timeline,
} from '../../ui/src/next/plans/derive';
import { parsePhase } from '../../ui/src/next/plans/phaseDoc';
import type { HubState } from '../../ui/src/types';
import { SAMPLE_NOW, sampleState, type Json } from './nextSample';

const NOW = Date.parse(SAMPLE_NOW);

function read(change?: (s: Json) => void): { state: HubState; model: HubModel } {
  const state = sampleState(change) as unknown as HubState;
  return { state, model: buildModel(state, deriveInbox(state, NOW).items, NOW) };
}
const planOf = (model: HubModel, name: string): PlanView => model.plans.find((p) => p.name === name)!;
const itemOf = (model: HubModel, kind: WaitItem['kind']): WaitItem => model.waiting.find((w) => w.kind === kind)!;

describe('the steps of a plan', () => {
  it('a step whose pull request waits for the owner waits for the owner', () => {
    const { model } = read();
    const steps = stepsOf(planOf(model, 'p-shop'), model);
    const three = steps.find((s) => s.key === '3')!;
    expect(three.now).toBe('you');
    expect(three.waits?.id).toBe('pr:acme/shop:213');
    expect(currentStep(steps)).toBe(three);
    expect(tally(steps)).toMatchObject({ you: 1, run: 1 });
    expect(flags(tally(steps)).map(([, text]) => text)).toEqual(['1 running', '1 waits for you']);
  });

  it('a card of the plan pipeline stands in the stage of its pull request', () => {
    const { model } = read();
    const plan = planOf(model, 'p-shop');
    const cards = planCards(plan, stepsOf(plan, model));
    const stage = (key: string): string => cards.find((c) => c.id === `step:${plan.id}#${key}`)!.stage;
    expect([stage('1'), stage('3'), stage('4'), stage('5')]).toEqual(['done', 'merge', 'code', 'plan']);
    expect(cards.every((c) => PLAN_STAGES.some((s) => s.id === c.stage))).toBe(true);
    // The last finished step stands in front of "Done".
    expect(cards.filter((c) => c.stage === 'done').map((c) => c.label)).toEqual(['Phase 2', 'Phase 1']);
  });

  it('keeps the clicks of the owner on the pull requests of the plan, not the refused ones', () => {
    const { state, model } = read((s) => {
      s.audit = [
        { at: '2026-10-24T09:00:00Z', repo: 'acme__shop', pr: 213, action: 'approve', what: 'merge it', result: 'done' },
        { at: '2026-10-24T09:30:00Z', repo: 'acme__shop', pr: 213, action: 'hotfix', what: null, result: 'refused' },
        { at: '2026-10-24T09:40:00Z', repo: 'acme__shop', pr: 214, action: 'hold', what: null, result: 'done' },
        { at: '2026-10-24T09:50:00Z', repo: 'acme__billing', pr: 213, action: 'hold', what: null, result: 'done' },
      ];
    });
    expect(decisionsOf(planOf(model, 'p-shop'), state)).toEqual([{ at: '2026-10-24T09:00:00Z', title: 'Approve #213', text: 'merge it' }]);
  });
});

describe('the time bars', () => {
  const pr = (times: Partial<PrView['times']>, stage: PrView['stage'] = 'review'): PrView =>
    ({ number: 1, stage, times: { opened: null, testsGreen: null, reviewed: null, merged: null, ...times } }) as PrView;
  const at = (h: number): string => `2026-10-24T0${h}:00:00Z`;
  const ms = (h: number): number => Date.parse(at(h));

  it('cuts the life of a pull request at the times that the hub knows', () => {
    const bar = barOf([pr({ opened: at(1), testsGreen: at(2), reviewed: at(3), merged: at(4) }, 'done')], NOW);
    expect(bar.segments.map((s) => [s.from, s.to, s.tone])).toEqual([[ms(1), ms(2), 's1'], [ms(2), ms(3), 's2'], [ms(3), ms(4), 's3']]);
    expect(bar.merged).toEqual([ms(4)]);
  });

  it('does not guess a stage that no time tells', () => {
    expect(barOf([pr({ opened: at(1), merged: at(4) }, 'done')], NOW).segments.map((s) => s.tone)).toEqual(['sx']);
    expect(barOf([pr({ opened: at(1) }, 'tests')], NOW).segments).toEqual([{ from: ms(1), to: NOW, tone: 's1' }]);
    expect(barOf([pr({ merged: at(4) }, 'done')], NOW)).toEqual({ segments: [], merged: [ms(4)] });
  });

  it('has no line when the hub knows no time of the plan', () => {
    const { model } = read();
    const steps = stepsOf(planOf(model, 'p-side'), model);
    expect(timeline(steps, NOW)).toBeNull();
    const line = timeline(stepsOf(planOf(model, 'p-shop'), model), NOW)!;
    expect(percent(line, line.from)).toBe(0);
    expect(percent(line, line.to)).toBe(100);
    // The times of the sample are of one day: start, middle and end. Over more days, the two ends only.
    expect(axisOf(line)).toHaveLength(3);
    const long = { from: NOW - 5 * 86_400_000, to: NOW };
    expect(axisOf(long).map((t) => t.at)).toEqual([long.from, long.to]);
  });
});

describe('the text of a step', () => {
  it('reads facts, lists and paragraphs', () => {
    const doc = parsePhase([
      '**Model:** sonnet, effort high', '**Executor:** subagent **Risk:** low', '**Reverse:** revert the PR.',
      '**Tasks:** add the basket.', '- [x] the table', '- [ ] the page', '  with its test', '', '#### Note', 'One line', 'and the next.',
      '```', 'npm test', '```',
    ].join('\n'));
    expect(doc.facts).toEqual({ Model: 'sonnet, effort high', Agent: 'subagent', Risk: 'low', 'Way back': 'revert the PR' });
    expect(doc.blocks).toEqual([
      { kind: 'p', label: 'Tasks', text: 'add the basket.' },
      { kind: 'list', items: [{ text: 'the table', done: true }, { text: 'the page with its test', done: false }] },
      { kind: 'head', text: 'Note' },
      { kind: 'p', label: null, text: 'One line and the next.' },
      { kind: 'code', text: 'npm test' },
    ]);
    expect(doc.cut).toBe(false);
    expect(parsePhase('A long text…').cut).toBe(true);
  });
});

describe('the full item', () => {
  it('a question keeps its whole text, its options and the advice', () => {
    const item = itemOf(read().model, 'question');
    expect(item.source.text).toBe('Which currency do we show first? The catalog has two prices for each product.');
    expect(item.source.options).toEqual(['Euro', 'The currency of the visitor']);
    expect(item.source.lines).toContainEqual(['Advice', 'The currency of the visitor']);
    expect(item.source.lines).toContainEqual(['Source note', 'Phase 5 needs the answer.']);
    expect(roadOf(item, undefined)).toBeNull();
    expect(afterOf(item).title).toBe('How to answer');
  });

  it('a pull request shows its checks and its way', () => {
    const { model } = read();
    const item = itemOf(model, 'pr');
    expect(item.source.checks.length).toBeGreaterThan(0);
    expect(item.source.checks.every((c) => c.result === 'pass' || c.result === 'skip')).toBe(true);
    const road = roadOf(item, model.prs.find((p) => p.id === item.id))!;
    expect(road.map((s) => [s.name, s.state])).toEqual([['Code', 'done'], ['Tests', 'done'], ['Review', 'done'], ['Merge', 'you'], ['Done', 'todo']]);
    expect(afterOf(item).lines.join(' ')).toContain('The hub merges nothing');
  });

  it('a release says what the button does, and does not claim more than it knows', () => {
    const item = itemOf(read().model, 'prod');
    expect(afterOf(item).title).toBe('When you approve');
    expect(roadOf(item, undefined)!.map((s) => s.name)).toEqual(['On main', 'UAT passed', 'PROD', 'Done']);
    const unclean = itemOf(read((s) => (s.inbox.items[0].answers = [])).model, 'prod');
    expect(afterOf(unclean).title).toBe('Why there is no button');
    expect(roadOf(unclean, undefined)![0]!.state).toBe('todo');
  });
});
