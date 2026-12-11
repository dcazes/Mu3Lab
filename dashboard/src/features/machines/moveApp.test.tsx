import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { MachineSummary, MachineView, MovePlanResponse } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { AppDetailPage } from '../apps/AppDetailPage';
import { OldCopy, RunsOn } from '../apps/AppMachine';
import { MoveAppDialog } from './MoveAppDialog';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const GB = 1024 ** 3;

const view = (extra: Partial<MachineView> = {}): MachineView => ({
  id: 'power-pc',
  name: 'Power PC',
  icon: 'desktop',
  role: 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 4,
  is_home: false,
  facts: {
    cpu_model: 'Ryzen 9',
    cores: 16,
    memory_bytes: 64 * GB,
    gpu_kind: 'nvidia',
    gpu_name: 'RTX 4090',
    gpu_memory_bytes: 24 * GB,
    drives: [{ mount: '/', total: 2000 * GB, used: 800 * GB }],
    timezone: 'UTC',
    wol: 'enabled',
    os: '',
    kernel: '',
  },
  idle_minutes: 60,
  wake_for_backups: false,
  lan_cidr: '',
  ...extra,
});

const home = view({ id: 'home', name: 'Home server', icon: 'server', role: 'home', is_home: true });
const garage = view({ id: 'garage', name: 'Garage NUC', icon: 'box', state: 'asleep' });
const MACHINES = { machines: [home, view(), garage], home: 'home' };

const plan = (extra: Partial<MovePlanResponse> = {}): MovePlanResponse => ({
  ok: true,
  app: 'immich',
  target: 'power-pc',
  group: ['immich'],
  blockers: [],
  warnings: ['The Immich phone app keeps the same address.'],
  data: [{ app: 'immich', kind: 'folder', place: '/srv/mu3lab/data/immich', label: 'Files in immich', bytes: 3 * GB }],
  total_bytes: 40 * GB,
  target_free_bytes: 1200 * GB,
  gpu_switch: '',
  home_port_changes: [],
  downtime_seconds: 170,
  libraries: [
    {
      id: 'immich-photos',
      title: 'Photos and videos',
      bytes: 37 * GB,
      machine: 'home',
      machine_name: 'Home server',
      drive_name: 'Games',
      choices: [
        { id: 'main', name: 'Main drive', free_bytes: 600 * GB, allowed: true, reason: '' },
        { id: '/mnt/big', name: 'Big', free_bytes: 4000 * GB, allowed: true, reason: '' },
        { id: '/mnt/small', name: 'Small', free_bytes: 5 * GB, allowed: false, reason: 'Small has 5.0 GB free.' },
      ],
      default_drive: 'main',
      default_reason: 'Main drive is where Mu3Lab keeps its files.',
      drive: 'main',
    },
  ],
  ...extra,
});

const immich = service('immich', 'Immich', 'optional', { machine: 'home' });

function stub(current: MovePlanResponse, extra?: (path: string, init?: RequestInit) => unknown) {
  return stubFetch((path, init) => {
    if (path === '/api/v1/machines') return MACHINES;
    if (path.startsWith('/api/v1/services/immich/move-plan?machine=power-pc')) return current;
    const answered = extra?.(path, init);
    if (answered !== undefined) return answered;
    return undefined;
  });
}

function open() {
  const onClose = vi.fn();
  renderWithDashboard(<MoveAppDialog service={immich} onClose={onClose} />, dashboardData([immich]));
  return onClose;
}

describe('Move app dialog', () => {
  it('lists the machines, disabling the one it runs on and one that is asleep, with why', async () => {
    stub(plan());
    open();
    expect(await screen.findByRole('radio', { name: /Power PC/ })).toBeEnabled();
    expect(screen.getByRole('radio', { name: /Home server/ })).toBeDisabled();
    expect(screen.getByText(/Runs it now/)).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Garage NUC/ })).toBeDisabled();
    // The reason stands in for the state, so it is said once.
    expect(screen.getByText(/^Wake it to move here/)).toBeInTheDocument();
    expect(screen.getAllByText(/^On · 1\.2 TB free · RTX 4090/).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Move' })).toBeDisabled();
  });

  it('shows the plan with each library’s drives, the suggested one picked, and what to expect', async () => {
    stub(plan());
    open();
    fireEvent.click(await screen.findByRole('radio', { name: /Power PC/ }));
    expect(
      await screen.findByText(/^40\.0 GB \(Photos and videos 37\.0 GB, settings and databases 3\.0 GB\)$/),
    ).toBeInTheDocument();
    expect(screen.getByText('about 3 minutes, near the end.')).toBeInTheDocument();
    expect(screen.getByText('The Immich phone app keeps the same address.')).toBeInTheDocument();
    const drive = screen.getByRole('button', { name: /^Drive for Photos and videos/ });
    expect(drive).toHaveAccessibleName(/Main drive/);
    fireEvent.click(drive);
    expect(screen.getByRole('option', { name: /^Big/ })).not.toHaveAttribute('aria-disabled');
    expect(screen.getByRole('option', { name: /^Small/ })).toHaveAttribute('aria-disabled', 'true');
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Escape' });
    expect(screen.getByText('Main drive is where Mu3Lab keeps its files.')).toBeInTheDocument();
    expect(screen.getByText(/now on Games of Home server/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Move to Power PC' })).toBeEnabled();
  });

  it('sends the drive picked for each library and opens the job', async () => {
    const fetchMock = stub(plan(), (path, init) => {
      if (path === '/api/v1/services/immich/move' && init?.method === 'POST')
        return { ok: true, job: { id: 'job-9', state: 'queued' } };
      if (path === '/api/v1/jobs/job-9')
        return {
          ok: true,
          job: {
            id: 'job-9',
            service_id: 'system:machines',
            action: 'move-app',
            state: 'running',
            detail: 'Moving Immich.',
            step_id: 'first_copy',
          },
          events: [],
        };
      return undefined;
    });
    open();
    fireEvent.click(await screen.findByRole('radio', { name: /Power PC/ }));
    fireEvent.click(await screen.findByRole('button', { name: /^Drive for Photos and videos/ }));
    fireEvent.click(screen.getByRole('option', { name: /^Big/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Move to Power PC' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/immich/move',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ machine: 'power-pc', libraries: { 'immich-photos': '/mnt/big' } }),
        }),
      ),
    );
    expect(await screen.findByText('Moving Immich.')).toBeInTheDocument();
  });

  it('sends the suggested drive when the person changes nothing', async () => {
    const fetchMock = stub(plan(), (path, init) =>
      path === '/api/v1/services/immich/move' && init?.method === 'POST'
        ? { ok: true, job: { id: 'job-9', state: 'queued' } }
        : undefined,
    );
    open();
    fireEvent.click(await screen.findByRole('radio', { name: /Power PC/ }));
    fireEvent.click(await screen.findByRole('button', { name: 'Move to Power PC' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/immich/move',
        expect.objectContaining({
          body: JSON.stringify({ machine: 'power-pc', libraries: { 'immich-photos': 'main' } }),
        }),
      ),
    );
  });

  it('shows blockers as a red callout and keeps the button disabled', async () => {
    stub(
      plan({
        blockers: ['Power PC has 1.0 GB free; this needs 40.0 GB.', 'The Movies library is also used by Jellyfin.'],
      }),
    );
    open();
    fireEvent.click(await screen.findByRole('radio', { name: /Power PC/ }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Power PC has 1.0 GB free; this needs 40.0 GB.');
    expect(alert).toHaveTextContent('The Movies library is also used by Jellyfin.');
    expect(screen.getByRole('button', { name: 'Move to Power PC' })).toBeDisabled();
  });

  it('names the apps that move with it', async () => {
    stub(plan({ group: ['immich', 'ollama'], libraries: [] }));
    renderWithDashboard(
      <MoveAppDialog service={immich} onClose={vi.fn()} />,
      dashboardData([immich, service('ollama', 'Ollama', 'optional')]),
    );
    fireEvent.click(await screen.findByRole('radio', { name: /Power PC/ }));
    expect(await screen.findByText('Moves with it')).toBeInTheDocument();
    expect(screen.getByText('Ollama')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Libraries' })).toBeNull();
  });
});

const summary = (id: string, name: string, extra: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name,
  icon: 'server',
  role: id === 'home' ? 'home' : 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 1,
  is_home: id === 'home',
  ...extra,
});

describe('The app page', () => {
  const two = [summary('home', 'Home server'), summary('power-pc', 'Power PC', { icon: 'desktop' })];

  it('names the machine the app runs on, with Move… for administrators, once there is more than one', async () => {
    stub(plan());
    renderWithDashboard(<RunsOn service={immich} />, dashboardData([immich], { machines: two }));
    expect(screen.getByText('Home server')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Move…' }));
    expect(await screen.findByRole('dialog', { name: 'Move Immich to another machine' })).toBeInTheDocument();
  });

  it('puts the machine in the About card, and the graphics build under "Built for" so the two do not clash', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const gpu = service('immich', 'Immich', 'optional', {
      machine: 'home',
      compute: { running: 'cpu', wanted: 'cpu' },
    });
    renderWithDashboard(<AppDetailPage id="immich" tab="overview" />, dashboardData([gpu], { machines: two }));
    expect(screen.getByText('Runs on').nextSibling).toHaveTextContent('Home server');
    expect(screen.getByText('Built for').nextSibling).toHaveTextContent('the processor (CPU)');
  });

  it('shows nothing with one machine, and no Move… button to people who are not administrators', () => {
    const one = renderWithDashboard(<RunsOn service={immich} />, dashboardData([immich], { machines: [two[0]] }));
    expect(one.container).toBeEmptyDOMElement();
    cleanup();
    const member = dashboardData([immich], { machines: two });
    member.identity = { ...member.identity, is_admin: false };
    renderWithDashboard(<RunsOn service={immich} />, member);
    expect(screen.getByText('Home server')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Move…' })).toBeNull();
  });

  it('offers to delete the old copy after the same confirmation as a library’s', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/services/immich/old-copy/delete' && init?.method === 'POST'
        ? { ok: true, job: { id: 'job-3', state: 'queued' } }
        : undefined,
    );
    const moved = service('immich', 'Immich', 'optional', {
      machine: 'power-pc',
      old_copy: { machine: 'home', machine_name: 'Home server', bytes: 3 * GB, moved_at: '' },
    });
    renderWithDashboard(<OldCopy service={moved} />, dashboardData([moved], { machines: two }));
    expect(screen.getByText(/An old copy is still on Home server \(3\.0 GB\)\./)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete old copy' }));
    const confirm = await screen.findByRole('dialog', { name: 'Delete the old copy of Immich?' });
    expect(
      within(confirm).getByText(/deleted for good\. Immich itself keeps running on Power PC\./),
    ).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole('button', { name: 'Delete old copy' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/immich/old-copy/delete',
        expect.objectContaining({ method: 'POST' }),
      ),
    );
  });

  it('says nothing when there is no old copy', () => {
    const { container } = renderWithDashboard(<OldCopy service={immich} />, dashboardData([immich], { machines: two }));
    expect(container).toBeEmptyDOMElement();
  });
});
