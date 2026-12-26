import { useCallback, useEffect, useState } from 'react';
import { ApiError, getPlanPhase } from '../../api';
import { Icon } from '../icons';
import type { PlanView } from '../model';
import { outside } from '../route';
import { parsePhase, type PhaseDoc } from './phaseDoc';

export interface DocLoad {
  status: 'loading' | 'ready' | 'none' | 'error';
  doc: PhaseDoc | null;
  retry: () => void;
}

/** The text of one step through the present API. It reads again when the plan changes. */
export function usePhaseDoc(plan: PlanView | undefined, key: string): DocLoad {
  const [found, setFound] = useState<{ id: string; status: DocLoad['status']; doc: PhaseDoc | null } | null>(null);
  const [tries, setTries] = useState(0);
  const [repo, path, version] = [plan?.repoPath ?? '', plan?.path ?? null, plan?.changedAt ?? ''];
  const id = [repo, path, key, version, tries].join('|');
  useEffect(() => {
    if (path === null) return;
    let live = true;
    const done = (status: DocLoad['status'], doc: PhaseDoc | null): void => {
      if (live) setFound({ id, status, doc });
    };
    getPlanPhase(repo, path, key.toLowerCase()).then(
      (r) => done(r.text.trim() ? 'ready' : 'none', r.text.trim() ? parsePhase(r.text) : null),
      (e: unknown) => done(e instanceof ApiError && e.status === 404 ? 'none' : 'error', null),
    );
    return () => {
      live = false;
    };
  }, [id, repo, path, key]);
  const retry = useCallback(() => setTries((n) => n + 1), []);
  if (path === null) return { status: 'none', doc: null, retry };
  return found?.id === id ? { status: found.status, doc: found.doc, retry } : { status: 'loading', doc: null, retry };
}

export function DocStatus({ load }: { load: DocLoad }): JSX.Element {
  if (load.status === 'loading') return <p className="q" role="status">Reading the plan…</p>;
  if (load.status === 'none') return <p className="q">The plan has no text for this step.</p>;
  return (
    <p className="q" role="alert">
      The text could not be read. <button type="button" className="lk" onClick={load.retry}>Try again</button>
    </p>
  );
}

/** `code` in backticks stays code. Bold marks and link targets go. */
export function Inline({ text }: { text: string }): JSX.Element {
  const plain = text.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replaceAll('**', '');
  return <>{plain.split('`').map((part, i) => (i % 2 ? <code key={i}>{part}</code> : part))}</>;
}

const unescape = (text: string): string => text.replace(/\\([\\`*_{}[\]()#+\-.!|<>~])/g, '$1');
/** The words of a line, with no marks. */
export const plain = (text: string): string => unescape(text.replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/\*\*|`/g, ''));

/** Code, a picture or a link, bold, italic, or an address in angle brackets. */
const MARKS = /(`+)(.+?)\1|!?\[((?:\\.|[^\]\\])*)\]\(\s*([^)\s]+)(?:\s+"[^"]*")?\s*\)|\*\*(.+?)\*\*|(?<![\\\w*])\*(?![\s*])(.+?)(?<![\s\\])\*(?![\w*])|<(https?:\/\/[^\s>]+)>/g;

/** A line of a written guide. All text goes through React, so no text of a file becomes HTML. */
function Rich({ text, link }: { text: string; link: Linker }): JSX.Element {
  const out: (string | JSX.Element)[] = [];
  let from = 0;
  for (const m of text.matchAll(MARKS)) {
    const [all, , code, label, to, bold, italic, address] = m;
    if (m.index > from) out.push(unescape(text.slice(from, m.index)));
    from = m.index + all.length;
    const inner = (t: string): JSX.Element => <Rich text={t} link={link} />;
    if (code !== undefined) out.push(<code key={from}>{code}</code>);
    else if (bold !== undefined) out.push(<b key={from}>{inner(bold)}</b>);
    else if (italic !== undefined) out.push(<em key={from}>{inner(italic)}</em>);
    else {
      // A picture shows as its name.
      const target = all.startsWith('!') ? null : link(address ?? to!);
      const words = address ?? (label || to!);
      out.push(target ? <a key={from} href={target} {...outside(target)}>{inner(words)}</a> : <span key={from}>{inner(words)}</span>);
    }
  }
  out.push(unescape(text.slice(from)));
  return <>{out}</>;
}

type Linker = (to: string) => string | null;

export function DocBlocks({ doc, link }: { doc: PhaseDoc; link?: Linker }): JSX.Element {
  const line = (text: string): JSX.Element => (link ? <Rich text={text} link={link} /> : <Inline text={text} />);
  return (
    <div className={link ? 'guide' : 'doc-text'}>
      {doc.blocks.map((b, i) => {
        if (b.kind === 'head') {
          const Tag = !b.level ? 'h4' : b.level < 3 ? 'h2' : b.level === 3 ? 'h3' : 'h4';
          return <Tag key={i} id={b.level ? `h-${i}` : undefined}>{line(b.text)}</Tag>;
        }
        if (b.kind === 'code') return <pre key={i} tabIndex={link ? 0 : undefined}>{b.text}</pre>;
        if (b.kind === 'quote') return <blockquote key={i}>{line(b.text)}</blockquote>;
        if (b.kind === 'table') {
          const [head = [], ...rows] = b.rows;
          return (
            <div key={i} className="tw" tabIndex={0} role="region" aria-label="Table">
              <table>
                <thead><tr>{head.map((c, k) => <th key={k}>{line(c)}</th>)}</tr></thead>
                <tbody>{rows.map((row, r) => <tr key={r}>{row.map((c, k) => <td key={k}>{line(c)}</td>)}</tr>)}</tbody>
              </table>
            </div>
          );
        }
        if (b.kind === 'p') {
          if (!b.label) return <p key={i}>{line(b.text)}</p>;
          return (
            <div key={i}>
              <h4>{b.label}</h4>
              {b.text && <p><Inline text={b.text} /></p>}
            </div>
          );
        }
        return (
          <ul key={i} className="stp">
            {b.items.map((item, k) => (
              <li key={k} className={item.depth ? `d${item.depth}` : undefined}>
                {item.done !== null ? <Icon name={item.done ? 'done' : 'todo'} /> : item.mark ? <span className="num">{item.mark}</span> : <span className="dot" aria-hidden="true" />}
                <span>{line(item.text)}{item.done && <span className="sr"> (done)</span>}</span>
              </li>
            ))}
          </ul>
        );
      })}
      {doc.cut && <p className="q">The hub keeps the start of a long step. Read the rest in the plan file.</p>}
    </div>
  );
}
