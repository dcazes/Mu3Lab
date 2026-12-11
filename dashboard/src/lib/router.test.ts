import { afterEach, describe, expect, it } from 'vitest';
import { navigate, setLeaveGuard } from './router';

describe('leave guard', () => {
  afterEach(() => setLeaveGuard(null));

  it('keeps the page when the guard refuses, and lets it go once cleared', () => {
    navigate('/');
    const asked: string[] = [];
    setLeaveGuard((to) => (asked.push(to), false));
    navigate('/apps');
    expect(window.location.pathname).toBe('/');
    expect(asked).toEqual(['/apps']);
    setLeaveGuard(null);
    navigate('/apps');
    expect(window.location.pathname).toBe('/apps');
  });

  it('undoes Back while the guard refuses', () => {
    navigate('/');
    navigate('/apps');
    setLeaveGuard(() => false);
    window.history.replaceState(null, '', '/');
    window.dispatchEvent(new PopStateEvent('popstate'));
    expect(window.location.pathname).toBe('/apps');
  });
});
