/** What the search can find. The ranking is the one of the palette of the present hub (palette/match.ts). */
import type { PaletteItem } from '../../palette/items';
import { rankItems } from '../../palette/match';
import type { Note } from '../../../../src/hub/notes.js';
import type { IconName } from '../icons';
import { learnHref } from '../learn/written';
import { STATUS_LABEL, type HubModel } from '../model';
import { itemHref, planHref } from '../route';
import { clockText, plainTitle, repoName } from '../text';

export interface Hit extends PaletteItem {
  icon: IconName;
  /** A command of the page. It has no address. */
  command?: () => void;
}

export interface GuideRef {
  id: string;
  title: string;
  /** The words of one entry, when the hit is an entry of a guide. */
  entries: { anchor: string; name: string }[];
}

export interface Command {
  label: string;
  icon: IconName;
  run: () => void;
}

export const MAX_HITS = 9;
/** With no words typed: the first items, then the commands. */
const FIRST_HITS = 5;

/** All in one group, so that a tie keeps the order of this list: what waits comes first. */
const hit = (id: string, label: string, hint: string, icon: IconName, href: string, keywords: string[] = []): Hit => ({
  id, label, hint, icon, keywords, group: 'Pages', action: href.startsWith('#') ? { kind: 'route', href } : { kind: 'url', url: href },
});

export function buildHits(model: HubModel, notes: Note[], guides: GuideRef[], commands: Command[]): Hit[] {
  return [
    ...model.waiting.map((w) => hit(`item:${w.id}`, w.title, `${w.label}, ${repoName(w.repo)}`, 'you', itemHref(w.id), [w.repo, 'waits'])),
    ...model.older.map((w) => hit(`item:${w.id}`, w.title, `Older, ${repoName(w.repo)}`, 'pause', itemHref(w.id), [w.repo])),
    ...model.plans.map((p) => {
      const done = p.steps.filter((s) => s.status === 'done').length;
      return hit(`plan:${p.id}`, p.title || p.name, `Plan, ${done} of ${p.steps.length} done`, 'plan', planHref(p.id), [p.name, p.repo]);
    }),
    ...model.plans.flatMap((p) =>
      p.steps.map((s) =>
        hit(`step:${p.id}#${s.key}`, `Step ${s.key}: ${s.title}`, `${STATUS_LABEL[s.status]}, ${p.name}`, s.status, planHref(p.id, s.key), [p.repo, 'phase']),
      ),
    ),
    ...model.prs.map((p) => {
      const done = p.stage === 'done';
      const state = done ? `Merged ${clockText(p.times.merged)}` : p.draft ? 'Draft' : 'Open';
      const href = p.step ? planHref(p.step.plan, p.step.key) : p.url;
      return hit(`pr:${p.id}`, `#${p.number} ${p.title}`, `${state}, ${repoName(p.repo)}`, done ? 'done' : 'review', href, [p.repo, 'pull request']);
    }),
    ...notes.map((n) =>
      hit(`note:${n.id}`, n.text.trim().split('\n')[0]!, ['Note', n.repo ? repoName(n.repo) : null].filter(Boolean).join(', '), 'note', `#/notes/${n.id}`, [n.text]),
    ),
    ...guides.map((g) => hit(`guide:${g.id}`, plainTitle(g.title), 'Guide', 'learn', learnHref(g.id))),
    ...guides.flatMap((g) =>
      g.entries.map((e) => hit(`guide:${g.id}:${e.anchor}`, e.name, `Guide: ${g.title}`, 'learn', `#/learn/${g.id}/${e.anchor}`)),
    ),
    ...commands.map((c): Hit => ({ ...hit(`command:${c.label}`, c.label, 'Command', c.icon, '#', ['command']), command: c.run })),
  ];
}

export function findHits(hits: Hit[], query: string): Hit[] {
  if (query.trim() !== '') return (rankItems(hits, query) as Hit[]).slice(0, MAX_HITS);
  const commands = hits.filter((h) => h.command);
  return [...hits.filter((h) => !h.command).slice(0, FIRST_HITS), ...commands].slice(0, MAX_HITS);
}
