/** The text of one plan step, as the plan file writes it, read into facts and blocks. Pure. */

export type DocBlock =
  | { kind: 'p'; label: string | null; text: string }
  | { kind: 'head'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'list'; items: { text: string; done: boolean | null }[] };

export interface PhaseDoc {
  /** Short facts that stand at the side: agent, model, risk, way back. */
  facts: Partial<Record<SideFact, string>>;
  blocks: DocBlock[];
  /** The hub keeps only the start of a long step. */
  cut: boolean;
}

export type SideFact = 'Agent' | 'Model' | 'Risk' | 'Way back' | 'Database' | 'Needs';

const SIDE: Record<string, SideFact> = {
  executor: 'Agent', agent: 'Agent', model: 'Model', risk: 'Risk', db: 'Database', database: 'Database', needs: 'Needs', depends: 'Needs', 'depends on': 'Needs',
  reverse: 'Way back', rollback: 'Way back', 'way back': 'Way back',
};
const LABEL = /\*\*([^*\n]{1,40}?)[:.]\*\*/g;
const BULLET = /^\s*(?:[-*+]|\d+[.)])\s+(?:\[([ xX])\]\s*)?(.*)$/;

export function parsePhase(text: string): PhaseDoc {
  const doc: PhaseDoc = { facts: {}, blocks: [], cut: text.endsWith('…') };
  let open: DocBlock | null = null;
  const push = (b: DocBlock): void => {
    doc.blocks.push(b);
    open = b;
  };
  /** One line that starts with `**Name:**` can hold several facts. */
  const labelled = (line: string): void => {
    const parts = line.split(LABEL);
    for (let i = 1; i < parts.length; i += 2) {
      const name = parts[i]!.trim();
      const value = parts[i + 1]!.trim();
      const side = SIDE[name.toLowerCase()];
      if (side) doc.facts[side] = value.replace(/\.$/, '');
      else push({ kind: 'p', label: name, text: value });
      if (side) open = null;
    }
  };
  let fence: { kind: 'code'; text: string } | null = null;
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith('```')) {
      fence = fence ? null : { kind: 'code', text: '' };
      if (fence) push(fence);
      else open = null;
      continue;
    }
    if (fence) {
      fence.text += `${fence.text ? '\n' : ''}${raw}`;
      continue;
    }
    const last = open as DocBlock | null;
    const bullet = BULLET.exec(raw);
    if (!line) open = null;
    else if (line.startsWith('**') && line.search(LABEL) === 0) labelled(line);
    else if (bullet) {
      const item = { text: bullet[2]!, done: bullet[1] === undefined ? null : bullet[1] !== ' ' };
      if (last?.kind === 'list') last.items.push(item);
      else push({ kind: 'list', items: [item] });
    } else if (/^#{3,6}\s/.test(line)) {
      push({ kind: 'head', text: line.replace(/^#+\s*/, '') });
      open = null;
    } else if (last?.kind === 'p') last.text = `${last.text} ${line}`.trim();
    // A line that goes on under a bullet belongs to that bullet.
    else if (last?.kind === 'list' && /^\s/.test(raw)) last.items.at(-1)!.text += ` ${line}`;
    else push({ kind: 'p', label: null, text: line });
  }
  return doc;
}
