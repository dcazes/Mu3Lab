import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { JobDialog } from './JobDialog';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const job = (id: string, state: string) => ({
  id,
  kind: 'lifecycle',
  service_id: 'system:machines',
  action: 'move-app',
  state,
  actor: 'owner',
  created_at: '2026-12-09T16:00:00Z',
  updated_at: '2026-12-09T16:00:00Z',
  detail: 'Moving the app.',
});

const progress = {
  event: 'progress',
  detail: 'Copied 52.4 of 68.0 GB (77%), about 13 min left.',
  created_at: '2026-12-09T16:05:00Z',
};

describe('JobDialog for a move', () => {
  it('shows how far the copy is and pauses the move', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/jobs/move-1/cancel' && init?.method === 'POST') return { ok: true, state: 'cancelling' };
      if (path === '/api/v1/jobs/move-1') return { ok: true, job: job('move-1', 'running'), events: [progress] };
      return undefined;
    });
    renderWithDashboard(<JobDialog jobId="move-1" onClose={() => undefined} />, dashboardData([]));
    expect(await screen.findByText('Copied 52.4 of 68.0 GB (77%), about 13 min left.')).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '77');
    fireEvent.click(screen.getByRole('button', { name: 'Pause move' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/jobs/move-1/cancel', expect.objectContaining({ method: 'POST' })),
    );
  });

  it('resumes a paused move and follows the new job', async () => {
    stubFetch((path, init) => {
      if (path === '/api/v1/jobs/move-1/retry' && init?.method === 'POST')
        return { ok: true, job: job('move-2', 'queued') };
      if (path === '/api/v1/jobs/move-1') return { ok: true, job: job('move-1', 'cancelled'), events: [] };
      if (path === '/api/v1/jobs/move-2') return { ok: true, job: job('move-2', 'running'), events: [progress] };
      return undefined;
    });
    renderWithDashboard(<JobDialog jobId="move-1" onClose={() => undefined} />, dashboardData([]));
    expect(await screen.findByText(/Resume move sends only the rest/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Resume move' }));
    expect(await screen.findByRole('button', { name: 'Pause move' })).toBeInTheDocument();
    expect(screen.getByText('Copied 52.4 of 68.0 GB (77%), about 13 min left.')).toBeInTheDocument();
  });
});
