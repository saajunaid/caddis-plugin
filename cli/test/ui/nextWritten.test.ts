// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Hub } from '../../ui/src/next/hub';
import LearnPage from '../../ui/src/next/learn/LearnPage';
import { guideLink, labelled } from '../../ui/src/next/learn/written';
import { parsePhase } from '../../ui/src/next/plans/phaseDoc';
import { parseRoute } from '../../ui/src/next/route';
import type { Json } from './nextSample';

const api = vi.hoisted(() => ({ getGuides: vi.fn(), getGuide: vi.fn() }));
vi.mock('../../ui/src/api', async (real) => ({ ...(await real<object>()), ...api }));
let hub: Hub;
vi.mock('../../ui/src/next/hub', () => ({ useHub: () => hub }));

const guide = (JSON.parse(readFileSync(resolve(dirname(fileURLToPath(import.meta.url)), '../fixtures/hub-state/guide.json'), 'utf8')) as Json).guide;
const open = (hash: string): void => {
  hub = { state: { guide }, route: parseRoute(hash) } as unknown as Hub;
  window.location.hash = hash;
  render(createElement(LearnPage));
};
const files = [
  { repo: '/x/shop', name: 'setup.md', title: 'Set up the shop' },
  { repo: '/x/shop', name: 'sell.md', title: 'Sell' },
];
const TEXT = [
  '---', 'id: setup', '---', '# Set up the shop', '', '**Note:** read [Sell](sell.md#price) and [the site](https://example.com/a).',
  'Not [this](../other.md) or [that](javascript:alert(1)). <img src=x onerror=alert(1)>', '', '## Parts', '',
  '| Part | Command |', '| --- | --- |', '| Till | `a \\| b` |', '', '1. First', '   - inside', '', '> Take care.', '', '```mermaid', 'graph TD', '```',
].join('\n');

beforeEach(() => {
  Object.defineProperty(window, 'innerWidth', { value: 1200, configurable: true });
  api.getGuides.mockReset().mockResolvedValue({ guides: files });
  api.getGuide.mockReset().mockResolvedValue({ title: 'Set up the shop', text: TEXT });
});
afterEach(cleanup);

describe('the markdown of a written guide', () => {
  it('reads headings, tables, numbered and nested lists, quotes and code, without the front matter', () => {
    const doc = parsePhase(TEXT, true);
    expect(doc.blocks.map((b) => b.kind)).toEqual(['head', 'p', 'head', 'table', 'list', 'quote', 'code']);
    expect(doc.facts).toEqual({});
    expect(doc.blocks[3]).toMatchObject({ rows: [['Part', 'Command'], ['Till', '`a | b`']] });
    expect(doc.blocks[4]).toMatchObject({ items: [{ text: 'First', mark: '1.' }, { text: 'inside', depth: 1 }] });
  });

  it('links only a guide of the list and a web address', () => {
    const [setup] = labelled(files);
    const link = guideLink(setup!, labelled(files));
    expect(link('sell.md#price')).toBe('#/learn/doc:shop:sell');
    expect(link('./sell.md')).toBe('#/learn/doc:shop:sell');
    expect(link('https://example.com')).toBe('https://example.com');
    for (const to of ['../sell.md', 'gone.md', '#part', 'javascript:alert(1)', 'file:///c:/x']) expect(link(to), to).toBeNull();
  });

  it('gives two repos with one folder name two labels', () => {
    expect(labelled([files[0]!, { ...files[0]!, repo: '/y/shop' }]).map((g) => g.id)).toEqual(['doc:shop:setup', 'doc:shop~2:setup']);
  });
});

describe('Learn with written guides', () => {
  it('lists them in a group of their own, and J goes on into it', async () => {
    open('#/learn/map');
    expect(await screen.findByText('Written guides')).toBeTruthy();
    expect(screen.getByRole('link', { name: /Set up the shop/ }).getAttribute('href')).toBe('#/learn/doc:shop:setup');
    expect(api.getGuide).not.toHaveBeenCalled();
    // The list is on the page a moment before the key works on it, so a slow machine needs a second press.
    await waitFor(() => {
      fireEvent.keyDown(document.body, { key: 'j' });
      expect(window.location.hash).toBe('#/learn/doc:shop:setup');
    });
  });

  it('shows the text of the opened guide, with safe links only', async () => {
    open('#/learn/doc:shop:setup');
    const sheet = await screen.findByTestId('written');
    await within(sheet).findByRole('table');
    expect(api.getGuide).toHaveBeenCalledWith('/x/shop', 'setup.md');
    expect(within(sheet).getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect([...sheet.querySelectorAll('.guide a')].map((a) => a.getAttribute('href'))).toEqual(['#/learn/doc:shop:sell', 'https://example.com/a']);
    expect(sheet.querySelector('img')).toBeNull();
    expect(sheet.textContent).toContain('<img src=x onerror=alert(1)>');
    expect(within(sheet).getByRole('button', { name: 'Parts' })).toBeTruthy();
  });

  it('says that a text could not be read, and reads it again', async () => {
    api.getGuide.mockRejectedValueOnce(new Error('no'));
    open('#/learn/doc:shop:setup');
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('table')).toBeTruthy();
  });

  it('says so when the file has no text', async () => {
    api.getGuide.mockResolvedValue({ title: 'Set up the shop', text: '# Set up the shop\n' });
    open('#/learn/doc:shop:setup');
    expect(await screen.findByText('This guide has no text.')).toBeTruthy();
  });

  it('shows only the guides of caddis, and no error, when the list cannot be read', async () => {
    api.getGuides.mockRejectedValue(new Error('no'));
    open('#/learn');
    await vi.waitFor(() => expect(api.getGuides).toHaveBeenCalled());
    expect(screen.queryByText('Written guides')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(document.querySelector('.side h2')?.textContent).toBe('Learn 8 guides');
  });
});

describe('the field "Owner decision" of a plan step', () => {
  it('is shown like the other fields, also without bold marks', () => {
    for (const line of ['Owner decision: keep it.', '**Owner decision**: keep it.', '- **Owner decision 11 Dec:** keep it.']) {
      const blocks = parsePhase(`Text.\n${line.replace(/^- /, '')}`).blocks;
      expect(blocks[1], line).toMatchObject({ kind: 'p', label: expect.stringMatching(/^Owner decision/), text: 'keep it.' });
    }
  });
});
