/** The addresses that the roadmap view of the export links to. */
export type RepoTab = 'flow' | 'roadmap' | 'sessions';

/** The id the hub uses for a repo: `repo_id`, else its path. One definition for every page. */
export const repoId = (r: { repo_id?: string; path: string }): string => r.repo_id ?? r.path;

export const repoHref = (id: string): string => `#/repo/${encodeURIComponent(id)}`;

/** `#/repo/<id>/<tab>` and `#/repo/<id>/roadmap/<slug>` (R47). Flow is the plain repo link. */
export function repoTabHref(id: string, tab: RepoTab, roadmap?: string | null): string {
  if (tab === 'flow') return repoHref(id);
  return `${repoHref(id)}/${tab}${tab === 'roadmap' && roadmap ? `/${encodeURIComponent(roadmap)}` : ''}`;
}
