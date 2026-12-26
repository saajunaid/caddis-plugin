/** The written guides of the owner's repos (hub/guideDocs.ts). The hub reads them when the page asks. */
import { useCallback, useEffect, useState } from 'react';
import { getGuides } from '../../api';

export interface Written {
  /** `doc:<repo label>:<file name without .md>` */
  id: string;
  repo: string;
  label: string;
  name: string;
  title: string;
}

export const learnHref = (id: string): string => `#/learn/${encodeURIComponent(id).replaceAll('%3A', ':')}`;

/** Two repos can have folders with one name: the second gets a number. */
export function labelled(files: { repo: string; name: string; title: string }[]): Written[] {
  const labels = new Map<string, string>();
  return files.map((f) => {
    let label = labels.get(f.repo);
    if (!label) {
      const base = f.repo.split(/[\\/]/).filter(Boolean).pop() ?? f.repo;
      const same = [...labels.values()].filter((l) => l.split('~')[0] === base).length;
      labels.set(f.repo, (label = same ? `${base}~${same + 1}` : base));
    }
    return { ...f, label, id: `doc:${label}:${f.name.slice(0, -3)}` };
  });
}

/** Where a link of a guide goes: a web address, another guide of the same repo, or nowhere. */
export const guideLink = (from: Written, all: Written[]) => (to: string): string | null => {
  if (/^https?:\/\//i.test(to)) return to;
  const name = to.replace(/#.*$/, '').replace(/^\.\//, '');
  const other = all.find((g) => g.repo === from.repo && g.name === name);
  return other ? learnHref(other.id) : null;
};

export function useWritten(): { list: Written[] | null; failed: boolean; retry: () => void } {
  const [found, setFound] = useState<{ list: Written[] | null; failed: boolean }>({ list: null, failed: false });
  const [tries, setTries] = useState(0);
  useEffect(() => {
    let live = true;
    setFound({ list: null, failed: false });
    getGuides().then(
      (r) => live && setFound({ list: labelled(r.guides), failed: false }),
      () => live && setFound({ list: [], failed: true }),
    );
    return () => {
      live = false;
    };
  }, [tries]);
  const retry = useCallback(() => setTries((n) => n + 1), []);
  return { ...found, retry };
}
