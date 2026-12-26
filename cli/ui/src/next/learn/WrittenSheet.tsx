/** One written guide. Its text loads when the guide is opened. */
import { useEffect, useMemo, useState } from 'react';
import { getGuide } from '../../api';
import { Icon } from '../icons';
import { DocBlocks, plain } from '../plans/PhaseDocView';
import { parsePhase } from '../plans/phaseDoc';
import { guideLink, type Written } from './written';

export function Unread({ retry }: { retry: () => void }): JSX.Element {
  return (
    <p className="q" role="alert">
      The guide could not be read. <button type="button" className="lk" onClick={retry}>Try again</button>
    </p>
  );
}

export function WrittenSheet({ guide, all }: { guide: Written; all: Written[] }): JSX.Element {
  const [found, setFound] = useState<{ id: string; text: string | null } | null>(null);
  const [tries, setTries] = useState(0);
  const id = `${guide.id}|${tries}`;
  useEffect(() => {
    let live = true;
    getGuide(guide.repo, guide.name).then(
      (r) => live && setFound({ id, text: r.text }),
      () => live && setFound({ id, text: null }),
    );
    return () => {
      live = false;
    };
  }, [id, guide.repo, guide.name]);
  const text = found?.id === id ? found.text : undefined;
  const doc = useMemo(() => {
    if (typeof text !== 'string') return null;
    const read = parsePhase(text, true);
    // The page shows the first heading as its title.
    const title = read.blocks.findIndex((b) => b.kind === 'head' && b.level === 1);
    return { ...read, blocks: read.blocks.filter((_, i) => i !== title) };
  }, [text]);
  const parts = doc?.blocks.flatMap((b, i) => (b.kind === 'head' && b.level === 2 ? [{ i, title: plain(b.text) }] : [])) ?? [];

  return (
    <article className="sheet" data-testid="written">
      <header className="sh">
        <a className="lk back mob" href="#/learn"><Icon name="prev" plain />All guides</a>
        <span className="pos">{guide.label}/docs/guide/{guide.name}</span>
      </header>
      <div className="body">
        <div className="mainc md">
          <h1>{guide.title}</h1>
          {text === undefined && <p className="q" role="status">Reading the guide…</p>}
          {text === null && <Unread retry={() => setTries((n) => n + 1)} />}
          {doc && (doc.blocks.length ? <DocBlocks doc={doc} link={guideLink(guide, all)} /> : <p className="q">This guide has no text.</p>)}
        </div>
        {parts.length > 0 && (
          <aside className="sidec">
            <section>
              <h3>In this guide</h3>
              <ul className="toc">
                {parts.map((p) => (
                  <li key={p.i}>
                    <button type="button" onClick={() => document.getElementById(`h-${p.i}`)?.scrollIntoView?.({ block: 'start' })}>{p.title}</button>
                  </li>
                ))}
              </ul>
            </section>
          </aside>
        )}
      </div>
    </article>
  );
}
