import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MachineSummary } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { useMachine } from '../../state/dashboard';
import { dashboardData, identity, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { HomePage } from '../home/HomePage';
import { AppsWidget } from '../home/board/AppsWidget';
import { MachineSwitcher } from './MachineSwitcher';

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

const HOME = summary('home', 'Home server', { is_home: true, role: 'home' });
const POWER = summary('power-pc', 'Power PC', { icon: 'desktop', power: 'sleeps' });
const MACHINES = [HOME, POWER];

function Probe() {
  const { current, select, many } = useMachine();
  return (
    <>
      <p>
        current:{current.id || 'none'} many:{String(many)}
      </p>
      <button onClick={() => void select('power-pc')}>pick</button>
    </>
  );
}

describe('useMachine', () => {
  it('is the home machine unless something else is chosen', () => {
    renderWithDashboard(<Probe />, dashboardData([], { machines: MACHINES }));
    expect(screen.getByText('current:home many:true')).toBeInTheDocument();
  });

  it('stands in for home while no machines are listed', () => {
    renderWithDashboard(<Probe />, dashboardData([]));
    expect(screen.getByText('current:none many:false')).toBeInTheDocument();
  });

  it('follows the address first, then what the browser remembered', () => {
    localStorage.setItem('mu3lab.machine', 'home');
    window.history.replaceState(null, '', '/apps?m=power-pc');
    renderWithDashboard(<Probe />, dashboardData([], { machines: MACHINES }));
    expect(screen.getByText('current:power-pc many:true')).toBeInTheDocument();
    // A machine chosen by the address stays chosen on a page opened without it.
    expect(localStorage.getItem('mu3lab.machine')).toBe('power-pc');
  });

  it('falls back to home for a machine that is gone', () => {
    localStorage.setItem('mu3lab.machine', 'old-box');
    renderWithDashboard(<Probe />, dashboardData([], { machines: MACHINES }));
    expect(screen.getByText('current:home many:true')).toBeInTheDocument();
  });

  it('select keeps the page, and is remembered in the address and the browser', async () => {
    window.history.replaceState(null, '', '/apps');
    renderWithDashboard(<Probe />, dashboardData([], { machines: MACHINES }));
    fireEvent.click(screen.getByText('pick'));
    expect(await screen.findByText('current:power-pc many:true')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/apps');
    expect(window.location.search).toBe('?m=power-pc');
    expect(localStorage.getItem('mu3lab.machine')).toBe('power-pc');
  });
});

describe('MachineSwitcher', () => {
  it('shows nothing with one machine', () => {
    renderWithDashboard(<MachineSwitcher />, dashboardData([], { machines: [HOME] }));
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('lists every machine, asleep ones too, and switches', async () => {
    const asleep = summary('power-pc', 'Power PC', { power: 'sleeps', state: 'asleep' });
    renderWithDashboard(<MachineSwitcher />, dashboardData([], { machines: [HOME, asleep] }));
    fireEvent.click(screen.getByRole('button', { name: 'Machine: Home server' }));
    const menu = screen.getByRole('menu');
    expect(within(menu).getByText('Sleeps when idle · Asleep')).toBeInTheDocument();
    // Administrators (the fixture's person) can manage machines from here.
    expect(within(menu).getByRole('menuitem', { name: /Manage machines/ })).toBeInTheDocument();
    fireEvent.click(within(menu).getByRole('menuitem', { name: /Power PC/ }));
    expect(await screen.findByRole('button', { name: 'Machine: Power PC' })).toBeInTheDocument();
  });
});

const onPower = (id: string, name: string, extra = {}) =>
  service(id, name, 'optional', {
    machine: 'power-pc',
    machine_name: 'Power PC',
    identity: identity({ launch_url: `https://host/${id}` }),
    ...extra,
  });
const onHome = (id: string, name: string) =>
  service(id, name, 'optional', {
    machine: 'home',
    machine_name: 'Home server',
    identity: identity({ launch_url: `https://host/${id}` }),
  });
const widget = (settings = {}) => ({
  id: 'apps',
  kind: 'apps',
  x: 0,
  y: 0,
  w: 6,
  h: 3,
  hide_on_phone: false,
  settings,
});
const noop = () => undefined;

describe('Apps widget', () => {
  const services = [onHome('immich', 'Immich'), onPower('paperless', 'Paperless')];

  it('shows the apps of the board’s machine', () => {
    localStorage.setItem('mu3lab.machine', 'power-pc');
    renderWithDashboard(
      <AppsWidget widget={widget()} onConfigure={noop} />,
      dashboardData(services, { machines: MACHINES }),
    );
    expect(screen.getByText(/app running/)).toHaveTextContent('1 of 1 app running');
    expect(screen.queryByText('Immich')).toBeNull();
    expect(screen.getByText('Paperless')).toBeInTheDocument();
  });

  it('shows every machine’s apps when set to all, naming the other machine', () => {
    renderWithDashboard(
      <AppsWidget widget={widget({ machine: 'all' })} onConfigure={noop} />,
      dashboardData(services, { machines: MACHINES }),
    );
    expect(screen.getByText(/apps running/)).toHaveTextContent('2 of 2 apps running');
    expect(screen.getByText('Power PC')).toBeInTheDocument();
  });

  it('shows all the apps when there is one machine', () => {
    renderWithDashboard(<AppsWidget widget={widget()} onConfigure={noop} />, dashboardData(services));
    expect(screen.getByText(/apps running/)).toHaveTextContent('2 of 2 apps running');
  });
});

describe('an asleep app', () => {
  const sleeping = onPower('paperless', 'Paperless', {
    display_state: 'asleep',
    reason: 'Power PC is asleep.',
    machine_state: 'asleep',
  });
  const machines = [HOME, summary('power-pc', 'Power PC', { state: 'asleep' })];
  const job = {
    job: {
      id: 'j1',
      action: 'wake',
      actor: 'owner',
      created_at: '',
      detail: 'Mu3Lab can’t do that to a machine yet.',
      kind: 'machine',
      service_id: 'system:machines',
      state: 'failed',
      updated_at: '',
    },
    events: [],
  };

  beforeEach(() => localStorage.setItem('mu3lab.machine', 'power-pc'));

  it('asks an administrator to confirm, queues the wake and shows the job', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines/power-pc/wake' && init?.method === 'POST')
        return { ok: true, job: { id: 'j1', state: 'queued' } };
      if (path === '/api/v1/jobs/j1') return job;
      return undefined;
    });
    renderWithDashboard(<AppsWidget widget={widget()} onConfigure={noop} />, dashboardData([sleeping], { machines }));
    fireEvent.click(screen.getByTitle('Asleep: Power PC is asleep'));
    const confirm = await screen.findByRole('dialog', { name: 'Wake Power PC?' });
    expect(within(confirm).getByText('Paperless will open when it’s ready.'.replace('’', "'"))).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole('button', { name: 'Wake' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/machines/power-pc/wake',
        expect.objectContaining({ method: 'POST' }),
      ),
    );
    // The job's own sentence, failure included.
    expect(await screen.findByText('Mu3Lab can’t do that to a machine yet.')).toBeInTheDocument();
  });

  it('lets a member ask an administrator instead', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/machines/power-pc/wake-requests' && init?.method === 'POST'
        ? { ok: true, asked: true, already: false }
        : undefined,
    );
    const data = dashboardData([sleeping], { machines });
    renderWithDashboard(<AppsWidget widget={widget()} onConfigure={noop} />, {
      ...data,
      identity: { ...data.identity, is_admin: false, role: 'member' },
    });
    fireEvent.click(screen.getByTitle('Asleep: Power PC is asleep'));
    const confirm = await screen.findByRole('dialog', {
      name: 'Power PC is asleep. Ask an administrator to wake it?',
    });
    fireEvent.click(within(confirm).getByRole('button', { name: 'Ask' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/machines/power-pc/wake-requests',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ app: 'paperless' }) }),
      ),
    );
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/machines/power-pc/wake', expect.anything());
  });
});

describe('boards per machine', () => {
  const BOARD = {
    ok: true,
    customized: false,
    columns: 12,
    column_choices: [6, 12, 24],
    base_columns: 12,
    placement: 'free',
    widgets: [],
    kinds: [],
  };

  it('asks for the selected machine’s board, and for home’s without a machine', async () => {
    const fetchMock = stubFetch((path) => (path.startsWith('/api/v1/home/board') ? BOARD : {}));
    localStorage.setItem('mu3lab.machine', 'power-pc');
    renderWithDashboard(<HomePage />, dashboardData([], { machines: MACHINES }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/home/board?machine=power-pc', expect.anything()),
    );
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/home/board', expect.anything());
    cleanup();
    localStorage.setItem('mu3lab.machine', 'home');
    renderWithDashboard(<HomePage />, dashboardData([], { machines: MACHINES }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/home/board', expect.anything()));
  });

  it('shows why the apps are unavailable when the machine is asleep', async () => {
    stubFetch((path) => (path.startsWith('/api/v1/home/board') ? BOARD : {}));
    localStorage.setItem('mu3lab.machine', 'power-pc');
    const asleep = [HOME, summary('power-pc', 'Power PC', { state: 'asleep' })];
    renderWithDashboard(<HomePage />, dashboardData([], { machines: asleep }));
    expect(await screen.findByText('Power PC is asleep')).toBeInTheDocument();
    expect(screen.getByText('Its apps are unavailable until it’s woken.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Wake' })).toBeInTheDocument();
  });
});
