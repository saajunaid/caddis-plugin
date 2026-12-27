/** The icons of the hub: 16 x 16, one stroke style, in the colour of the text. */
const line = (d: string, width = 1.5): JSX.Element => (
  <path d={d} fill="none" stroke="currentColor" strokeWidth={width} strokeLinecap="round" strokeLinejoin="round" />
);
const ring = (r: number, width: number, dash?: string): JSX.Element => (
  <circle cx="8" cy="8" r={r} fill="none" stroke="currentColor" strokeWidth={width} strokeDasharray={dash} strokeLinecap="round" />
);
const dot = (cx: number, cy: number): JSX.Element => <circle cx={cx} cy={cy} r="1.9" fill="none" stroke="currentColor" strokeWidth="1.7" />;
const solid = (d: string): JSX.Element => <path d={d} fill="currentColor" />;

const ICONS = {
  done: line('M3 8.5l3.4 3.5L13 4.5', 2.4),
  run: <>{ring(6, 2.2, '25 13')}{solid('M6.6 5.6v4.8L10.6 8z')}</>,
  review: <>{dot(4, 3.6)}{dot(4, 12.4)}{dot(12, 12.4)}{line('M4 5.5v5M8 3.6h2.5A1.5 1.5 0 0 1 12 5.1v5.4', 1.7)}</>,
  you: solid('M8 1.2 14.8 8 8 14.8 1.2 8z'),
  block: <>{ring(6, 2.2)}{line('M4.8 8h6.4', 2.4)}</>,
  todo: ring(5.8, 1.8, '3 2.6'),
  inbox: line('M2 9.5h3.4l1 2h3.2l1-2H14M2 9.5 4 3h8l2 6.5V13H2z'),
  plan: line('M3 4h10M3 8h7M3 12h4', 1.8),
  note: line('M3 2.5h10v7.5L9.5 13.5H3zM9.5 13.5V10H13'),
  learn: line('M8 4C6.5 2.8 4 2.7 2 3v9.5c2-.3 4.5-.2 6 1 1.5-1.2 4-1.3 6-1V3c-2-.3-4.5-.2-6 1zm0 0v9.5'),
  play: solid('M4 2.5v11l9-5.5z'),
  pause: solid('M4 3h3v10H4zM9 3h3v10H9z'),
  theme: <>{ring(5.5, 1.6)}{solid('M8 2.5a5.5 5.5 0 0 1 0 11z')}</>,
  find: <><circle cx="7" cy="7" r="4.3" fill="none" stroke="currentColor" strokeWidth="1.7" />{line('M10.4 10.4 14 14', 1.7)}</>,
  next: line('M6 3l5 5-5 5', 2),
  prev: line('M10 3L5 8l5 5', 2),
  close: line('M3.5 3.5l9 9M12.5 3.5l-9 9', 2),
  db: <><ellipse cx="8" cy="3.8" rx="5" ry="2" fill="none" stroke="currentColor" strokeWidth="1.5" />{line('M3 3.8v8.4c0 1.1 2.2 2 5 2s5-.9 5-2V3.8M3 8c0 1.1 2.2 2 5 2s5-.9 5-2')}</>,
  fx: line('M2.5 3h5L6 7.5H2.5zM10 3h3.5v5.5H8.5zM2.5 10h4.5l1.5 3h-6zM11 11h2.5v2H12z', 1.3),
  board: line('M2.5 3h3v10h-3zM6.8 3h3v6h-3zM11 3h2.8v8H11z', 1.4),
  sync: line('M13 7a5 5 0 0 0-9-2M3 9a5 5 0 0 0 9 2M4 1.8V5h3.2M12 14.2V11H8.8', 1.6),
  bell: line('M4 11V7a4 4 0 0 1 8 0v4l1.2 1.5H2.8zM6.6 14.3h2.8', 1.5),
  depth: line('M2 13h12M4 10h8M5.5 7h5M6.5 4.5h3', 1.6),
};
export type IconName = keyof typeof ICONS;

/** `plain`: no status colour of its own. */
export function Icon({ name, plain = false }: { name: IconName; plain?: boolean }): JSX.Element {
  return (
    <svg className={plain ? 'i' : `i t-${name}`} viewBox="0 0 16 16" aria-hidden="true">
      {ICONS[name]}
    </svg>
  );
}
