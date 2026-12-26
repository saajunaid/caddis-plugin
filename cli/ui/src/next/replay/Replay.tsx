/**
 * The time line of today with Replay, and "Since you last looked". The time line shows the real times of the pull
 * requests only: opened, tests green, reviewed, merged. A time that the hub does not know gives no mark.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { FX } from '../fx/fx.js';
import { useHub } from '../hub';
import { Icon } from '../icons';
import type { HubModel, PrView, Status } from '../model';
import { go, outside } from '../route';
import { clockText, dayText, isToday, plural } from '../text';
import { changesSince, summary, type Change } from './changes';

export interface Mark {
  at: number;
  kind: 'opened' | 'testsGreen' | 'reviewed' | 'merged';
  pr: PrView;
}

const WORDS: Record<Mark['kind'], string> = { opened: 'opened', testsGreen: 'tests green', reviewed: 'reviewed', merged: 'merged' };
const HOUR_MS = 3_600_000;
const STEP_MS = 430;
const SLOW_STEP_MS = 900;
/** The end of the range input counts as now. */
const NOW_EDGE_MS = 60_000;

export function marksToday(model: HubModel, now: number): Mark[] {
  return model.prs
    .flatMap((pr) =>
      (Object.keys(WORDS) as Mark['kind'][]).flatMap((kind): Mark[] => {
        const iso = pr.times[kind];
        const at = iso && isToday(iso, now) ? Date.parse(iso) : NaN;
        return at <= now ? [{ at, kind, pr }] : [];
      }),
    )
    .sort((a, b) => a.at - b.at);
}

const hourStart = (ms: number): number => new Date(ms).setMinutes(0, 0, 0);

/** The moments that Replay shows: the start, each real event once, and now. Quiet hours pass at once. */
export const replaySteps = (marks: Mark[], now: number): number[] =>
  marks.length === 0 ? [] : [...new Set([hourStart(marks[0]!.at), ...marks.map((m) => m.at), now])];

const ASK = 'caddis-replay';
let asked = false;
/** Start Replay from another page or from the search. */
export function startReplay(): void {
  asked = true;
  go('#/today');
  window.dispatchEvent(new Event(ASK));
}

function markShape(m: Mark, x: string): JSX.Element {
  const title = <title>{`#${m.pr.number} ${WORDS[m.kind]} ${clockText(new Date(m.at).toISOString())}`}</title>;
  const key = `${m.pr.id}:${m.kind}`;
  if (m.kind === 'merged') return <circle key={key} className="ev" data-kind={m.kind} cx={x} cy="19" r="5" fill="var(--f-done)">{title}</circle>;
  if (m.kind === 'opened') return <line key={key} className="ev" data-kind={m.kind} x1={x} x2={x} y1="13" y2="25" stroke="var(--review)" strokeWidth="2">{title}</line>;
  const tests = m.kind === 'testsGreen';
  return <circle key={key} className="ev" data-kind={m.kind} cx={x} cy={tests ? 10 : 28} r="2.5" fill={tests ? 'var(--tests)' : 'var(--review)'}>{title}</circle>;
}

/** The words under the time line: the moment that is shown. */
function Moment({ marks, onNow }: { marks: Mark[]; onNow: () => void }): JSX.Element {
  const { at, now } = useHub();
  if (at !== null) {
    const last = marks.filter((m) => m.at <= at).at(-1);
    return (
      <p className="evt">
        <b>{clockText(new Date(at).toISOString())}</b>, not now. <button type="button" className="lk" onClick={onNow}>Back to now</button>
        <br />
        {last ? `#${last.pr.number} ${WORDS[last.kind]}` : 'Before the first event of the day'}. Your answers wait until then.
      </p>
    );
  }
  const merged = marks.filter((m) => m.kind === 'merged');
  const last = merged.at(-1);
  return (
    <p className="evt">
      <b>{clockText(new Date(now).toISOString())}, now.</b> {plural(merged.length, 'pull request')} merged today.
      {last && <><br />The last one was #{last.pr.number} at {clockText(last.pr.times.merged)}.</>}
    </p>
  );
}

export function TimeLine(): JSX.Element {
  const { model, at, setAt, now, seenAt, prefs } = useHub();
  const [playing, setPlaying] = useState(false);
  const marks = useMemo(() => marksToday(model, now), [model, now]);
  const steps = replaySteps(marks, now);
  const latest = useRef({ steps, at, slow: false });
  latest.current = { steps, at, slow: prefs.effects === 'off' || FX.reduced() };
  const end = (): void => {
    setPlaying(false);
    setAt(null);
  };

  // The past goes away with the time line: the other pages show now.
  useEffect(() => () => setAt(null), [setAt]);
  useEffect(() => {
    const play = (): void => {
      asked = false;
      setPlaying(true);
    };
    if (asked) play();
    window.addEventListener(ASK, play);
    return () => window.removeEventListener(ASK, play);
  }, []);

  useEffect(() => {
    if (!playing) return;
    const { steps: all, at: from, slow } = latest.current;
    if (all.length === 0) return setPlaying(false);
    let k = from === null ? 0 : Math.max(0, all.findIndex((x) => x >= from));
    setAt(all[k]!);
    const timer = window.setInterval(() => {
      k += 1;
      if (k < all.length - 1) return setAt(all[k]!);
      setPlaying(false);
      setAt(null);
    }, slow ? SLOW_STEP_MS : STEP_MS);
    // A click or a key ends it. The controls of the time line say for themselves what they do.
    const stop = (e: Event): void => {
      if ((e.target as Element).closest?.('.time')) return;
      setPlaying(false);
      setAt(null);
    };
    // After the click or the key that started it.
    const later = window.setTimeout(() => {
      document.addEventListener('click', stop, true);
      document.addEventListener('keydown', stop, true);
    }, 0);
    return () => {
      window.clearInterval(timer);
      window.clearTimeout(later);
      document.removeEventListener('click', stop, true);
      document.removeEventListener('keydown', stop, true);
    };
  }, [playing, setAt]);

  const start = steps[0] ?? hourStart(now);
  const span = Math.max(1, now - start);
  const percent = (ms: number): number => Math.min(100, Math.max(0, ((ms - start) / span) * 100));
  const every = Math.max(1, Math.ceil(span / HOUR_MS / 6));
  const hours: number[] = [];
  for (let h = hourStart(start); h <= now; h += every * HOUR_MS) if (h >= start) hours.push(h);
  const seen = seenAt ? Date.parse(seenAt) : null;

  return (
    <section className="time" aria-label="Replay today">
      <button
        type="button"
        className="b play"
        disabled={marks.length === 0}
        onClick={() => {
          // Pause keeps the moment that is shown, and the next press goes on from there.
          if (playing) return setPlaying(false);
          setPlaying(true);
          if (window.innerWidth < 761) document.querySelector('.pipe')?.scrollIntoView?.({ block: 'center' });
        }}
      >
        <Icon name={playing ? 'pause' : 'play'} plain />
        <span>{playing ? 'Pause' : 'Replay today'}</span>
      </button>
      {marks.length === 0 ? (
        <p className="q">No pull request has a time from today yet.</p>
      ) : (
        <div className="track">
          {/* Near the right end the words stand left of the line, so that the page does not cut them. */}
          {seen !== null && (
            <div className={percent(seen) > 70 ? 'seen end' : 'seen'} style={{ left: `${percent(seen)}%` }}>
              <span>since you looked, {sinceText(seenAt!, now)}</span>
            </div>
          )}
          <svg aria-hidden="true">
            <line x1="0" x2="100%" y1="19" y2="19" stroke="var(--edge)" strokeWidth="2" />
            {marks.map((m) => markShape(m, `${percent(m.at)}%`))}
            {hours.map((h) => (
              <text key={h} className="tk" x={`${percent(h)}%`} y="44" textAnchor="middle">{clockText(new Date(h).toISOString())}</text>
            ))}
          </svg>
          <input
            type="range"
            aria-label="Time of day"
            aria-valuetext={at === null ? 'now' : clockText(new Date(at).toISOString())}
            min={start}
            max={now}
            step="any"
            value={at ?? now}
            onChange={(e) => {
              const to = Number(e.target.value);
              setPlaying(false);
              FX.finish();
              // The edge is small beside the day, also when the day is less than a minute old.
              setAt(to >= now - Math.min(NOW_EDGE_MS, span * 0.05) ? null : Math.round(to));
            }}
            onKeyDown={(e) => {
              if (e.key === 'Escape') end();
            }}
          />
          <div className="hand" style={{ left: `${percent(at ?? now)}%` }} />
        </div>
      )}
      <Moment marks={marks} onNow={end} />
    </section>
  );
}

// ---- since you last looked ----

/** "12:01" today, else "23 October, 12:01". */
export const sinceText = (iso: string, now: number): string => (isToday(iso, now) ? clockText(iso) : `${dayText(iso)}, ${clockText(iso)}`);

export function useChanges(): Change[] {
  const { model, seenAt, seenBase } = useHub();
  return useMemo(() => (seenAt ? changesSince(seenBase, model, seenAt) : []), [model, seenAt, seenBase]);
}

/** The steps of one plan that changed since the last visit, by step key. */
export function useChangedSteps(planId: string): Map<string, { from: Status; to: Status }> {
  const changes = useChanges();
  return new Map(changes.flatMap((c) => (c.step?.plan === planId ? [[c.step.key, c.step] as const] : [])));
}

/** The line at the right of the headline. Nothing on the first visit, and nothing when nothing changed. */
export function SinceLine(): JSX.Element | null {
  const { seenAt, now } = useHub();
  const changes = useChanges();
  if (!seenAt || changes.length === 0) return null;
  return (
    <a className="since" href="#/changes">
      <i className="nw" />
      <span>Since {sinceText(seenAt, now)}: <b>{summary(changes)}</b></span>
    </a>
  );
}

/** The list in the drawer `#/changes`. */
export function Changes(): JSX.Element {
  const { seenAt, now } = useHub();
  const changes = useChanges();
  if (!seenAt) return <p className="q">This is your first visit on this device, so there is nothing to compare with.</p>;
  if (changes.length === 0) return <p className="q">Nothing changed since {sinceText(seenAt, now)}.</p>;
  return (
    <>
      <p className="q">Since {sinceText(seenAt, now)}.</p>
      <ul>
        {changes.map((c) => (
          <li key={c.id}>
            <a className="row" href={c.href} {...outside(c.href)}>
              <Icon name={c.tone} />
              <span>
                <b>{c.title}</b>
                <small>{c.label}{c.at ? `, ${sinceText(c.at, now)}` : ''}</small>
                <small className="mv">
                  {c.from === null ? <span>New: </span> : <><s>{c.from}</s> </>}
                  <span className={`t-${c.tone}`}>{c.to}</span>
                </small>
              </span>
            </a>
          </li>
        ))}
      </ul>
    </>
  );
}
