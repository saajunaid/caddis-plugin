import { Component, type ReactNode } from 'react';
import { SUPPORTED_SCHEMA } from '../types';
import type { HubStateResult } from '../useHubState';
import { Mark, Wordmark } from './brand/Brand';
import { useHub } from './hub';
import { Icon } from './icons';
import { ageText, clockText, isToday } from './text';

/** The page with no data: it loads, the login is over, or the hub does not answer. */
export function NoData({ error, loading, refresh }: HubStateResult): JSX.Element {
  const signedOut = error === 'unauthorized' || error === 'restarted';
  if (loading && !signedOut) {
    return (
      <>
        <header id="top"><span className="logo"><Mark /><Wordmark /><em>hub</em></span></header>
        <main id="main" className="pg-today" aria-busy="true" aria-label="Loading">
          <div className="skel h" />
          <div className="skel o" />
          <div className="skel p" />
        </main>
      </>
    );
  }
  return (
    <main id="main">
      <div className="state" role="status">
        <Mark />
        <div>
          <h1>{signedOut ? 'You are signed out' : 'The hub does not answer'}</h1>
          <p>
            {error === 'restarted' && 'The hub was restarted, so this address is old. '}
            {signedOut ? 'Run ' : 'It is stopped, or it starts now. Run '}
            <code>caddis hub open</code>
            {signedOut ? ' to sign in.' : ', then open the page again.'}
          </p>
          {!signedOut && <button type="button" className="b p" onClick={refresh}>Try again</button>}
        </div>
      </div>
    </main>
  );
}

/** A crash in what it holds gives a short message, not an empty page. A new address tries again. */
export class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  override state = { failed: false };
  static getDerivedStateFromError = (): { failed: boolean } => ({ failed: true });
  private reset = (): void => (this.state.failed ? this.setState({ failed: false }) : undefined);

  override componentDidMount(): void {
    window.addEventListener('hashchange', this.reset);
  }

  override componentWillUnmount(): void {
    window.removeEventListener('hashchange', this.reset);
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children;
    return (
      <div className="state" role="alert">
        <Mark />
        <div>
          <h1>This page stopped with an error</h1>
          <p>
            <button type="button" className="b p" onClick={() => window.location.reload()}>Load again</button>{' '}
            <a className="lk" href="#/today">Go to Today</a>
          </p>
        </div>
      </div>
    );
  }
}

/** The data is from a newer caddis than this hub: the page can miss things. */
export function Outdated(): JSX.Element | null {
  const { state } = useHub();
  if (state.schema <= SUPPORTED_SCHEMA && !state.update_needed) return null;
  return (
    <div className="gaps" role="status" data-testid="outdated">
      <Icon name="block" plain />
      <span><b>This hub is older than its data.</b> Update the hub: <code>npm i -g @caddis/cli@latest</code></span>
    </div>
  );
}

/** One line when the numbers can be old or not complete, with the reasons behind it. */
export function Gaps(): JSX.Element | null {
  const { model, offline, refresh, now } = useHub();
  const time = (iso: string | null): string => (iso === null ? 'never' : isToday(iso, now) ? clockText(iso) : ageText(iso, now, true));
  if (offline) {
    return (
      <div className="gaps" role="status">
        <Icon name="block" plain />
        <span><b>The hub does not answer.</b> This is what it knew at {clockText(model.readAt)}.</span>
        <button type="button" className="tb" onClick={refresh}>Try again</button>
      </div>
    );
  }
  const [first] = model.gaps;
  if (!first) return null;
  const more = model.gaps.length - 1;
  return (
    <div className="gaps" role="status">
      <Icon name="block" plain />
      <details>
        <summary>Not everything could be read: {first.what}{more > 0 ? ` and ${more} more` : ''}</summary>
        <ul>
          {model.gaps.map((g) => (
            <li key={g.what + g.why}><b>{g.what}.</b> {g.why}{g.since !== null ? `. Last good read: ${time(g.since)}` : ''}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}
