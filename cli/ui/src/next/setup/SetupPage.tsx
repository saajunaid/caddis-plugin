/** First page (`#/setup`): coding agents, tools and project folders. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Mark } from '../brand/Brand';
import { go, outside } from '../route';
import { savePrefs } from '../savedPrefs';
import { plural } from '../text';
import { addSetupRepos, getSetup, installAgent, installPython, MAX_REPOS, scanSetupRepos, SIGNED_OUT, type ScanResult, type SetupAgent, type SetupTool, type SetupView } from './api';
import './setup.css';

const POLL_MS = 2_000;

/** The words, the colour and the button of each state. */
const AGENT: Record<SetupAgent['state'], { words: string; tone: string; button?: 'Install' | 'Update' }> = {
  current: { words: 'Ready', tone: 't-done' },
  ahead: { words: 'Ready, newer than this app', tone: 't-done' },
  missing: { words: 'Found, caddis is not installed', tone: 't-you', button: 'Install' },
  stale: { words: 'Found, an update is ready', tone: 't-you', button: 'Update' },
  unsupported: { words: 'Found, caddis cannot set it up yet', tone: 'q' },
  absent: { words: 'Not found', tone: 'q' },
  unknown: { words: 'Could not check', tone: 'q' },
};
const TOOL: Record<SetupTool['id'], { name: string; why: string; href?: string }> = {
  python: { name: 'Python', why: 'The agents need it for the caddis hooks. It comes from python.org, for your user only.' },
  git: { name: 'git', why: 'The agents need it to save changes in your projects.', href: 'https://git-scm.com/download/win' },
  gh: { name: 'GitHub CLI (gh)', why: 'The hub needs it to show your pull requests.', href: 'https://cli.github.com' },
};

const errText = (e: unknown): string => (e instanceof Error ? e.message : String(e));

interface RowProps {
  kind: 'agent' | 'tool';
  name: string;
  words: string;
  tone: string;
  version: string | null;
  hint?: string | false;
  last: SetupView['last'];
  error?: string;
  children?: ReactNode;
}
function Row({ kind, name, words, tone, version, hint, last, error, children }: RowProps): JSX.Element {
  return (
    <div className="setup-row" data-testid={`${kind}-row`}>
      <div className="setup-info">
        <div className="setup-line">
          <b>{name}</b>
          <span className={tone}>{words}</span>
          {version !== null && <small className="q">{version}</small>}
        </div>
        {hint && <p className="q">{hint}</p>}
        {last && (last.text || !last.ok) && <p className={last.ok ? 'note-line' : 'note-line bad'}>{last.text || 'The install did not finish.'}</p>}
        {error && <p className="note-line bad" role="alert">{error}</p>}
      </div>
      {children}
    </div>
  );
}

export default function SetupPage(): JSX.Element {
  const [view, setView] = useState<SetupView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ what: string; text: string } | null>(null);
  const [checking, setChecking] = useState(false);
  const [starting, setStarting] = useState<string | null>(null);
  /** For screen readers: one status element that is on the page from the start. */
  const [said, setSaid] = useState('');

  const [folder, setFolder] = useState('');
  const [looking, setLooking] = useState(false);
  const [adding, setAdding] = useState(false);
  const [folderError, setFolderError] = useState<string | null>(null);
  const [added, setAdded] = useState('');
  const [scan, setScan] = useState<ScanResult | null>(null);
  const [ticked, setTicked] = useState<Set<string>>(() => new Set());

  const mounted = useRef(true);
  const seq = useRef(0);
  const field = useRef<HTMLInputElement>(null);

  /** Read the state. An answer that comes after a newer read, or after the page closed, is dropped. */
  const read = async (fresh: boolean, failed?: string): Promise<SetupView | null> => {
    const mine = ++seq.current;
    const end = await getSetup(fresh).then((next) => ({ next, text: null }), (e: unknown) => ({ next: null, text: errText(e) === SIGNED_OUT ? SIGNED_OUT : (failed ?? errText(e)) }));
    if (!mounted.current || mine !== seq.current) return null;
    if (end.next) setView(end.next);
    setError(end.text);
    return end.next;
  };

  useEffect(() => {
    mounted.current = true;
    void read(false);
    return () => {
      mounted.current = false;
    };
  }, []);

  const running = view?.running ?? null;
  useEffect(() => {
    if (!running) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let on = true;
    const again = (): void => {
      timer = setTimeout(() => void read(false, 'The hub did not answer. Trying again.').then(() => on && again()), POLL_MS);
    };
    again();
    return () => {
      on = false;
      clearTimeout(timer);
    };
  }, [running]);

  const before = useRef<string | null>(null);
  useEffect(() => {
    if (before.current && !running) {
      setRowError(null); // "Another install is running" is over
      setSaid(view?.last?.text || (view?.last?.ok ? 'The install is done.' : 'The install did not finish.'));
    }
    before.current = running;
  }, [running]);

  const busy = Boolean(running || starting);

  const onCheckAgain = async (): Promise<void> => {
    if (busy || checking || adding) return;
    setChecking(true);
    setRowError(null);
    setSaid('Checking…');
    const next = await read(true);
    if (!mounted.current) return;
    setChecking(false);
    setSaid(next ? 'The check is done.' : '');
  };

  const onInstall = async (what: string, name: string, begin: () => Promise<{ running: string }>): Promise<void> => {
    if (busy) return;
    setStarting(what);
    setRowError(null);
    setSaid(`Installing ${name}. This can take some minutes.`);
    try {
      const reply = await begin();
      if (!mounted.current) return;
      seq.current += 1;
      setView((old) => old && { ...old, running: reply.running, last: null });
    } catch (e) {
      if (!mounted.current) return;
      setSaid('');
      setRowError({ what, text: errText(e) });
      void read(false); // the page had an old state
    } finally {
      if (mounted.current) setStarting(null);
    }
  };

  const mine = new Set(view?.repos);
  const open = scan ? scan.repos.filter((p) => !mine.has(p)) : [];
  const chosen = open.filter((p) => ticked.has(p));

  const onLook = async (): Promise<void> => {
    if (looking || adding) return;
    setLooking(true);
    setFolderError(null);
    setAdded('');
    setSaid('Looking for projects…');
    try {
      const found = await scanSetupRepos(folder);
      if (!mounted.current) return;
      setScan(found);
      setTicked(new Set(found.repos));
      setSaid(foundText(found));
    } catch (e) {
      if (!mounted.current) return;
      setSaid('');
      setFolderError(errText(e));
    } finally {
      if (mounted.current) setLooking(false);
    }
  };

  const onAdd = async (): Promise<void> => {
    if (busy || adding || chosen.length === 0) return;
    setAdding(true);
    setFolderError(null);
    try {
      const repos = await addSetupRepos(chosen);
      if (!mounted.current) return;
      const text = `${plural(chosen.length, 'project')} added.`;
      seq.current += 1;
      setView((old) => old && { ...old, repos });
      setScan(null);
      setAdded(text);
      setSaid(text);
      field.current?.focus();
    } catch (e) {
      if (!mounted.current) return;
      setFolderError(errText(e));
      void read(false); // a part can be saved
    } finally {
      if (mounted.current) setAdding(false);
    }
  };

  const onOpenHub = (): void => {
    savePrefs({ setupDone: true });
    go('#/today');
  };

  const installing = <button type="button" className="b" disabled>Installing…</button>;
  const rowState = (id: string): { active: boolean; last: SetupView['last']; error?: string } => {
    const active = running === id || starting === id;
    return { active, last: !active && view?.last?.what === id ? view.last : null, error: rowError?.what === id ? rowError.text : undefined };
  };
  const WAIT = 'This can take some minutes.';
  const agents = [...(view?.agents ?? [])].sort((a, b) => Number(b.present) - Number(a.present));
  /** Something on this page still has a yellow button, so "Open the hub" is a plain one. */
  const todo = chosen.length > 0 || agents.some((a) => AGENT[a.state].button) || view?.tools.some((t) => t.id === 'python' && !t.found);

  return (
    <div className="setup">
      <div className="setup-head">
        <Mark />
        <div>
          <h1>Set up caddis</h1>
          <p className="q">Three steps. You can come back to this page later.</p>
        </div>
      </div>
      <p className="sr" role="status">{said}</p>

      {error && <p className="note-line bad" role="alert">{error}</p>}
      {!view && !error && <p className="place">Looking for your agents and tools. This can take some seconds.</p>}

      {view && (
        <>
          <section className="panel setup-sec">
            <h2>1. Coding agents</h2>
            {!agents.some((a) => a.present) && <p className="note-line warn">Install a coding agent first. Then press “Check again”.</p>}
            <div className="setup-rows">
              {agents.map((agent) => {
                const { words, tone, button } = AGENT[agent.state];
                const { active, last, error: text } = rowState(agent.id);
                const trust = agent.id === 'codex' && tone === 't-done' && 'Open Codex, type /hooks and trust the caddis hooks one time.';
                return (
                  <Row key={agent.id} kind="agent" name={agent.name} words={words} tone={tone} version={agent.version && `caddis ${agent.version}`} hint={active ? WAIT : trust} last={last} error={text}>
                    {active ? installing : button && (
                      <button
                        type="button"
                        className="b p"
                        aria-label={`${button} caddis in ${agent.name}`}
                        disabled={busy}
                        onClick={() => void onInstall(agent.id, `caddis in ${agent.name}`, () => installAgent(agent.id))}
                      >
                        {button}
                      </button>
                    )}
                  </Row>
                );
              })}
            </div>
          </section>

          <section className="panel setup-sec">
            <h2>2. Tools</h2>
            <div className="setup-rows">
              {view.tools.map((tool) => {
                const { name, why, href } = TOOL[tool.id];
                const { active, last, error: text } = rowState(tool.id);
                return (
                  <Row key={tool.id} kind="tool" name={name} words={tool.found ? 'Found' : 'Not found'} tone={tool.found ? 't-done' : 'q'} version={tool.version} hint={active ? WAIT : !tool.found && why} last={last} error={text}>
                    {active ? installing : !tool.found && (href ? (
                      <a className="lk" href={href} {...outside(href)}>Download {name}</a>
                    ) : (
                      <button type="button" className="b p" disabled={busy} onClick={() => void onInstall(tool.id, name, installPython)}>Add Python</button>
                    ))}
                  </Row>
                );
              })}
            </div>
          </section>

          <section className="panel setup-sec">
            <h2>3. Project folders</h2>
            {view.repos.length === 0 ? (
              <p className="q">No project folder yet.</p>
            ) : (
              <ul className="setup-paths" tabIndex={0} aria-label="Your project folders">
                {view.repos.map((r) => <li key={r}>{r}</li>)}
              </ul>
            )}
            {added && <p className="note-line good">{added}</p>}

            <div className="setup-look">
              <label htmlFor="setup-folder" className="setup-label">Folder</label>
              <div className="setup-field">
                <input
                  id="setup-folder"
                  ref={field}
                  type="text"
                  placeholder="C:\Projects"
                  aria-describedby="setup-hint"
                  value={folder}
                  autoCapitalize="none"
                  spellCheck={false}
                  onChange={(e) => setFolder(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key !== 'Enter' || e.nativeEvent.isComposing) return;
                    e.preventDefault();
                    void onLook();
                  }}
                />
                <button type="button" className="b" onClick={() => void onLook()}>{looking ? 'Looking…' : 'Find projects'}</button>
              </div>
              <p id="setup-hint" className="q">Leave it empty to look in the usual places.</p>
            </div>

            {folderError && <p className="note-line bad" role="alert">{folderError}</p>}

            {scan && (
              <>
                <div className="setup-bar">
                  <p className="q">{foundText(scan)}</p>
                  {open.length > 1 && (
                    <button type="button" className="b" onClick={() => setTicked(new Set(chosen.length > 0 ? [] : open))}>
                      {chosen.length > 0 ? 'Untick all' : 'Tick all'}
                    </button>
                  )}
                </div>
                <div className="setup-found" role="group" aria-label="Projects found">
                  {scan.repos.map((p) => (
                    <label key={p} className="setup-check">
                      {!mine.has(p) && (
                        <input
                          type="checkbox"
                          checked={ticked.has(p)}
                          onChange={(e) => {
                            const next = new Set(ticked);
                            if (e.target.checked) next.add(p);
                            else next.delete(p);
                            setTicked(next);
                          }}
                        />
                      )}
                      <span className="setup-path">{p}</span>
                      {mine.has(p) && <span className="q">already added</span>}
                    </label>
                  ))}
                </div>
                {open.length > 0 && (
                  <button type="button" className="b p setup-add" disabled={busy || adding || chosen.length === 0} onClick={() => void onAdd()}>
                    {chosen.length > 0 ? `Add ${plural(chosen.length, 'project')}` : 'Add'}
                  </button>
                )}
              </>
            )}
          </section>
        </>
      )}

      <div className="setup-foot">
        <button type="button" className="b" disabled={busy} onClick={() => void onCheckAgain()}>{checking ? 'Checking…' : 'Check again'}</button>
        {chosen.length > 0 && <p className="t-you">{plural(chosen.length, 'project')} {chosen.length === 1 ? 'is' : 'are'} not added yet.</p>}
        <button type="button" className={todo ? 'b' : 'b p'} onClick={onOpenHub}>Open the hub</button>
      </div>
    </div>
  );
}

function foundText({ repos, root }: ScanResult): string {
  const where = root ?? 'the usual places';
  if (repos.length === 0) return `No project found in ${where}.`;
  return `${plural(repos.length, 'project')} found in ${where}.${repos.length >= MAX_REPOS ? ` The list stopped at ${MAX_REPOS}.` : ''}`;
}
