import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { stubFetch } from '../test/fixtures';
import { PageBoundary } from './PageBoundary';

function Broken(): never {
  throw new TypeError('Cannot read properties of undefined');
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('PageBoundary', () => {
  it('shows a problem screen for the failed page and reports it to the server log', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const fetchMock = stubFetch((path) => (path === '/api/v1/client-errors' ? { ok: true } : undefined));
    render(
      <PageBoundary path="/settings/ai">
        <Broken />
      </PageBoundary>,
    );
    expect(screen.getByRole('heading', { name: 'This page hit a problem' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Go home' })).toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/client-errors', expect.objectContaining({ method: 'POST' })),
    );
    const sent = fetchMock.mock.calls.find(([path]) => path === '/api/v1/client-errors');
    expect(JSON.parse(String(sent?.[1]?.body))).toMatchObject({
      page: '/settings/ai',
      message: 'TypeError: Cannot read properties of undefined',
    });
  });

  it('asks for a reload, without a report, when an update removed the page’s old code', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const fetchMock = stubFetch(() => undefined);
    function Outdated(): never {
      throw new TypeError('Failed to fetch dynamically imported module: /assets/SettingsPage-abc.js');
    }
    render(
      <PageBoundary path="/settings/ai">
        <Outdated />
      </PageBoundary>,
    );
    expect(screen.getByRole('heading', { name: 'Mu3Lab was updated' })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('gives the next page a fresh try', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    stubFetch(() => ({ ok: true }));
    const { rerender } = render(
      <PageBoundary path="/broken">
        <Broken />
      </PageBoundary>,
    );
    rerender(
      <PageBoundary path="/apps">
        <p>Apps page</p>
      </PageBoundary>,
    );
    expect(screen.getByText('Apps page')).toBeInTheDocument();
  });
});
