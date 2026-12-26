/** The guides, `#/learn/<guide>` and `#/learn/<guide>/<entry>`. A written guide is `doc:<repo>:<file>`. */
import { useEffect, useMemo } from 'react';
import { guideStatus, type Guide } from '../../guide/model';
import { isTyping } from '../../shell/keys';
import { useHub } from '../hub';
import { Icon } from '../icons';
import { go } from '../route';
import { plural } from '../text';
import { guideDocs, type GuideDoc, type Part } from './guides';
import { PluginMap } from './PluginMap';
import { WallPoster } from './WallPoster';
import './sheets.css';
import { learnHref, useWritten } from './written';
import { Unread, WrittenSheet } from './WrittenSheet';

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

function Sheet({ doc, guide, version }: { doc: GuideDoc; guide: Guide; version: string | null }): JSX.Element {
  return (
    <article className={doc.drawing ? 'sheet drawn' : 'sheet'}>
      <header className="sh">
        <a className="lk back mob" href="#/learn"><Icon name="prev" plain />All guides</a>
        <span className="pos">{version ? `caddis ${version}` : ''}</span>
      </header>
      <div className="body">
        <div className="mainc md">
          <h1>{doc.title}</h1>
          <p className="lead">{doc.lead}</p>
          {!doc.drawing && doc.parts.map((p) => <PartView key={p.id} part={p} />)}
        </div>
        {!doc.drawing && (
          <aside className="sidec">
            <section>
              <h3>In this guide</h3>
              <ul className="toc">
                {doc.parts.map((p) => <li key={p.id}><button type="button" onClick={() => show(p.id)}>{p.title}</button></li>)}
              </ul>
            </section>
          </aside>
        )}
        {doc.drawing === 'wall' && <WallPoster guide={guide} />}
        {doc.drawing === 'map' && <PluginMap guide={guide} />}
      </div>
    </article>
  );
}

export default function LearnPage(): JSX.Element {
  const { state, route } = useHub();
  const docs = useMemo(() => guideDocs(state.guide), [state.guide]);
  const status = useMemo(() => guideStatus(state.guide), [state.guide]);
  const written = useWritten();
  const [wanted, entry] = route.args;
  // A phone shows the list first. A wide page shows the first guide beside the list.
  const doc = docs.find((d) => d.id === wanted) ?? (wanted === undefined && !isPhone() ? docs[0] : undefined);
  const file = written.list?.find((g) => g.id === wanted);
  const open = file?.id ?? doc?.id;
  const ids = [...docs, ...(written.list ?? [])].map((d) => d.id);
  const many = new Set(written.list?.map((g) => g.repo)).size > 1;
  /** The address names a written guide, and the list of them is not here. */
  const waiting = !!wanted?.startsWith('doc:') && (written.list === null || written.failed);
  const version = (state.guide as { version?: unknown } | null)?.version;

  useEffect(() => {
    if (entry) show(entry);
  }, [doc?.id, entry]);

  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      const by = e.key.toLowerCase() === 'j' ? 1 : e.key.toLowerCase() === 'k' ? -1 : 0;
      if (!by || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || isTyping(e.target) || document.querySelector('[role=dialog]')) return;
      const next = ids[ids.indexOf(open ?? '') + by];
      e.preventDefault();
      if (next) go(learnHref(next));
    };
    // In the capture phase: the shell leaves a used key alone.
    document.addEventListener('keydown', key, true);
    return () => document.removeEventListener('keydown', key, true);
  });

  if (ids.length === 0 && !waiting) return <NoGuide raw={state.guide} />;
  const row = (id: string, title: string, under: string | null): JSX.Element => (
    <li key={id}>
      <a className="it" href={learnHref(id)} aria-current={id === open}>
        <b>{title}</b>
        {under && <small>{under}</small>}
      </a>
    </li>
  );
  const groups = !!written.list?.length;
  return (
    <div className={`read lrn${wanted && (open || waiting) ? ' has' : ''}`}>
      <aside className="side">
        <h2>Learn <em>{plural(ids.length, 'guide')}</em></h2>
        {wanted && !open && !waiting && <p className="q">There is no guide with that name.</p>}
        <ol className="list">
          {groups && docs.length > 0 && <li className="gh">caddis</li>}
          {docs.map((d) => row(d.id, d.title, plural(d.parts.length, 'part')))}
          {groups && <li className="gh">Written guides</li>}
          {written.list?.map((g) => row(g.id, g.title, many ? g.label : null))}
        </ol>
      </aside>
      {doc && status.kind === 'ok' && <Sheet doc={doc} guide={status.guide} version={typeof version === 'string' ? version : null} />}
      {file && <WrittenSheet key={file.id} guide={file} all={written.list!} />}
      {waiting && (
        <article className="sheet">
          <header className="sh"><a className="lk back mob" href="#/learn">All guides</a></header>
          <div className="body">
            <div className="mainc">{written.failed ? <Unread retry={written.retry} /> : <p className="q" role="status">Reading the guide…</p>}</div>
          </div>
        </article>
      )}
    </div>
  );
}
