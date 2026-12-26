/**
 * The guides of the new hub, made from the data and the pure functions of the guide of the present hub (../../guide/).
 * No text is copied: when the data changes, both hubs show the change.
 */
import { buildGuide, guideStatus, invokeText, anchorId, type Guide } from '../../guide/model';
import { mindMap, posterModel } from '../../guide/poster';
import { wallModel } from '../../guide/wall';
import type { GuideRef } from '../search/items';

export interface Entry {
  anchor: string;
  name: string;
  text: string;
  meta?: string;
  steps?: string[];
}

export interface Part {
  id: string;
  title: string;
  entries: Entry[];
}

export interface GuideDoc {
  id: string;
  title: string;
  lead: string;
  parts: Part[];
  /** Set when this page has only the list of parts: the address of the full view on the present hub. */
  elsewhere?: string;
}

const part = (title: string, entries: Entry[] = []): Part => ({ id: '', title, entries });

/** Two parts can have one title, so the id of a part is its place in the guide. */
const numbered = (doc: GuideDoc): GuideDoc => ({ ...doc, parts: doc.parts.map((p, i) => ({ ...p, id: `part-${i + 1}` })) });

function docsOf(g: Guide): GuideDoc[] {
  const view = buildGuide(g, '');
  const poster = posterModel(g);
  const stages = [...poster.flow, ...poster.bands];
  const stageName = (id: string): string => stages.find((s) => s.id === id)?.label ?? 'Other';
  return [
    {
      id: 'at-a-glance',
      title: 'caddis at a glance',
      lead: 'The commands in the order of the work: the stages first, then what goes on beside them.',
      parts: stages
        .filter((s) => s.commands.length > 0)
        .map((s) => part(s.label, s.commands.map((c) => ({ anchor: c.anchor, name: `/${c.name}`, text: c.blurb, meta: c.daily ? 'daily' : undefined })))),
    },
    {
      id: 'commands',
      title: 'Commands',
      lead: 'Each command, with its steps. The forms are for Claude Code.',
      // Two groups of the data can have the name "Other": they are one part here.
      parts: [...new Set(view.commands.groups.map((group) => stageName(group.id)))].map((name) =>
        part(name, view.commands.groups.filter((group) => stageName(group.id) === name).flatMap((group) => group.entries).map((c) => ({
          anchor: anchorId('command', c.name), name: `/caddis:${c.name}`, text: c.description, meta: invokeText('command', c),
          steps: c.steps.map(([n, title]) => `${n} ${title}`),
        }))),
      ),
    },
    {
      id: 'agents',
      title: 'Agents',
      lead: 'Helpers that work in their own context.',
      parts: [false, true]
        .map((writes) =>
          part(writes ? 'Writes files' : 'Read only', g.agents.filter((a) => a.writes === writes).map((a) => ({
            anchor: anchorId('agent', a.name), name: a.name, text: a.description, meta: `Model: ${a.model || 'not known'}`,
          }))),
        )
        .filter((p) => p.entries.length > 0),
    },
    {
      id: 'skills',
      title: 'Skills',
      lead: 'Knowledge that a session loads when it needs it.',
      parts: view.skills.groups.map((group) =>
        part(group.title, group.entries.map((s) => ({ anchor: anchorId('skill', s.name), name: s.name, text: s.description, meta: s.core ? 'core' : undefined }))),
      ),
    },
    {
      id: 'hooks',
      title: 'Hooks',
      lead: 'They run by themselves.',
      parts: view.hooks.groups.map((group) =>
        part(group.title, group.entries.map((h, i) => ({
          anchor: anchorId('hook', `${h.event}-${i}`), name: h.handler, text: invokeText('hook', h),
        }))),
      ),
    },
    {
      id: 'runtimes',
      title: 'Runtimes',
      lead: 'Where caddis runs, and what each runtime receives.',
      parts: view.runtimes.groups.map((group) =>
        part('Runtimes', group.entries.map((r) => ({ anchor: anchorId('command', `runtime-${r.name}`), name: r.name, text: r.kinds.join(', ') }))),
      ),
    },
    {
      id: 'wall-poster',
      title: 'Wall poster',
      lead: 'One A4 sheet to print. This page does not draw it. It has these parts.',
      parts: wallModel(g).cards.map((c) => part(`${c.label}: ${c.sub}`)),
      elsewhere: '/#/guide/wall',
    },
    {
      id: 'map',
      title: 'Map',
      lead: 'The whole of caddis as one picture. This page does not draw it. It has these parts.',
      parts: mindMap(poster, 100).filter((n) => n.parent === 'root').map((n) => part(n.label)),
      elsewhere: '/#/guide/map',
    },
  ];
}

/** Empty when the hub has no guide data that this page can read. */
export function guideDocs(raw: unknown): GuideDoc[] {
  const status = guideStatus(raw);
  return status.kind === 'ok' ? docsOf(status.guide).map(numbered) : [];
}

/** For the search: each guide, and each command, agent and skill in it. */
export const guideRefs = (docs: GuideDoc[]): GuideRef[] =>
  docs.map((d) => ({
    id: d.id,
    title: d.title,
    entries: ['commands', 'agents', 'skills'].includes(d.id) ? d.parts.flatMap((p) => p.entries) : [],
  }));
