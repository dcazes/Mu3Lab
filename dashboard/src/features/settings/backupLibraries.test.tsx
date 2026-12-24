import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { BackupLibrariesSection, librariesText, useBackupLibraries } from './BackupLibraries';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const PATH = '/api/v1/system/backups/libraries';
const movies = { name: 'movies', title: 'Movies', bytes: 6e9, backed_up: true };
const audiobooks = { name: 'audiobooks', title: 'Audiobooks', bytes: 1e9, backed_up: true };

function Section() {
  return <BackupLibrariesSection source={useBackupLibraries()} />;
}

describe('Media libraries in backups', () => {
  it('leaves a library out at once', async () => {
    const fetchMock = stubFetch((path) => (path === PATH ? { ok: true, libraries: [movies, audiobooks] } : undefined));
    renderWithDashboard(<Section />, dashboardData([]));
    fireEvent.click(await screen.findByRole('switch', { name: 'Back up Movies' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        PATH,
        expect.objectContaining({ method: 'PUT', body: JSON.stringify({ name: 'movies', backed_up: false }) }),
      ),
    );
  });

  it('says how many are left out', () => {
    expect(librariesText([movies, audiobooks])).toBe('All backed up');
    expect(librariesText([{ ...movies, backed_up: false }, audiobooks])).toBe('1 of 2 left out');
  });
});
