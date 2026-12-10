import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { StorageLibraries } from '../../api';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { LibrariesCard } from './StorageLibraries';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const GB = 1000 ** 3;
const DATA: StorageLibraries = {
  ok: true,
  measuring: false,
  drives: [
    { id: 'main', name: "This computer's main drive", free_bytes: 50 * GB, size_bytes: 500 * GB },
    { id: '/mnt/storage', name: 'Storage', free_bytes: 300 * GB, size_bytes: 576 * GB },
  ],
  libraries: [
    {
      id: 'immich-photos',
      title: 'Immich: Photos and videos',
      drive: 'main',
      drive_name: '',
      path: '/srv/mu3lab/data/immich/library',
      missing: false,
      bytes: 70 * GB,
      apps: ['Immich'],
      old: [],
    },
    {
      id: 'media-movies',
      title: 'Movies',
      drive: '/mnt/storage',
      drive_name: 'Storage',
      path: '/mnt/storage/mu3lab-libraries/media-movies',
      missing: false,
      bytes: 40 * GB,
      apps: ['Jellyfin', 'Radarr'],
      old: [{ path: '/srv/mu3lab/media/movies', drive_name: '', moved_at: '2026-12-01T10:00:00+00:00' }],
    },
  ],
};

describe('LibrariesCard', () => {
  it('moves a library to the drive chosen, after saying what will happen', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/system/storage/libraries'
        ? DATA
        : init?.method === 'POST'
          ? { ok: true, job: { id: 'j1', state: 'queued' } }
          : undefined,
    );
    renderWithDashboard(<LibrariesCard />, dashboardData([]));
    const photos = (await screen.findByText('Immich: Photos and videos')).closest('.row') as HTMLElement;
    expect(photos).toHaveTextContent('Main drive · 65.2 GB · Immich');
    fireEvent.click(within(photos).getByRole('button', { name: 'Move' }));
    const dialog = screen.getByRole('dialog', { name: 'Move Immich: Photos and videos' });
    expect(within(dialog).getByRole('radio', { name: /Storage/ })).toBeChecked();
    expect(dialog).toHaveTextContent('The old copy is kept until you delete it here');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Move' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/system/storage/libraries/immich-photos/move',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ drive: '/mnt/storage' }) }),
      ),
    );
  });

  it('offers to delete an old copy only after confirming', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/system/storage/libraries'
        ? DATA
        : init?.method === 'POST'
          ? { ok: true, job: { id: 'j2', state: 'queued' } }
          : undefined,
    );
    renderWithDashboard(<LibrariesCard />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete old copy' }));
    const confirm = await screen.findByRole('dialog', { name: 'Delete the old copy of Movies?' });
    expect(fetchMock).not.toHaveBeenCalledWith(expect.stringContaining('delete-old'), expect.anything());
    fireEvent.click(within(confirm).getByRole('button', { name: 'Delete old copy' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/system/storage/libraries/media-movies/delete-old',
        expect.objectContaining({ body: JSON.stringify({ path: '/srv/mu3lab/media/movies' }) }),
      ),
    );
  });
});
