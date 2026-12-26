/**
 * The written guides, `<repo>/docs/guide/*.md`, of the owner's repos, read at the time of the request.
 * They are private and never shipped with the package. A link, a large file or a file outside the folder is left out.
 */
import { lstatSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { repoKey } from './config.js';

export const MAX_GUIDE_BYTES = 256 * 1024;
export const MAX_GUIDES = 60;
const NAME = /^[\w.-]{1,80}\.md$/;
const FOLDER = path.join('docs', 'guide');

export interface GuideFile {
  repo: string;
  name: string;
  title: string;
}

function read(repo: string, name: string): { title: string; text: string } | null {
  if (!NAME.test(name) || name.toLowerCase() === 'readme.md') return null;
  try {
    const inRepo = path.join(FOLDER, name);
    const file = path.join(repo, inRepo);
    const st = lstatSync(file);
    if (!st.isFile() || st.nlink > 1 || st.size > MAX_GUIDE_BYTES) return null;
    if (repoKey(realpathSync.native(file)) !== repoKey(path.join(realpathSync.native(repo), inRepo))) return null;
    const text = readFileSync(file, 'utf8');
    // A line in a code block is no heading.
    const title = /^# +(.*\S)/m.exec(text.replace(/^```[\s\S]*?^```/gm, ''))?.[1];
    return { title: title ?? name, text };
  } catch {
    return null;
  }
}

export function listGuides(repos: string[]): GuideFile[] {
  return repos.flatMap((repo) => {
    let names: string[];
    try {
      names = readdirSync(path.join(repo, FOLDER)).sort();
    } catch {
      return [];
    }
    const out: GuideFile[] = [];
    for (const name of names) {
      const guide = out.length < MAX_GUIDES ? read(repo, name) : null;
      if (guide) out.push({ repo, name, title: guide.title });
    }
    return out;
  });
}

/** null for a repo that is not in the list, and for all that is no guide of it. */
export const readGuide = (repos: string[], repo: string, name: string): { title: string; text: string } | null =>
  repos.includes(repo) ? read(repo, name) : null;
