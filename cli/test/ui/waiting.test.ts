import { describe, expect, it } from 'vitest';
import { deriveInbox } from '../../ui/src/inbox/derive';
import { itemHref } from '../../ui/src/next/href';
import { buildModel } from '../../ui/src/next/model';
import { createWaitingReader } from '../../ui/src/next/waiting';
import type { HubState } from '../../ui/src/types';
import { SAMPLE_NOW, sampleState } from './nextSample';

const now = Date.parse(SAMPLE_NOW);

describe('createWaitingReader', () => {
  it('matches buildModel waiting ids, omits hidden items older than 14 days, and links each to #/item/', () => {
    const state = sampleState() as HubState;
    const expected = buildModel(state, deriveInbox(state, now).items, now).waiting;
    const lines = createWaitingReader()(state, new Set(), now);

    expect(lines.length).toBeGreaterThan(0);
    expect(lines.map((l) => l.id)).toEqual(expected.map((w) => w.id));
    expect(lines).toEqual(
      expected.map((w) => ({
        id: w.id,
        kind: w.kind,
        label: w.label,
        title: w.title,
        repo: w.repo,
        href: itemHref(w.id),
      })),
    );
    for (const line of lines) expect(line.href.startsWith('#/item/')).toBe(true);

    const oldState = sampleState((s) => {
      s.inbox.items[1].since = '2026-09-01T00:00:00Z';
    }) as HubState;
    const oldItem = buildModel(oldState, deriveInbox(oldState, now).items, now).older.find(
      (w) => w.id === 'question:acme/shop:catalog-q1',
    )!;
    const withHidden = createWaitingReader()(oldState, new Set([oldItem.mark]), now);
    expect(withHidden.map((l) => l.id)).not.toContain(oldItem.id);
  });

  it('freezes open items across a failing source and caps the list at 50', () => {
    const read = createWaitingReader();
    const first = read(sampleState() as HubState, new Set(), now);
    expect(first.map((l) => l.id)).toContain('waiting:demo-session-api');

    const down = sampleState((s) => {
      s.sessions = [];
      s.sources.agents = { ok: false, last_ok_at: SAMPLE_NOW, last_error: 'timeout', stale: true };
    }) as HubState;
    expect(read(down, new Set(), now).map((l) => l.id)).toContain('waiting:demo-session-api');

    const recovered = sampleState((s) => {
      s.sessions = [];
    }) as HubState;
    expect(read(recovered, new Set(), now).map((l) => l.id)).not.toContain('waiting:demo-session-api');

    const many = sampleState((s) => {
      for (let i = 0; i < 60; i++) {
        s.inbox.items.push({
          id: `question:acme/shop:extra-${i}`,
          kind: 'question',
          repo: 'acme/shop',
          title: `Question ${i}?`,
          why: 'Needs an answer.',
          recommendation: null,
          answers: ['Yes', 'No'],
          url: null,
          since: SAMPLE_NOW,
          run_id: null,
        });
      }
    }) as HubState;
    const capped = createWaitingReader()(many, new Set(), now);
    expect(capped).toHaveLength(50);
    for (const line of capped) expect(line.href.startsWith('#/item/')).toBe(true);
  });
});
