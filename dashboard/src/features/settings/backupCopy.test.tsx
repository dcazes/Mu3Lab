import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { BackupCopySection } from './BackupCopy';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('Copy on another machine', () => {
  it('lists the other machines’ drives and saves the one picked at once', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/system/backups/copy' && init?.method === 'PUT') return { ok: true, machine_id: 'box' };
      if (path === '/api/v1/system/backups/copy')
        return {
          ok: true,
          machine_id: '',
          choices: [
            { id: 'box', name: 'Box', drives: [{ id: 'main', name: 'Main drive', free_bytes: 10 ** 12, problem: '' }] },
          ],
        };
      return undefined;
    });
    renderWithDashboard(<BackupCopySection />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: 'Keep a copy on No copy' }));
    fireEvent.click(screen.getByRole('option', { name: /Box, Main drive/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/system/backups/copy',
        expect.objectContaining({ method: 'PUT', body: JSON.stringify({ machine: 'box', drive: 'main' }) }),
      ),
    );
  });
});
