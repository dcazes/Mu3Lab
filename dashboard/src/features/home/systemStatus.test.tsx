import { cleanup, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { MachineSummary } from '../../api';
import { dashboardData, renderWithDashboard, service } from '../../test/fixtures';
import { Attention } from './HomePage';
import { SystemStatus } from './SystemStatus';
import { useHomeNotices } from './warnings';

function Notices() {
  return (
    <ul>
      {useHomeNotices().notices.map((notice) => (
        <li key={notice.key}>{notice.text}</li>
      ))}
    </ul>
  );
}

afterEach(() => {
  cleanup();
  localStorage.clear();
});

const machine = (id: string, extra: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name: id,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 0,
  ...extra,
});

describe('System chip', () => {
  it('never shows the home machine’s figures for a machine that is not answering', () => {
    localStorage.setItem('mu3lab.machine', 'second');
    const machines = [machine('first', { is_home: true }), machine('second', { state: 'offline' })];
    renderWithDashboard(<SystemStatus />, dashboardData([], { machines }));
    expect(screen.getByText('second')).toBeInTheDocument();
    expect(screen.getByText('No figures: not answering')).toBeInTheDocument();
    expect(screen.queryByText(/RAM \d/)).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('Home’s warnings', () => {
  it('say when another machine stops answering; the selected one has its own banner', () => {
    const machines = [machine('first', { is_home: true }), machine('second', { state: 'offline' })];
    renderWithDashboard(<Notices />, dashboardData([], { machines }));
    expect(screen.getByText('second isn’t answering, so its apps can’t be opened.')).toBeInTheDocument();
    cleanup();
    localStorage.setItem('mu3lab.machine', 'second');
    renderWithDashboard(<Notices />, dashboardData([], { machines }));
    expect(screen.queryByText(/isn’t answering/)).toBeNull();
  });

  it('fold the apps of a machine that stopped answering into its one notice', () => {
    const machines = [machine('first', { is_home: true }), machine('second', { state: 'offline' })];
    const down = { display_state: 'needs_attention', reason: 'second isn’t answering.', machine: 'second' } as const;
    const services = [
      service('jellyfin', 'Jellyfin', 'optional', down),
      service('seerr', 'Seerr', 'optional', down),
      service('immich', 'Immich', 'optional', { display_state: 'needs_attention', reason: 'It stopped.' }),
    ];
    renderWithDashboard(<Notices />, dashboardData(services, { machines }));
    expect(screen.getByText('second isn’t answering, so its 2 apps can’t be opened.')).toBeInTheDocument();
    expect(screen.queryByText(/Jellyfin|Seerr/)).toBeNull();
    expect(screen.getByText('Immich needs attention: It stopped.')).toBeInTheDocument();
  });
});

describe('Home’s notice list', () => {
  const home = machine('home', { is_home: true });

  it('shows one row for a helper that stopped answering, however many apps it runs', () => {
    const helper = machine('helper', { name: 'Dak MS 7B48', state: 'offline' });
    const down = {
      display_state: 'needs_attention',
      reason: 'Dak MS 7B48 isn’t answering.',
      machine: 'helper',
    } as const;
    const services = ['Cleanuparr', 'Jellyfin', 'Prowlarr', 'qBittorrent', 'Radarr', 'Seerr', 'Sonarr'].map((name) =>
      service(name.toLowerCase(), name, 'optional', down),
    );
    renderWithDashboard(<Attention />, dashboardData(services, { machines: [home, helper] }));
    expect(screen.getAllByRole('link')).toHaveLength(1);
    expect(screen.getByText('Dak MS 7B48 isn’t answering, so its 7 apps can’t be opened.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /more need/ })).toBeNull();
  });

  it('shows the first two and folds the rest behind one button', () => {
    const stopped = { display_state: 'needs_attention', reason: 'It stopped.' } as const;
    const services = ['One', 'Two', 'Three', 'Four', 'Five'].map((name) =>
      service(name.toLowerCase(), name, 'optional', stopped),
    );
    renderWithDashboard(<Attention />, dashboardData(services, { machines: [home] }));
    expect(screen.getAllByRole('link')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: '3 more need you' }));
    expect(screen.getAllByRole('link')).toHaveLength(5);
    fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
    expect(screen.getAllByRole('link')).toHaveLength(2);
  });
});
