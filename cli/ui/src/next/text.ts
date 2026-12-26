/** Words, dates and ages. The clock is always an argument, so tests are exact. */
const MONTHS = 'January February March April May June July August September October November December'.split(' ');
const DAY_MS = 86_400_000;

const parse = (iso: string): Date | null => {
  // A plain date is a local day, not midnight UTC.
  const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(iso) ? `${iso}T00:00:00` : iso);
  return Number.isNaN(d.getTime()) ? null : d;
};
const dayStart = (d: Date): number => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

export const plural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

/** "24 October" */
export function dayText(iso: string | null): string {
  const d = iso ? parse(iso) : null;
  return d ? `${d.getDate()} ${MONTHS[d.getMonth()]}` : 'not known';
}

/** "14:05", local time. */
export function clockText(iso: string | null): string {
  const d = iso ? parse(iso) : null;
  return d ? `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}` : 'not known';
}

/** "today", "1 day", "3 days". With `ago`: "3 days ago". Empty when the time is not known. */
export function ageText(iso: string | null, now: number, ago = false): string {
  const d = iso ? parse(iso) : null;
  if (!d) return '';
  const days = Math.round((dayStart(new Date(now)) - dayStart(d)) / DAY_MS);
  return days < 1 ? 'today' : plural(days, 'day') + (ago ? ' ago' : '');
}

export const isToday = (iso: string | null, now: number): boolean => {
  const d = iso ? parse(iso) : null;
  return d !== null && dayStart(d) === dayStart(new Date(now));
};

/** "feat(basket): save the basket (#214)" gives "Save the basket": the title a person would say. */
export function plainTitle(title: string): string {
  const t = title
    .replace(/^[a-z]+(\([^)]*\))?!?:\s+/, '')
    .replace(/\s*\(#\d+\)\s*$/, '')
    .replace(/\s+\((pending|done|not started|in progress)\)$/i, '')
    .replaceAll('`', '')
    .trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** The short name of a repo, for lists: "acme/shop" gives "shop". */
export const repoName = (repo: string): string => repo.split('/').pop() ?? repo;
