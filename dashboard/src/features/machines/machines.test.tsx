import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { MachineView } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { AddMachineDialog } from './AddMachineDialog';
import { MachinePage } from './MachinePage';
import { MachinesSettings } from './MachinesSettings';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const facts = (extra: Partial<MachineView['facts']> = {}): MachineView['facts'] => ({
  cpu_model: 'Ryzen 9',
  cores: 16,
  memory_bytes: 64 * 1024 ** 3,
  gpu_kind: 'nvidia',
  gpu_name: 'RTX 4090',
  gpu_memory_bytes: 24 * 1024 ** 3,
  drives: [{ mount: '/', total: 2 * 1024 ** 4, used: 1024 ** 4 }],
  timezone: 'UTC',
  wol: 'enabled',
  os: 'Ubuntu',
  kernel: '',
  ...extra,
});

const machine = (extra: Partial<MachineView> = {}): MachineView => ({
  id: 'power-pc',
  name: 'Power PC',
  icon: 'desktop',
  role: 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 4,
  is_home: false,
  facts: facts(),
  idle_minutes: 60,
  wake_for_backups: false,
  lan_cidr: '192.168.1.0/24',
  ...extra,
});

const home = machine({
  id: 'home',
  name: 'Home server',
  icon: 'server',
  role: 'home',
  is_home: true,
  preferred_home: true,
  apps: 14,
  facts: facts({ gpu_kind: 'cpu', gpu_name: '' }),
});

describe('Machines settings', () => {
  it('lists the home machine first, then the others by name', async () => {
    stubFetch((path) =>
      path === '/api/v1/machines'
        ? {
            machines: [machine({ name: 'Zed' }), home, machine({ id: 'a', name: 'Alpha', state: 'asleep' })],
            home: 'home',
          }
        : undefined,
    );
    renderWithDashboard(<MachinesSettings />, dashboardData([]));
    await screen.findByRole('heading', { name: 'Home server' });
    expect(screen.getAllByRole('heading', { level: 2 }).map((node) => node.textContent)).toEqual([
      'Home server',
      'Alpha',
      'Zed',
    ]);
    expect(screen.getByText('Home machine')).toBeInTheDocument();
    expect(screen.getByText('Asleep')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Alpha' })).toHaveAttribute('href', '/settings/machine/a');
    expect(screen.getByText(/^2 of 3 machines on · .* at home, .* on Alpha, .* on Zed$/)).toBeInTheDocument();
    expect(screen.queryByText('Only this computer so far')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open' })).toBeNull();
  });

  it('shows the empty state with only the home machine', async () => {
    stubFetch((path) => (path === '/api/v1/machines' ? { machines: [home], home: 'home' } : undefined));
    renderWithDashboard(<MachinesSettings />, dashboardData([]));
    expect(await screen.findByText('Only this computer so far')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Add a machine' })).toHaveLength(2);
  });

  it('shows a failed set-up on its card with Try again and Remove', async () => {
    const failed = machine({
      state: 'joining',
      setup: { job_id: 'j1', action: 'setup', state: 'failed', detail: 'Mu3Lab can’t reach Docker on Power PC.' },
    });
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines') return { machines: [home, failed], home: 'home' };
      if (path === '/api/v1/machines/power-pc/retry-setup' && init?.method === 'POST')
        return { ok: true, job: { id: 'j2', state: 'queued' } };
      if (path === '/api/v1/machines/power-pc' && init?.method === 'DELETE')
        return { ok: true, job: { id: 'j3', state: 'queued' } };
      return undefined;
    });
    renderWithDashboard(<MachinesSettings />, dashboardData([]));
    expect(await screen.findByText('Mu3Lab can’t reach Docker on Power PC.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/machines/power-pc/retry-setup',
        expect.objectContaining({ method: 'POST' }),
      ),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
    const confirm = await screen.findByRole('dialog', { name: 'Remove Power PC?' });
    expect(within(confirm).getByText(/undoes what Mu3Lab set up for Power PC/)).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remove' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/machines/power-pc',
        expect.objectContaining({ method: 'DELETE' }),
      ),
    );
  });

  it('shows progress while a computer is being set up', async () => {
    const running = machine({
      state: 'joining',
      setup: { job_id: 'j1', action: 'setup', state: 'running', detail: 'Setting up the computer.' },
    });
    stubFetch((path) => (path === '/api/v1/machines' ? { machines: [home, running], home: 'home' } : undefined));
    renderWithDashboard(<MachinesSettings />, dashboardData([]));
    expect(await screen.findByText('Setting up Power PC…')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });
});

describe('An offline machine’s page', () => {
  it('gives one time, from its last answer, with the date', async () => {
    const away = machine({ state: 'offline', state_since: '2020-01-02T14:00:00Z', last_seen: '2019-06-02T12:00:00Z' });
    stubFetch((path) => (path === '/api/v1/machines/power-pc' ? away : undefined));
    renderWithDashboard(<MachinePage id="power-pc" />, dashboardData([]));
    expect(await screen.findByText(/^Not answering since .*2019.* · 4 apps$/)).toBeInTheDocument();
    expect(screen.queryByText(/Last seen|2020/)).toBeNull();
  });
});

const CODE = { id: 'c1', code: 'ABC', command: 'curl -fsSL https://home/join | sh', expires_at: '' };
const soon = () => new Date(Date.now() + 30 * 60_000).toISOString();

function renderDialog() {
  const onClose = vi.fn();
  renderWithDashboard(<AddMachineDialog open home={home} onClose={onClose} />, dashboardData([]));
  return onClose;
}

describe('Add a machine', () => {
  it('goes from the code to a ready computer', { timeout: 15000 }, async () => {
    const joined = machine({ id: 'box', name: 'box', icon: 'server', state: 'joining' });
    const calls: [string, string, unknown][] = [];
    let found = false;
    let current = joined;
    stubFetch((path, init) => {
      const method = init?.method ?? 'GET';
      calls.push([method, path, init?.body]);
      if (path === '/api/v1/machines/joins' && method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1')
        return found ? { state: 'joined', machine: current } : { state: 'waiting' };
      if (path === '/api/v1/machines/box' && method === 'PATCH') {
        const body = JSON.parse(String(init?.body));
        current = { ...current, ...body, state: 'on' };
        return current;
      }
      return undefined;
    });
    renderDialog();
    expect(screen.getByText(/On the same home network as Home server/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    expect(await screen.findByText('curl -fsSL https://home/join | sh')).toBeInTheDocument();
    expect(screen.getByText(/The code works once and for 30 minutes/)).toBeInTheDocument();
    expect(screen.getByText('Waiting for the new computer…')).toBeInTheDocument();
    found = true;
    expect(
      await screen.findByText(/Found box: Ryzen 9 · 64.0 GB · RTX 4090 24.0 GB · 1.0 TB free/, {}, { timeout: 6000 }),
    ).toBeInTheDocument();
    const name = screen.getByLabelText('Name');
    expect(name).toHaveValue('Box');
    fireEvent.change(name, { target: { value: 'Power PC' } });
    fireEvent.click(screen.getByRole('button', { name: 'Laptop' }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('Always on')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Sleeps when idle/ })).toBeEnabled();
    fireEvent.click(screen.getByRole('radio', { name: /Sleeps when idle/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('Power PC is ready.')).toBeInTheDocument();
    const patches = calls.filter(([method]) => method === 'PATCH').map(([, , body]) => JSON.parse(String(body)));
    expect(patches).toEqual([{ name: 'Power PC', icon: 'laptop' }, { power: 'sleeps' }]);
    expect(screen.getByRole('button', { name: 'Finish' })).toBeInTheDocument();
  });

  it('offers a new code when the code expired, and Cancel deletes the code', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines/joins' && init?.method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1' && init?.method === 'DELETE') return { state: 'expired' };
      if (path === '/api/v1/machines/joins/c1') return { state: 'expired' };
      return undefined;
    });
    const onClose = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    expect(await screen.findByText('The code expired.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'New code' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/machines/joins/c1', expect.objectContaining({ method: 'DELETE' }));
  });

  it('cancels a waiting code', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines/joins' && init?.method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1') return { state: 'waiting' };
      return undefined;
    });
    const onClose = renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    expect(await screen.findByText('Waiting for the new computer…')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/machines/joins/c1', expect.objectContaining({ method: 'DELETE' }));
  });

  it('disables Sleeps with its reason when the computer cannot be woken', async () => {
    const joined = machine({ id: 'box', name: 'Box', facts: facts({ wol: 'none' }) });
    stubFetch((path, init) => {
      if (path === '/api/v1/machines/joins' && init?.method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1') return { state: 'joined', machine: joined };
      if (path === '/api/v1/machines/box' && init?.method === 'PATCH') return joined;
      return undefined;
    });
    renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    await screen.findByLabelText('Name');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(
      await screen.findByText("Box can't be woken over the network, so it can only be always on."),
    ).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Sleeps when idle/ })).toBeDisabled();
  });

  it('shows a refusal sentence from a save', async () => {
    const joined = machine({ id: 'box', name: 'Box' });
    stubFetch((path, init) => {
      if (path === '/api/v1/machines/joins' && init?.method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1') return { state: 'joined', machine: joined };
      if (path === '/api/v1/machines/box' && init?.method === 'PATCH')
        return new Response(JSON.stringify({ ok: false, error: 'That name is taken.' }), { status: 422 });
      return undefined;
    });
    renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    await screen.findByLabelText('Name');
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('That name is taken.');
  });

  it('shows a failed set-up in the dialog, and removing tells how to join again', async () => {
    let removed = false;
    const failed = machine({
      id: 'box',
      name: 'Box',
      state: 'joining',
      setup: { job_id: 'j1', action: 'setup', state: 'failed', detail: 'Docker said no.' },
    });
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines/joins' && init?.method === 'POST') return { ...CODE, expires_at: soon() };
      if (path === '/api/v1/machines/joins/c1') return { state: 'joined', ...(removed ? {} : { machine: failed }) };
      if (path === '/api/v1/machines/box' && init?.method === 'DELETE') {
        removed = true;
        return { ok: true, job: { id: 'j3', state: 'queued' } };
      }
      return undefined;
    });
    renderDialog();
    fireEvent.click(screen.getByRole('button', { name: 'Get the command' }));
    expect(await screen.findByText('Docker said no.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }));
    const confirm = await screen.findByRole('dialog', { name: 'Remove Box?' });
    fireEvent.click(within(confirm).getByRole('button', { name: 'Remove' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/machines/box', expect.objectContaining({ method: 'DELETE' })),
    );
    expect(await screen.findByText(/run the join command on it again with a new code/)).toBeInTheDocument();
  });
});
