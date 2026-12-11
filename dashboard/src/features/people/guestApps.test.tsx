import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SharingPerson } from '../../api';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { GuestAppsDialog } from './GuestApps';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const GRANDMA: SharingPerson = {
  id: 'p1',
  name: 'Grandma',
  state: 'connected',
  accepted_by: 'gran@example.test',
  invite_url: '',
  days: 7,
  expires_at: '',
  created: '',
  links_from_you: 0,
  apps: [],
};

describe('GuestAppsDialog', () => {
  it('gives the ticked apps and shows the one-time password link to send', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/sharing/guest-apps')
        return {
          ok: true,
          apps: [
            { id: 'immich', name: 'Immich', sees: 'Only albums shared with them.', url: 'https://h:8443/' },
            { id: 'navidrome', name: 'Navidrome', sees: 'The music library.', url: 'https://h:8463/' },
          ],
        };
      if (path === '/api/v1/sharing/people/p1/apps' && init?.method === 'PUT')
        return {
          ok: true,
          person: { ...GRANDMA, apps: ['immich'], email: 'gran@example.test' },
          invite: { url: 'https://h/if/flow/recovery/?token=abc', valid_hours: 24 },
        };
      return undefined;
    });
    const saved = vi.fn();
    renderWithDashboard(
      <GuestAppsDialog person={GRANDMA} onClose={() => undefined} saved={saved} />,
      dashboardData([]),
    );
    fireEvent.click(await screen.findByRole('switch', { name: 'Let Grandma sign in to Immich' }));
    fireEvent.change(screen.getByLabelText('Their email'), { target: { value: 'gran@example.test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    const message = (await screen.findByRole('textbox', { name: 'Message' })) as HTMLTextAreaElement;
    expect(message.value).toContain('https://h/if/flow/recovery/?token=abc');
    expect(message.value).toContain('Immich: https://h:8443/');
    expect(message.value).not.toContain('Navidrome');
    const put = fetchMock.mock.calls.find(([path, init]) => path.endsWith('/apps') && init?.method === 'PUT');
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ email: 'gran@example.test', apps: ['immich'] });
    await waitFor(() => expect(saved).toHaveBeenCalled());
  });
});
