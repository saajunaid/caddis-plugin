import { describe, expect, it } from 'vitest';
import { ApiError } from '../../ui/src/api';
import { failureOf } from '../../ui/src/useHubState';

describe('failureOf (why the page has no new data)', () => {
  it('a 403 means that the hub was restarted: this tab has the old page name', () => {
    expect(failureOf(new ApiError(403, 'x'))).toBe('restarted');
  });

  it('a 401 means signed out; every other failure means no answer', () => {
    expect(failureOf(new ApiError(401, 'x'))).toBe('unauthorized');
    expect(failureOf(new ApiError(500, 'x'))).toBe('network');
    expect(failureOf(new TypeError('fetch failed'))).toBe('network');
  });
});
