import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { PeoplePage } from './PeoplePage';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const person = (username: string, active: boolean, pending = false) => ({
  username,
  name: username,
  email: `${username}@example.test`,
  role: 'member',
  active,
  last_login: '',
  ...(pending ? { access: { kind: 'deactivated', state: 'pending', pending: 1, detail: 'Last problem: x' } } : {}),
});

describe('People page', () => {
  it('counts who is in the household, folds the removed and keeps a removal in progress in view', async () => {
    stubFetch((path) => {
      if (path === '/api/v1/people')
        return { ok: true, people: [person('owner', true), person('gone', false), person('leaving', false, true)] };
      if (path === '/api/v1/sharing')
        return {
          ok: true,
          files_app: true,
          people: [],
          links: [],
          tailscale_connected: true,
          days: [7],
          default_days: 7,
        };
      return undefined;
    });
    renderWithDashboard(<PeoplePage />, dashboardData([]));
    expect(
      await screen.findByText(
        '1 person in the household, nobody outside it. Still taking back one person’s access; Mu3Lab keeps trying.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Still removing their access to some apps. Mu3Lab keeps trying.')).toBeInTheDocument();
    // The one fully removed is behind the fold, the one still leaving is not.
    const fold = screen.getByRole('button', { name: '1 removed' });
    expect(screen.queryByText('gone@example.test', { exact: false })).not.toBeInTheDocument();
    fireEvent.click(fold);
    expect(screen.getByText(/gone@example.test/)).toBeInTheDocument();
    // Nobody outside yet: one empty state, no empty "Files you've sent".
    expect(screen.getByRole('heading', { name: 'Nobody yet' })).toBeInTheDocument();
    expect(screen.queryByText('Files you’ve sent')).not.toBeInTheDocument();
    // The Tailscale key can be changed before anyone outside is added.
    expect(screen.getByRole('button', { name: 'Tailscale connection' })).toBeInTheDocument();
  });

  it('opens a person’s card on everything that can be changed about them', async () => {
    stubFetch((path) =>
      path === '/api/v1/people'
        ? { ok: true, people: [{ ...person('owner', true), role: 'admin' }, person('sam', true)] }
        : undefined,
    );
    renderWithDashboard(<PeoplePage />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: /^S?\s*sam/ }));
    let panel = screen.getByRole('dialog', { name: 'sam' });
    for (const name of [
      'Make administrator',
      'Make a new invite',
      'Choose shared folders',
      'Choose what chat may change',
      'Export their data',
      'Remove',
    ])
      expect(within(panel).getByRole('button', { name })).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole('button', { name: 'Close' }));
    // Nobody can demote or remove themselves.
    fireEvent.click(screen.getByRole('button', { name: /owner/ }));
    panel = screen.getByRole('dialog', { name: 'owner' });
    expect(within(panel).queryByRole('button', { name: 'Make household member' })).not.toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: 'Remove' })).not.toBeInTheDocument();
  });
});
