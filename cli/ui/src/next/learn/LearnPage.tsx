/** The guides, `#/learn/<guide>` and `#/learn/<guide>/<entry>`. */
import { useEffect, useMemo } from 'react';
import { guideStatus } from '../../guide/model';
import { isTyping } from '../../shell/keys';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { go } from '../route';
import { plural } from '../text';
import { guideDocs, type GuideDoc, type Part } from './guides';

const href = (id: string): string => `#/learn/${id}`;
const isPhone = (): boolean => window.innerWidth < 761;
const show = (id: string): void => document.getElementById(id)?.scrollIntoView?.({ block: 'start' });

/** Why there is no guide to show. */
function NoGuide({ raw }: { raw: unknown }): JSX.Element {
  const status = guideStatus(raw);
  return (
    <div className="allclear" role="status">
      <div>
        <h2>{status.kind === 'newer' ? 'The guide is newer than this hub.' : status.kind === 'error' ? 'The guide could not be read.' : 'No guide yet.'}</h2>
        <p>
          {status.kind === 'newer' && <>Update the hub: <code>npm i -g @caddis/cli@latest</code></>}
          {status.kind === 'error' && <>{status.message} Run <code>caddis doctor</code> to check the install.</>}
          {status.kind === 'missing' && 'The hub reads the guide data in its first minute.'}
        </p>
      </div>
    </div>
  );
}

function PartView({ part }: { part: Part }): JSX.Element {
  return (
    <section id={part.id}>
      <h2>{part.title}</h2>
      {part.entries.map((e) => (
        <div key={e.anchor} id={e.anchor} className="entry" data-testid="guide-entry">
          <h3><code>{e.name}</code></h3>
          <p>{e.text}</p>
          {e.steps && e.steps.length > 0 && <ul>{e.steps.map((s, i) => <li key={i}>{s}</li>)}</ul>}
          {e.meta && <p className="q">{e.meta}</p>}
        </div>
      ))}
    </section>
  );
}

function Sheet({ doc, version }: { doc: GuideDoc; version: string | null }): JSX.Element {
  return (
    <article className="sheet">
      <header className="sh">
        <a className="lk back mob" href="#/learn"><Icon name="prev" plain />All guides</a>
        <span className="pos">{version ? `caddis ${version}` : ''}</span>
      </header>
      <div className="body">
        <div className="mainc md">
          <h1>{doc.title}</h1>
          <p className="lead">{doc.lead}</p>
          {doc.elsewhere ? (
            <>
              <ul>{doc.parts.map((p) => <li key={p.id} id={p.id}>{p.title}</li>)}</ul>
              <p><a href={doc.elsewhere}>Open it on the present hub</a></p>
            </>
          ) : (
            doc.parts.map((p) => <PartView key={p.id} part={p} />)
          )}
        </div>
        {!doc.elsewhere && (
          <aside className="sidec">
            <section>
              <h3>In this guide</h3>
              <ul className="toc">
                {doc.parts.map((p) => <li key={p.id}><button type="button" onClick={() => show(p.id)}>{p.title}</button></li>)}
              </ul>
            </section>
          </aside>
        )}
      </div>
    </article>
  );
}

export default function LearnPage(): JSX.Element {
  const { state, route } = useHub();
  const docs = useMemo(() => guideDocs(state.guide), [state.guide]);
  const [wanted, entry] = route.args;
  // A phone shows the list first. A wide page shows the first guide beside the list.
  const doc = docs.find((d) => d.id === wanted) ?? (wanted === undefined && !isPhone() ? docs[0] : undefined);
  const version = (state.guide as { version?: unknown } | null)?.version;

  useEffect(() => {
    if (entry) show(entry);
  }, [doc?.id, entry]);

  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      const by = e.key.toLowerCase() === 'j' ? 1 : e.key.toLowerCase() === 'k' ? -1 : 0;
      if (!by || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || isTyping(e.target) || document.querySelector('[role=dialog]')) return;
      const next = docs[docs.findIndex((d) => d.id === doc?.id) + by];
      e.preventDefault();
      if (next) go(href(next.id));
    };
    // In the capture phase: the shell leaves a used key alone.
    document.addEventListener('keydown', key, true);
    return () => document.removeEventListener('keydown', key, true);
  }, [docs, doc?.id]);

  if (docs.length === 0) return <NoGuide raw={state.guide} />;
  return (
    <div className={`read lrn${wanted && doc ? ' has' : ''}`}>
      <aside className="side">
        <h2>Learn <em>{plural(docs.length, 'guide')}</em></h2>
        {wanted && !doc && <p className="q">There is no guide with that name.</p>}
        <ol className="list">
          {docs.map((d) => (
            <li key={d.id}>
              <a className="it" href={href(d.id)} aria-current={d.id === doc?.id}>
                <b>{d.title}</b>
                <small>{plural(d.parts.length, 'part')}</small>
              </a>
            </li>
          ))}
        </ol>
      </aside>
      {doc && <Sheet doc={doc} version={typeof version === 'string' ? version : null} />}
    </div>
  );
}
