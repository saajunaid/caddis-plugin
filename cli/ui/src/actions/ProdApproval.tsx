import { useState } from 'react';
import type { Release } from '../../../src/hub/prod.js';
import { postAction } from '../api';

/** The PROD button: one click checks the run on GitHub, a second click on the facts it found approves it. */
export function ProdApproval({ repo, runId }: { repo: string; runId: number }): JSX.Element {
  const [release, setRelease] = useState<Release | null>(null);
  const [note, setNote] = useState<{ text: string; tone: 'muted' | 'good' | 'bad' } | null>(null);
  const busy = note?.tone === 'muted';
  const commits = release?.commits?.length ? release.commits : [release?.commits ? 'None.' : 'Not known. Open the run and look.'];

  const send = async (confirmed: Release | null): Promise<void> => {
    const run = { repo, run_id: runId };
    setNote({ tone: 'muted', text: confirmed ? 'Approving...' : 'Reading the run from GitHub...' });
    const r = await postAction(confirmed ? { ...run, action: 'approve_prod', head_sha: confirmed.head_sha } : { ...run, action: 'check_prod' });
    setRelease(r.ok && !confirmed ? (r.request as unknown as { release: Release }).release : null);
    setNote(!r.ok ? { tone: 'bad', text: r.reason } : confirmed ? { tone: 'good', text: 'Approved. The release to PROD runs now. This item leaves the list in a minute or two.' } : null);
  };

  return (
    <div className="action-row" data-testid="prod">
      {release && (
        <div className="detail-block recommendation" role="group" aria-label="Confirm the PROD release" data-testid="prod-confirm">
          <strong>Release {repo} to PROD?</strong>
          <span className="mono">
            <a href={`https://github.com/${repo}/actions/runs/${runId}`} target="_blank" rel="noreferrer noopener">Run {runId}</a>, commit {release.head_sha.slice(0, 8)}
          </span>
          {release.facts.map((f) => <span key={f}>{f}</span>)}
          <span className="detail-label">Commits since the last release to PROD</span>
          {commits.map((c) => <span key={c} className="rec-evidence">{c}</span>)}
        </div>
      )}
      <div className="action-buttons">
        {note?.tone !== 'good' && (
          <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void send(release)} data-testid={release ? 'prod-yes' : 'prod-approve'}>
            {release ? 'Yes, release to PROD' : 'Approve'}
          </button>
        )}
        {/* The focus goes to Cancel, so a second Enter never releases. */}
        {release && <button type="button" className="btn" autoFocus disabled={busy} onClick={() => setRelease(null)}>Cancel</button>}
      </div>
      {note && <span className={`request-status tone-${note.tone}`} role="status" data-testid="prod-note">{note.text}</span>}
    </div>
  );
}
