import { useCallback, useEffect, useState } from 'react';
import { ApiError, getPlanPhase } from '../../api';
import { Icon } from '../icons';
import type { PlanView } from '../model';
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

export function DocBlocks({ doc }: { doc: PhaseDoc }): JSX.Element {
  return (
    <div className="doc-text">
      {doc.blocks.map((b, i) => {
        if (b.kind === 'head') return <h4 key={i}><Inline text={b.text} /></h4>;
        if (b.kind === 'code') return <pre key={i}>{b.text}</pre>;
        if (b.kind === 'p') {
          if (!b.label) return <p key={i}><Inline text={b.text} /></p>;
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
              <li key={k}>
                {item.done === null ? <span className="dot" aria-hidden="true" /> : <Icon name={item.done ? 'done' : 'todo'} />}
                <span><Inline text={item.text} />{item.done && <span className="sr"> (done)</span>}</span>
              </li>
            ))}
          </ul>
        );
      })}
      {doc.cut && <p className="q">The hub keeps the start of a long step. Read the rest in the plan file.</p>}
    </div>
  );
}
