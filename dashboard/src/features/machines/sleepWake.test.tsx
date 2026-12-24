import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Job, MachineDetail, MachineSummary } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { PowerActions } from '../settings/SystemSettings';
import { dashboardData, readyUi, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { AsleepPage, leave, safeReturn } from './AsleepPage';
import { MachinePage } from './MachinePage';

beforeEach(() => window.history.replaceState(null, '', '/'));
afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const summary = (id: string, name: string, extra: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'sleeps',
  state: 'asleep',
  state_since: '2026-12-03T21:40:00Z',
  apps: 1,
  ...extra,
});
const HOME = summary('home', 'Home server', { is_home: true, role: 'home', power: 'always_on', state: 'on' });
const POWER = summary('power-pc', 'Power PC');
const detail = (extra: Partial<MachineDetail> = {}): MachineDetail => ({
  ...POWER,
  facts: {},
  idle_minutes: 60,
  wake_for_backups: false,
  keep_awake_until: null,
  ...extra,
});
const member = <T extends { identity: object }>(data: T) => ({
  ...data,
  identity: { ...data.identity, is_admin: false, role: 'member' },
});
const calls = (fetchMock: ReturnType<typeof stubFetch>) =>
  fetchMock.mock.calls.map(([path, init]) => [(init as RequestInit | undefined)?.method ?? 'GET', path]);
const JOB = { job: { id: 'j1', state: 'queued', service_id: 'system:machines', action: 'wake', detail: '' } };

describe('safeReturn', () => {
  const hosts = ['host.ts.net', ''];
  it('keeps only https on a known Mu3Lab name', () => {
    expect(safeReturn('https://host.ts.net:8453/a?b=1', hosts)).toBe('https://host.ts.net:8453/a?b=1');
    expect(safeReturn('http://host.ts.net/', hosts)).toBe('');
    expect(safeReturn('https://evil.example/', hosts)).toBe('');
    expect(safeReturn('https://host.ts.net@evil.example/', hosts)).toBe('');
    expect(safeReturn('javascript:alert(1)', hosts)).toBe('');
    expect(safeReturn('', hosts)).toBe('');
  });
});

describe('the asleep page', () => {
  const photos = service('immich', 'Immich', 'optional', {
    machine: 'power-pc',
    ui: readyUi('https://host.ts.net:8453'),
  });
  const asleepData = () => dashboardData([{ ...photos, display_state: 'asleep' }], { machines: [HOME, POWER] });

  it('lets an administrator wake the machine', async () => {
    window.history.replaceState(null, '', '/asleep/power-pc?app=immich');
    const fetchMock = stubFetch((path) => (path === '/api/v1/machines/power-pc/wake' ? JOB : undefined));
    renderWithDashboard(<AsleepPage id="power-pc" />, asleepData());
    expect(screen.getByText('Immich is asleep')).toBeInTheDocument();
    expect(screen.getByText('Immich runs on Power PC, which is asleep to save power.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Wake Power PC' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Wake' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/power-pc/wake']));
  });

  it('lets a member ask once', async () => {
    window.history.replaceState(null, '', '/asleep/power-pc?app=immich');
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/machines/power-pc/wake-requests' ? { ok: true, asked: true, already: false } : undefined,
    );
    renderWithDashboard(<AsleepPage id="power-pc" />, member(asleepData()));
    expect(screen.queryByRole('button', { name: 'Wake Power PC' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Ask an administrator to wake it' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Ask' }));
    const asked = await screen.findByRole('button', { name: 'Asked' });
    expect(asked).toBeDisabled();
    const post = fetchMock.mock.calls.find(([path]) => path === '/api/v1/machines/power-pc/wake-requests');
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({ app: 'immich' });
  });

  const ready = () => dashboardData([photos], { machines: [HOME, { ...POWER, state: 'on' }] });

  it.each([
    ['stopped', true, 'Immich is stopped', 'button', 'Start Immich'],
    ['not_installed', false, 'Immich isn’t installed', 'link', 'Open its page'],
    ['needs_attention', true, 'Immich: needs attention', 'link', 'Open its page'],
  ] as const)('does not wait for an app that is %s', (display_state, installed, title, role, action) => {
    window.history.replaceState(null, '', '/asleep/power-pc?app=immich');
    const app = { ...photos, display_state, installed, allowed_actions: ['start' as const] };
    renderWithDashboard(
      <AsleepPage id="power-pc" />,
      dashboardData([app], { machines: [HOME, { ...POWER, state: 'on' }] }),
    );
    expect(screen.getByText(title)).toBeInTheDocument();
    expect(screen.getByRole(role, { name: action })).toBeInTheDocument();
    expect(screen.queryByText(/Waiting for/)).toBeNull();
  });

  it('goes on to a return address on Mu3Lab’s own name once the app runs', async () => {
    window.history.replaceState(
      null,
      '',
      '/asleep/power-pc?app=immich&return=https%3A%2F%2Fhost.ts.net%3A8453%2Falbums',
    );
    const go = vi.spyOn(leave, 'to').mockImplementation(() => undefined);
    renderWithDashboard(<AsleepPage id="power-pc" />, ready());
    expect(screen.getByText('Opening it in 2 seconds.')).toBeInTheDocument();
    await waitFor(() => expect(go).toHaveBeenCalledWith('https://host.ts.net:8453/albums'), { timeout: 3500 });
  });

  it('ignores a return address on someone else’s name and opens the app itself', async () => {
    window.history.replaceState(null, '', '/asleep/power-pc?app=immich&return=https%3A%2F%2Fevil.example%2F');
    const go = vi.spyOn(leave, 'to').mockImplementation(() => undefined);
    renderWithDashboard(<AsleepPage id="power-pc" />, ready());
    await waitFor(() => expect(go).toHaveBeenCalled(), { timeout: 3500 });
    expect(go).toHaveBeenCalledWith('https://host.ts.net:8453');
  });
});

describe('the Turn off dialog', () => {
  const open = (machines: MachineSummary[]) => {
    renderWithDashboard(<PowerActions />, dashboardData([], { machines }));
    fireEvent.click(screen.getByRole('button', { name: 'Turn off Mu3Lab' }));
  };

  const PLAN = {
    steps: ['Move home to Power PC first (a few minutes)', 'Stop Mu3Lab on Home server (the computer stays on)'],
    warnings: ['Once Power PC is off, only its power button turns it on.'],
    choices: { home: 'stop', 'power-pc': 'keep' },
    move_to: 'power-pc',
    ask_move: '',
  };

  it('chooses machine by machine, shows the plan and its warnings, then turns off as chosen', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/power/plan' || path === '/api/v1/power/turn-off' ? PLAN : undefined,
    );
    open([HOME, { ...POWER, state: 'on' }]);
    expect(await screen.findByText('Move home to Power PC first (a few minutes)')).toBeInTheDocument();
    expect(screen.getByText('Once Power PC is off, only its power button turns it on.')).toBeInTheDocument();
    // Cancel is where focus starts; each machine's choice is a row of buttons.
    expect(document.activeElement).toHaveTextContent('Cancel');
    fireEvent.click(within(screen.getByRole('radiogroup', { name: 'Power PC' })).getByRole('radio', { name: 'Sleep' }));
    await waitFor(() => {
      const plans = fetchMock.mock.calls.filter(([path]) => path === '/api/v1/power/plan');
      const last = plans[plans.length - 1];
      expect(JSON.parse(String((last?.[1] as RequestInit).body)).choices).toEqual({
        home: 'stop',
        'power-pc': 'sleep',
      });
    });
    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/power/turn-off']));
    expect(calls(fetchMock)).not.toContainEqual(['POST', '/api/v1/power/off']);
  });

  it('offers to move home first when the setting says to ask', async () => {
    stubFetch((path) => (path === '/api/v1/power/plan' ? { ...PLAN, move_to: '', ask_move: 'power-pc' } : undefined));
    open([HOME, { ...POWER, state: 'on' }]);
    expect(await screen.findByRole('checkbox', { name: /Move home to Power PC first/ })).not.toBeChecked();
  });

  it('is the plain warning with only one machine', async () => {
    stubFetch(() => undefined);
    open([HOME]);
    expect(await screen.findByText(/for everyone in the household/)).toBeInTheDocument();
    expect(screen.queryByRole('radiogroup')).toBeNull();
  });
});

describe('a machine’s power card', () => {
  const failedWake: Job = {
    id: 'j9',
    kind: 'lifecycle',
    service_id: 'system:machines',
    action: 'wake',
    actor: 'owner',
    state: 'failed',
    detail: 'Power PC didn’t wake. It may be switched off at the wall.',
    error_code: 'wake_failed',
    created_at: '',
    updated_at: '',
  };

  it('shows the BIOS help after a failed wake, and Test again wakes it', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/machines/power-pc' ? detail() : path === '/api/v1/machines/power-pc/wake' ? JOB : undefined,
    );
    renderWithDashboard(
      <MachinePage id="power-pc" />,
      dashboardData([], { machines: [HOME, POWER], jobs: { ok: true, available: true, jobs: [failedWake] } }),
    );
    expect(await screen.findByText('Power PC didn’t wake')).toBeInTheDocument();
    expect(screen.getByText(/turn on waking by network/)).toBeInTheDocument();
    expect(screen.getByText('Keep it connected by cable to the same router as Home server.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Test again' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/power-pc/wake']));
  });

  it('shows no help when nothing failed', async () => {
    stubFetch((path) => (path === '/api/v1/machines/power-pc' ? detail({ state: 'on' }) : undefined));
    renderWithDashboard(<MachinePage id="power-pc" />, dashboardData([], { machines: [HOME, POWER] }));
    await screen.findByRole('heading', { name: 'Power' });
    expect(screen.queryByText('Power PC didn’t wake')).toBeNull();
  });

  it('posts what Keep awake was set to, and shows a refusal to change how it runs', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/machines/power-pc' && init?.method === 'PATCH')
        return new Response(JSON.stringify({ ok: false, error: 'Power PC can’t be woken over the network.' }), {
          status: 409,
        });
      if (path === '/api/v1/machines/power-pc/keep-awake') return { ok: true, until: 'always' };
      if (path === '/api/v1/machines/power-pc') return detail({ state: 'on' });
      return undefined;
    });
    renderWithDashboard(<MachinePage id="power-pc" />, dashboardData([], { machines: [HOME, POWER] }));
    const pick = async (label: string) => {
      fireEvent.click(await screen.findByRole('button', { name: /^Keep awake/ }));
      fireEvent.click(screen.getByRole('option', { name: label }));
    };
    await pick('Always');
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([path]) => path === '/api/v1/machines/power-pc/keep-awake');
      expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({ until: 'always' });
    });
    await pick('1 hour');
    await waitFor(() => {
      const bodies = fetchMock.mock.calls
        .filter(([path]) => path === '/api/v1/machines/power-pc/keep-awake')
        .map(([, init]) => JSON.parse(String((init as RequestInit).body)));
      expect(bodies).toHaveLength(2);
      expect(Date.parse(bodies[1].until)).toBeGreaterThan(Date.now());
    });
    fireEvent.click(screen.getByRole('radio', { name: 'Always on' }));
    expect(await screen.findByText('Power PC can’t be woken over the network.')).toBeInTheDocument();
  });
});

describe('a machine’s apps and old copies', () => {
  const photos = service('immich', 'Immich', 'optional', { machine: 'power-pc' });
  const data = () => dashboardData([photos], { machines: [HOME, { ...POWER, state: 'on' }] });
  const full = () =>
    detail({
      state: 'on',
      app_list: [{ id: 'immich', name: 'Immich', state: 'running' }],
      old_copies: [{ app: 'nextcloud', bytes: 2 * 1024 ** 3, moved_at: '2026-12-01T10:00:00Z' }],
    });

  it('lists the apps with Move…, and offers to install another here', async () => {
    stubFetch((path) => (path === '/api/v1/machines/power-pc' ? full() : undefined));
    renderWithDashboard(<MachinePage id="power-pc" />, data());
    expect(await screen.findByRole('heading', { name: 'Apps on Power PC' })).toBeInTheDocument();
    expect(screen.getByText('Immich')).toBeInTheDocument();
    expect(screen.getByText('Running')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Actions for Immich' }));
    expect(screen.getByRole('menuitem', { name: 'Move…' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Install an app here' }));
    await waitFor(() => expect(window.location.pathname).toBe('/apps/discover'));
    expect(localStorage.getItem('mu3lab.machine')).toBe('power-pc');
  });

  it('deletes an old copy after a confirm, and shows no card when there is none', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/machines/power-pc'
        ? full()
        : path === '/api/v1/services/nextcloud/old-copy/delete'
          ? JOB
          : undefined,
    );
    renderWithDashboard(<MachinePage id="power-pc" />, data());
    fireEvent.click(await screen.findByRole('button', { name: /Old copies/ }));
    expect(await screen.findByText(/^2\.0 GB · moved /)).toBeInTheDocument();
    expect(screen.getByText(/^1 old copy · 2\.0 GB\. Each goes by itself/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete the old copy of nextcloud' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete old copy' }));
    await waitFor(() =>
      expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/services/nextcloud/old-copy/delete']),
    );
  });

  it('folds the stopped apps behind one row, and offers no install on a machine that isn’t answering', async () => {
    const apps = [
      { id: 'radarr', name: 'Radarr', state: 'stopped' },
      { id: 'immich', name: 'Immich', state: 'running' },
    ];
    stubFetch((path) => (path === '/api/v1/machines/power-pc' ? detail({ state: 'on', app_list: apps }) : undefined));
    renderWithDashboard(<MachinePage id="power-pc" />, data());
    expect(await screen.findByText('Immich')).toBeInTheDocument();
    expect(screen.queryByText('Radarr')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /1 stopped/ }));
    expect(screen.getByText('Radarr')).toBeInTheDocument();
    cleanup();
    forgetApiAnswers();
    stubFetch((path) =>
      path === '/api/v1/machines/power-pc' ? detail({ state: 'offline', app_list: apps }) : undefined,
    );
    renderWithDashboard(<MachinePage id="power-pc" />, data());
    expect(await screen.findByRole('button', { name: 'Install an app here' })).toBeDisabled();
    expect(screen.getByText('Radarr')).toBeInTheDocument();
  });

  it('leaves out Old copies when nothing was left', async () => {
    stubFetch((path) => (path === '/api/v1/machines/power-pc' ? detail({ state: 'on' }) : undefined));
    renderWithDashboard(<MachinePage id="power-pc" />, data());
    await screen.findByRole('heading', { name: 'Apps on Power PC' });
    expect(screen.queryByRole('heading', { name: 'Old copies' })).toBeNull();
  });
});
