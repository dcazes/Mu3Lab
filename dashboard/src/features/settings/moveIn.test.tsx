import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { linkSites, MoveInSettings } from './MoveInSettings';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('Move in', () => {
  it('shows how to make the export, then imports the zip files picked from Nextcloud', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/imports' && init?.method === 'POST')
        return { ok: true, job: { id: 'j1', state: 'queued' } };
      if (path === '/api/v1/imports')
        return {
          ok: true,
          files_app: true,
          recent: [],
          imports: [
            {
              app: 'immich',
              app_name: 'Immich',
              id: 'google-photos',
              title: 'Google Photos',
              summary: 'Your photos arrive in Immich.',
              how: ['Go to takeout.google.com.', 'Tick only Google Photos.'],
            },
          ],
        };
      if (path.startsWith('/api/v1/sharing/files'))
        return {
          ok: true,
          path: '',
          items: [
            { name: 'takeout-001.zip', path: 'takeout-001.zip', kind: 'file', size: 10, modified: '' },
            { name: 'notes.txt', path: 'notes.txt', kind: 'file', size: 1, modified: '' },
          ],
        };
      return undefined;
    });
    renderWithDashboard(<MoveInSettings />, dashboardData([]));
    expect(await screen.findByText('Tick only Google Photos.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Choose the export' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import from Google Photos' });
    fireEvent.click(await within(dialog).findByRole('checkbox', { name: 'Import takeout-001.zip' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Import 1 zip file' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/imports',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ app: 'immich', importer: 'google-photos', files: ['takeout-001.zip'] }),
        }),
      ),
    );
  });
});

describe('Move in links', () => {
  it('turns the two sites into links', () => {
    const { container } = render(
      <ul>
        <li>{linkSites('Go to takeout.google.com or dropbox.com.')}</li>
      </ul>,
    );
    const links = [...container.querySelectorAll('a')];
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['https://takeout.google.com', 'https://dropbox.com']);
    expect(links.every((a) => a.rel === 'noopener noreferrer' && a.target === '_blank')).toBe(true);
  });
});
