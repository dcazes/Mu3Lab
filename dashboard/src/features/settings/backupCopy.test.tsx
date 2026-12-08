import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { BackupCopySection } from './BackupCopy';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('Copy on another machine', () => {
  it('lists the other machines’ drives and saves the one picked', async () => {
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
    const select = await screen.findByRole('combobox', { name: 'Keep a copy on' });
    fireEvent.change(select, { target: { value: 'box|main' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/system/backups/copy',
        expect.objectContaining({ method: 'PUT', body: JSON.stringify({ machine: 'box', drive: 'main' }) }),
      ),
    );
  });
});
