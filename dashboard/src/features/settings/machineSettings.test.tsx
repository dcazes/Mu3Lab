import { cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MachineSummary } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { PortsSettings } from './PortsSettings';
import { StorageSettings } from './StorageSettings';

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, '', '/');
});

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const summary = (id: string, name: string, extra: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 0,
  ...extra,
});
const MACHINES = [summary('home', 'Home server', { is_home: true, role: 'home' }), summary('power-pc', 'Power PC')];
const GB = 1000 ** 3;

const STORAGE = {
  ok: true,
  drives: [
    {
      id: 'main',
      name: 'Main drive',
      detail: 'ext4',
      mount: '/',
      path: '',
      size_bytes: 500 * GB,
      free_bytes: 200 * GB,
      state: 'ok',
      problem: '',
      new: false,
    },
  ],
  folders: [],
  people: [],
  files_app: false,
};

describe('Settings follow the machine switcher', () => {
  it('Storage shows only the selected machine’s drives, with no folder or people controls', async () => {
    window.history.replaceState(null, '', '/?m=power-pc');
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/system/storage?machine=power-pc'
        ? STORAGE
        : path.startsWith('/api/v1/system/storage/libraries')
          ? { ok: true, libraries: [], drives: [] }
          : undefined,
    );
    renderWithDashboard(<StorageSettings />, dashboardData([], { machines: MACHINES }));
    expect(await screen.findByRole('heading', { name: 'Storage on Power PC' })).toBeInTheDocument();
    expect(screen.getByText('Main drive')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New folder' })).toBeNull();
    expect(screen.queryByText('Shared folders')).toBeNull();
    expect(screen.queryByText(/Nextcloud isn't installed/)).toBeNull();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/system/storage/libraries?machine=power-pc', expect.anything()),
    );
  });

  it('Ports asks for the selected machine and names it', async () => {
    window.history.replaceState(null, '', '/?m=power-pc');
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/ports?machine=power-pc'
        ? { ok: true, tailnet_dns_name: 'home.ts.net', home_ip: '192.168.1.20', apps: [] }
        : undefined,
    );
    renderWithDashboard(<PortsSettings />, dashboardData([], { machines: MACHINES }));
    expect(await screen.findByRole('heading', { name: 'Ports on Power PC' })).toBeInTheDocument();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/ports?machine=power-pc', expect.anything()));
  });

  it('Ports on home asks with no machine', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/ports' ? { ok: true, tailnet_dns_name: '', home_ip: '', apps: [] } : undefined,
    );
    renderWithDashboard(<PortsSettings />, dashboardData([], { machines: MACHINES }));
    expect(await screen.findByRole('heading', { name: 'Ports on Home server' })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/ports', expect.anything());
  });
});
