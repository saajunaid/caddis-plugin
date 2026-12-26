/** The text of one plan step, as the plan file writes it, read into facts and blocks. Pure. */

export type DocBlock =
  | { kind: 'p'; label: string | null; text: string }
  /** `level`: only in a written guide. */
  | { kind: 'head'; text: string; level?: number }
  | { kind: 'code'; text: string }
  | { kind: 'quote'; text: string }
  | { kind: 'table'; rows: string[][] }
  | { kind: 'list'; items: { text: string; done: boolean | null; mark?: string; depth?: number }[] };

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
/** "Owner decision" counts as a field also with no bold marks, or with the colon after them. */
const DECISION = /^(?:\*\*)?(Owner decisions?\b[^:*]{0,24})(?::\*\*|\*\*:|:)\s*/;
const BULLET = /^\s*(?:[-*+]|\d+[.)])\s+(?:\[([ xX])\]\s*)?(.*)$/;

const cells = (row: string): string[] => row.replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map((c) => c.replaceAll('\\|', '|').trim());

/** `guide`: a whole written guide, not a step of a plan. It has no facts, and it can have all headings, tables and quotes. */
export function parsePhase(source: string, guide = false): PhaseDoc {
  const text = guide ? source.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, '') : source;
  const doc: PhaseDoc = { facts: {}, blocks: [], cut: !guide && text.endsWith('…') };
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
    const line = guide ? raw.trim() : raw.trim().replace(DECISION, '**$1:** ');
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
    else if (!guide && line.startsWith('**') && line.search(LABEL) === 0) labelled(line);
    else if (guide && /^(-{3,}|\*{3,}|_{3,})$/.test(line)) open = null;
    else if (guide && line.startsWith('|')) {
      const row = cells(line);
      // The line under the head row only draws the table.
      if (row.every((c) => /^:?-+:?$/.test(c))) continue;
      if (last?.kind === 'table') last.rows.push(row);
      else push({ kind: 'table', rows: [row] });
    } else if (guide && line.startsWith('>')) {
      const said = line.replace(/^>+\s*/, '');
      if (!said) open = null;
      else if (last?.kind === 'quote') last.text = `${last.text} ${said}`;
      else push({ kind: 'quote', text: said });
    } else if (bullet) {
      const item: Extract<DocBlock, { kind: 'list' }>['items'][number] = { text: bullet[2]!, done: bullet[1] === undefined ? null : bullet[1] !== ' ' };
      if (guide) {
        const mark = /^\s*(\d+)[.)]/.exec(raw)?.[1];
        const depth = Math.min(3, Math.floor(raw.search(/\S/) / 2));
        if (mark) item.mark = `${mark}.`;
        if (depth) item.depth = depth;
      }
      if (last?.kind === 'list') last.items.push(item);
      else push({ kind: 'list', items: [item] });
    } else if ((guide ? /^#{1,6}\s/ : /^#{3,6}\s/).test(line)) {
      push({ kind: 'head', text: line.replace(/^#+\s*/, ''), ...(guide ? { level: line.indexOf(' ') } : {}) });
      open = null;
    } else if (last?.kind === 'p') last.text = `${last.text} ${line}`.trim();
    // A line that goes on under a bullet belongs to that bullet.
    else if (last?.kind === 'list' && /^\s/.test(raw)) last.items.at(-1)!.text += ` ${line}`;
    else push({ kind: 'p', label: null, text: line });
  }
  return doc;
}
