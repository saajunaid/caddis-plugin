import type { PrView, WaitItem } from '../model';

/** What the item page says about one waiting item. Pure, and only from what the hub knows. */

export const factOf = (item: WaitItem, name: string): string | null => item.facts.find(([k]) => k === name)?.[1] ?? null;

export interface RoadStep {
  name: string;
  state: 'done' | 'you' | 'todo';
}

const step = (name: string, done: boolean): RoadStep => ({ name, state: done ? 'done' : 'todo' });

/** The way of a release or of a pull request, with the place that waits. null: this kind of item has no way. */
export function roadOf(item: WaitItem, pr: PrView | undefined): RoadStep[] | null {
  if (item.kind === 'prod') {
    const uat = factOf(item, 'Test on UAT');
    // Only a clean run is known to be the newest one on main.
    const clean = item.answers[0]?.kind === 'prod';
    return [
      step('On main', clean),
      step(uat === 'Passed' ? 'UAT passed' : uat === 'Skipped' ? 'UAT skipped' : 'UAT', uat === 'Passed'),
      { name: 'PROD', state: 'you' },
      step('Done', false),
    ];
  }
  if (item.kind !== 'pr' || !pr) return null;
  const green = pr.checks.pass > 0 && pr.checks.fail === 0 && pr.checks.run === 0;
  return [
    step('Code', true),
    step('Tests', green),
    step('Review', pr.times.reviewed !== null),
    { name: 'Merge', state: 'you' },
    step('Done', false),
  ];
}

/** What the first button does, in order. */
export function afterOf(item: WaitItem): { title: string; lines: string[] } {
  const first = item.answers[0];
  if (first?.kind === 'prod') {
    return {
      title: 'When you approve',
      lines: [
        'The hub reads GitHub and shows the commits that go live.',
        'You confirm the same run and commit. Nothing is approved before that.',
        'The hub refuses if the run is not the newest one on main, or an earlier job is not green.',
        'Then the run goes on to PROD. Your click is in the audit file.',
      ],
    };
  }
  if (item.kind === 'prod') {
    return { title: 'Why there is no button', lines: ['The hub approves only a clean run that is the newest one on main.', 'Open the run and look.'] };
  }
  if (first?.kind === 'act') {
    return {
      title: 'When you answer',
      lines: ['The hub sends your answer to the coordinator of this repo.', 'The result shows below the buttons.', 'Your click is in the audit file.'],
    };
  }
  if (first?.kind === 'open') {
    return { title: 'What happens next', lines: ['The button opens the pull request on GitHub.', 'The hub merges nothing. You merge it there, or you leave it.'] };
  }
  const chat = item.kind === 'waiting';
  return {
    title: 'How to answer',
    lines: chat
      ? ['The button copies the name of the chat. The hub sends nothing.', 'Open the chat with this name and answer there.']
      : ['The button copies a question for a chat. The hub sends nothing.', 'Paste it in a chat in this repo.', 'The chat reads the file, and asks you if it is still open.'],
  };
}

/** The heading over the words of the source. */
export const SOURCE_TITLE: Partial<Record<WaitItem['kind'], string>> = {
  question: 'The question',
  'owner-gate': 'What the source says',
  blocked: 'What the source says',
  pr: 'The pull request',
  waiting: 'The chat',
};

export const LINK_TEXT: Partial<Record<WaitItem['kind'], string>> = { prod: 'Open the run on GitHub', pr: 'Read it on GitHub' };

export const CHECK_WORD = { pass: 'Passed', fail: 'Red', run: 'Still runs', skip: 'Skipped' } as const;
export const CHECK_ICON = { pass: 'done', fail: 'block', run: 'run', skip: 'todo' } as const;
