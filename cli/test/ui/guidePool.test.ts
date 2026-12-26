import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { guideStatus, runtimesOf } from '../../ui/src/guide/model';
import { guideDocs } from '../../ui/src/next/learn/guides';

// H5 gate (G9): the page counts equal the counts of the real pool. This runs the real script, as the hub does.
const script = fileURLToPath(new URL('../../../scripts/build_reference.py', import.meta.url));

// The published mirror has no scripts/ folder: the gate then runs only in the source repo.
const inSource = existsSync(script);

function realGuide(): unknown {
  if (!inSource) return undefined;
  for (const py of ['python3', 'python']) {
    const r = spawnSync(py, [script, '--json'], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, timeout: 120_000 });
    if (r.status === 0 && r.stdout) return JSON.parse(r.stdout);
  }
  return undefined;
}

const guide = realGuide();
// In CI a missing guide is a failure, never a skip.
const inCi = Boolean(process.env.CI);

describe.skipIf(!inSource || (guide === undefined && !inCi))('guide counts equal the pool (real build_reference.py --json)', () => {
  it('the guide could be produced', () => {
    expect(guide, 'python build_reference.py --json produced no guide').toBeDefined();
  });

  it('the lists equal the reported counts', () => {
    const status = guideStatus(guide);
    expect(status.kind).toBe('ok');
    if (status.kind !== 'ok') return;
    const g = status.guide;
    expect(g.commands.length).toBe(g.counts!.commands);
    expect(g.agents.length).toBe(g.counts!.agents);
    expect(g.skills.length).toBe(g.counts!.skills);
    expect(g.hooks.length).toBe(g.counts!.hooks);
    expect(g.commands.length).toBeGreaterThan(0);
    expect(g.skills.filter((s) => s.core)).toHaveLength(g.counts!.core!);
    expect(runtimesOf(g).length).toBeGreaterThan(0);
  });

  it('the guides of Learn have one entry for each', () => {
    const status = guideStatus(guide);
    if (status.kind !== 'ok') throw new Error('guide not ok');
    const counts = status.guide.counts!;
    const docs = guideDocs(guide);
    const entries = (id: string): number => docs.find((d) => d.id === id)!.parts.reduce((n, p) => n + p.entries.length, 0);
    expect(entries('commands')).toBe(counts.commands);
    expect(entries('agents')).toBe(counts.agents);
    expect(entries('skills')).toBe(counts.skills);
    expect(entries('hooks')).toBe(counts.hooks);
    expect(entries('runtimes')).toBe(runtimesOf(status.guide).length);
  });
});
