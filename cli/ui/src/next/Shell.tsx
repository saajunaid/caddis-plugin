import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { isTyping } from '../shell/keys';
import { useTheme } from '../shell/useTheme';
import { Mark, Wordmark } from './brand/Brand';
import { FX, type EffectsMode } from './fx/fx.js';
import { useHub, type Hub } from './hub';
import { Icon, type IconName } from './icons';
import { useRobot } from './robot/robot';
import { go, itemHref, type Page } from './route';
import { savePrefs } from './savedPrefs';
import { Boundary, Outdated } from './states';
import { clockText } from './text';
import { StageDrawer } from './today/StageDrawer';
import { Today, ViewButton } from './today/Today';
import { useSync, type SyncApi } from './useSync';

const PAGES: Record<Exclude<Page, 'today'>, React.LazyExoticComponent<() => JSX.Element>> = {
  item: lazy(() => import('./item/ItemPage')),
  plans: lazy(() => import('./plans/PlansPage')),
  plan: lazy(() => import('./plans/PlanPage')),
  notes: lazy(() => import('./notes/NotesPage')),
  learn: lazy(() => import('./learn/LearnPage')),
  setup: lazy(() => import('./setup/SetupPage')),
};
const Search = lazy(() => import('./search/Search'));

const NAV: { page: Page; name: string; icon: IconName; pages: Page[] }[] = [
  { page: 'today', name: 'Today', icon: 'inbox', pages: ['today', 'item'] },
  { page: 'plans', name: 'Plans', icon: 'plan', pages: ['plans', 'plan'] },
  { page: 'notes', name: 'Notes', icon: 'note', pages: ['notes'] },
  { page: 'learn', name: 'Learn', icon: 'learn', pages: ['learn'] },
];
const EFFECTS: [EffectsMode, string][] = [['full', 'Full'], ['calm', 'Calm'], ['off', 'Off']];
const PRESS_LIFE_MS = 900;

/** The mode that is really on: "reduce motion" in the system turns full into calm. */
const shownMode = (mode: EffectsMode): EffectsMode => (FX.reduced() && mode === 'full' ? 'calm' : mode);

function EffectsMenu({ onClose }: { onClose: () => void }): JSX.Element {
  const { prefs, setPrefs, notices } = useHub();
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const press = (e: PointerEvent): void => {
      const t = e.target as Element;
      if (!box.current?.contains(t) && !t.closest('.fxb')) onClose();
    };
    document.addEventListener('pointerdown', press);
    return () => document.removeEventListener('pointerdown', press);
  }, [onClose]);
  return (
    <div id="fxm" role="dialog" aria-label="Effects, robot and notices" ref={box}>
      <div role="group" aria-label="Effects">
        <b>Effects</b>
        <span>
          {EFFECTS.map(([mode, name]) => (
            <button key={mode} type="button" aria-pressed={prefs.effects === mode} onClick={() => setPrefs({ effects: mode })}>{name}</button>
          ))}
        </span>
      </div>
      {FX.reduced() && prefs.effects === 'full' && <p>Your system asks for less motion, so full is calm now.</p>}
      <div role="group" aria-label="Robot">
        <b>Robot</b>
        <span>
          <button type="button" aria-pressed={prefs.robot} onClick={() => setPrefs({ robot: true })}>Show</button>
          <button type="button" aria-pressed={!prefs.robot} onClick={() => setPrefs({ robot: false })}>Hide</button>
        </span>
      </div>
      {notices.supported && (
        <div role="group" aria-label="Notices">
          <b>Notices</b>
          <span>
            <button type="button" aria-pressed={notices.on} onClick={() => !notices.on && notices.toggle()}>On</button>
            <button type="button" aria-pressed={!notices.on} onClick={() => notices.on && notices.toggle()}>Off</button>
          </span>
        </div>
      )}
      <a className="lk" href="#/setup" onClick={onClose}>Set up agents</a>
    </div>
  );
}

function Top({ sync, onTheme, onSearch }: { sync: SyncApi; onTheme: () => void; onSearch: () => void }): JSX.Element {
  const { route, model, prefs, notices } = useHub();
  const [menu, setMenu] = useState(false);
  const closeMenu = useRef(() => setMenu(false)).current;
  const effects = `Effects: ${shownMode(prefs.effects)}`;
  useEffect(() => {
    if (!menu) return;
    const key = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape') return;
      e.preventDefault();
      setMenu(false);
      document.querySelector<HTMLElement>('.fxb')?.focus();
    };
    document.addEventListener('keydown', key, true);
    return () => document.removeEventListener('keydown', key, true);
  }, [menu]);
  return (
    <header id="top">
      <a className="logo go" href="#/today" aria-label="caddis hub, Today"><Mark /><Wordmark /><em>hub</em></a>
      <nav aria-label="Pages">
        {NAV.map((n) => <a key={n.page} href={`#/${n.page}`} aria-current={n.pages.includes(route.page) ? 'page' : undefined}>{n.name}</a>)}
      </nav>
      <div className="r">
        <span className="now" data-testid="read-at">Read at {clockText(model.readAt)}</span>
        <button type="button" className="tb syn" data-testid="sync-now" aria-label={sync.syncing ? 'Syncing' : 'Sync now'} onClick={sync.run} disabled={sync.syncing} aria-busy={sync.syncing}>
          <Icon name="sync" plain /><span>{sync.syncing ? 'Syncing…' : 'Sync now'}</span>
        </button>
        {notices.supported && (
          <button type="button" className="tb ntc" data-testid="notices" aria-label="Notify me when something needs me" aria-pressed={notices.on} onClick={notices.toggle}>
            <Icon name="bell" plain /><span>{notices.on ? 'Notices on' : 'Notify me'}</span>
          </button>
        )}
        {route.page === 'today' && <ViewButton />}
        <button type="button" className="tb fnd" onClick={onSearch} aria-label="Search, Control K"><Icon name="find" plain /><span>Search</span><kbd>Ctrl K</kbd></button>
        <button type="button" className="tb fxb" onClick={() => setMenu(!menu)} aria-haspopup="dialog" aria-expanded={menu} aria-label={`${effects}. Change`}>
          <Icon name="fx" plain /><span>{effects}</span>
        </button>
        <button type="button" className="tb" onClick={onTheme} aria-label="Change light and dark"><Icon name="theme" plain /></button>
      </div>
      {menu && <EffectsMenu onClose={closeMenu} />}
    </header>
  );
}

/** The keys of every page. A page that uses a key itself calls `preventDefault`, and the shell leaves it alone. */
function onKey(e: KeyboardEvent, hub: Hub): boolean {
  const { route, prod, at, selected } = hub;
  const control = (e.target as Element | null)?.closest?.('a, button') ?? null;
  const answers = route.page === 'today' || route.page === 'item';
  const key = e.key.toLowerCase();
  if (key === 'escape') {
    if (prod?.step === 'confirm' || prod?.step === 'refused') hub.cancelProd();
    else if (at !== null) hub.setAt(null);
    else if (route.drawer || route.page === 'item') go('#/today');
    else if (route.page === 'plan') go('#/plans');
    else return false;
  } else if (route.drawer) return false;
  else if (key === 'p') go('#/plans');
  else if (answers && at === null && (key === 'j' || (key === 'arrowdown' && !control))) hub.step(1);
  else if (answers && at === null && (key === 'k' || (key === 'arrowup' && !control))) hub.step(-1);
  else if (answers && (key === '1' || key === '2') && prod?.step !== 'confirm') hub.answer(Number(key) - 1);
  else if (key === 'enter' && route.page === 'today' && selected && prod?.step !== 'confirm' && (!control || control.matches('.it[aria-current=true]'))) go(itemHref(selected.id));
  else return false;
  return true;
}

type Press = { rect: DOMRect; at: number };

/** Runs when the page is really there: it loads on demand, so it can come a moment after the route changed. */
function Unfold({ page, press }: { page: Page; press: { current: Press | null } }): null {
  useLayoutEffect(() => {
    window.scrollTo(0, 0);
    const p = press.current;
    const target = page === 'item' ? '.sheet' : page === 'plan' ? '.split .doc' : null;
    const el = target ? document.querySelector(target) : null;
    if (!el || !p || performance.now() - p.at > PRESS_LIFE_MS) return;
    FX.unfold(p.rect, el, getComputedStyle(el).getPropertyValue(page === 'item' ? '--f-you' : '--f-tests').trim());
  }, [page, press]);
  return null;
}

export function Shell(): JSX.Element {
  const hub = useHub();
  const { route, model, prefs, toast, at } = hub;
  const [choice, setTheme] = useTheme();
  const [search, setSearch] = useState(false);
  const theme = choice === 'light' || (choice === 'system' && window.matchMedia('(prefers-color-scheme: light)').matches) ? 'light' : 'dark';
  const flipTheme = (): void => {
    const next = theme === 'dark' ? 'light' : 'dark';
    setTheme(next);
    savePrefs({ theme: next });
  };
  const press = useRef<Press | null>(null);
  const sync = useSync(hub.refresh);
  const page = route.page;

  useRobot(theme);

  // Before the paint, so the first key counts.
  useLayoutEffect(() => {
    const down = (e: KeyboardEvent): void => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSearch(true);
      } else if (search) {
        if (e.key === 'Escape') setSearch(false);
      } else if (!e.defaultPrevented && !e.ctrlKey && !e.metaKey && !e.altKey && !isTyping(e.target) && onKey(e, hub)) e.preventDefault();
    };
    document.addEventListener('keydown', down);
    return () => document.removeEventListener('keydown', down);
  }, [hub, search]);

  // A page opens in plates from the thing that was pressed.
  useEffect(() => {
    const note = (el: Element | null | undefined): void => {
      if (el) press.current = { rect: el.getBoundingClientRect(), at: performance.now() };
    };
    const click = (e: MouseEvent): void => note((e.target as Element).closest('a, button'));
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Enter') note(document.activeElement?.closest('a, button') ?? document.querySelector('.it[aria-current=true]'));
    };
    document.addEventListener('click', click, true);
    document.addEventListener('keydown', key, true);
    return () => {
      document.removeEventListener('click', click, true);
      document.removeEventListener('keydown', key, true);
    };
  }, []);

  const waiting = model.counts.waiting;
  useEffect(() => {
    document.body.dataset.page = page;
    document.body.classList.toggle('clear', waiting === 0 && model.gaps.length === 0);
    document.body.classList.toggle('past', at !== null);
    document.title = `${waiting > 0 ? `(${waiting}) ` : ''}caddis hub`;
  }, [page, waiting, model.gaps.length, at]);

  const PageView = page === 'today' ? null : PAGES[page];
  return (
    <>
      <a className="skip" href="#main" onClick={(e) => { e.preventDefault(); document.getElementById('main')?.focus(); }}>Skip to content</a>
      <Top sync={sync} onTheme={flipTheme} onSearch={() => setSearch(true)} />
      <main id="main" tabIndex={-1} className={`pg-${page}`}>
        {sync.error && <div className="gaps" role="status" data-testid="sync-error"><Icon name="block" plain /><span>Sync failed: {sync.error} Showing the last data.</span></div>}
        <Outdated />
        <Boundary>
          {PageView ? (
            <Suspense fallback={<p className="place">Loading…</p>}><PageView /><Unfold page={page} press={press} /></Suspense>
          ) : <><Today /><Unfold page={page} press={press} /></>}
        </Boundary>
      </main>
      <nav id="tabs" aria-label="Pages">
        {NAV.map((n) => (
          <a key={n.page} href={`#/${n.page}`} aria-current={n.pages.includes(page) ? 'page' : undefined}><Icon name={n.icon} plain />{n.name}</a>
        ))}
      </nav>
      <StageDrawer />
      {search && (
        <Suspense fallback={null}><Search onClose={() => setSearch(false)} onTheme={flipTheme} /></Suspense>
      )}
      <div id="toast" role="status" aria-live="polite" className={toast ? 'on' : ''}><span>{toast?.text}</span>{toast?.undo && <button type="button" onClick={toast.undo}>Undo</button>}</div>
    </>
  );
}
