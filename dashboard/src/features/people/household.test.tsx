import { cleanup, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { AddHouseholdPerson } from './Household';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('AddHouseholdPerson', () => {
  it('ends with the welcome kit: Tailscale first, then their Mu3Lab invite', async () => {
    stubFetch((path, init) =>
      path === '/api/v1/people' && init?.method === 'POST'
        ? { ok: true, person: {}, invite: { url: 'https://h/if/flow/recovery/?token=t', valid_hours: 24 } }
        : undefined,
    );
    renderWithDashboard(<AddHouseholdPerson added={() => undefined} />, dashboardData([]));
    fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Laura' } });
    fireEvent.change(screen.getByRole('textbox', { name: /Email/ }), { target: { value: 'laura@example.test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add and make their invite' }));
    expect(await screen.findByText('Invite them to your private network')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Open Tailscale’s Users page/ })).toHaveAttribute(
      'href',
      'https://login.tailscale.com/admin/users',
    );
    const steps = screen.getAllByRole('listitem').map((item) => item.querySelector('b')?.textContent);
    expect(steps.slice(0, 4)).toEqual([
      'Invite them to your private network',
      'They install Tailscale and accept',
      'They open their Mu3Lab invite',
      'Get started does the rest',
    ]);
    expect((screen.getByRole('textbox', { name: 'Message to send' }) as HTMLTextAreaElement).value).toContain(
      'https://h/if/flow/recovery/?token=t',
    );
  });
});
