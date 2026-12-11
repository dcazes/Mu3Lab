import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MachineDetail, MachineSummary } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { BackupsCard } from '../apps/BackupsCard';
import { LostAppActions } from '../apps/LostApp';
import { LibrariesCard } from '../settings/StorageLibraries';
import { SystemSettings } from '../settings/SystemSettings';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { MachinePage } from './MachinePage';

beforeEach(() => window.history.replaceState(null, '', '/'));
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
  power: 'sleeps',
  state: 'on',
  state_since: '',
  apps: 0,
  ...extra,
});
const HOME = summary('home', 'Home server', { is_home: true, role: 'home', power: 'always_on' });
const POWER = summary('power-pc', 'Power PC');
const detail = (extra: Partial<MachineDetail> = {}): MachineDetail => ({
  ...POWER,
  facts: {},
  idle_minutes: 60,
  wake_for_backups: false,
  keep_awake_until: null,
  cannot_remove: '',
  cannot_forget: 'It is still answering.',
  remove_deletes: [],
  ...extra,
});
const calls = (fetchMock: ReturnType<typeof stubFetch>) =>
  fetchMock.mock.calls.map(([path, init]) => [(init as RequestInit | undefined)?.method ?? 'GET', path]);
const JOB = { job: { id: 'j1', state: 'queued', service_id: 'system:machines', action: 'remove', detail: '' } };
const many = () => dashboardData([], { machines: [HOME, POWER] });

describe('removing and forgetting a machine', () => {
  const show = (machine: MachineDetail, extra: (path: string) => unknown = () => undefined) => {
    const fetchMock = stubFetch((path, init) =>
      path === `/api/v1/machines/${machine.id}` && !init?.method
        ? machine
        : path === '/api/v1/jobs/j1'
          ? { job: { ...JOB.job, state: 'succeeded' } }
          : init?.method
            ? JOB
            : extra(path),
    );
    renderWithDashboard(<MachinePage id={machine.id} />, many());
    return fetchMock;
  };

  it('lists the old copies it deletes, removes, and goes back to the list when the job is done', async () => {
    const fetchMock = show(detail({ remove_deletes: ['Immich'] }));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove' }));
    expect(await screen.findByText(/old copies of Immich on it are deleted/)).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['DELETE', '/api/v1/machines/power-pc']));
    fireEvent.click(await screen.findByRole('button', { name: 'Close' }));
    await waitFor(() => expect(window.location.pathname).toBe('/settings/machines'));
  });

  it('disables Remove with the reason, and only offers Forget when it is allowed', async () => {
    show(detail({ cannot_remove: 'Move its apps away first.' }));
    expect(await screen.findByText('Move its apps away first.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Forget' })).toBeNull();
  });

  it('forgets an unreachable machine after explaining what happens to its apps', async () => {
    const fetchMock = show(detail({ state: 'offline', cannot_remove: 'It must be on.', cannot_forget: '' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Forget' }));
    expect(await screen.findByText(/apps become “lost”/)).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Forget' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/power-pc/forget']));
  });
});

describe('Mu3Lab’s old settings', () => {
  it('shows and deletes the old home copy', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/machines/power-pc'
        ? detail({ old_copies: [{ kind: 'home', app: '', bytes: 1024 ** 3, moved_at: '2026-12-01T10:00:00Z' }] })
        : init?.method
          ? JOB
          : undefined,
    );
    renderWithDashboard(<MachinePage id="power-pc" />, many());
    fireEvent.click(await screen.findByRole('button', { name: /Old copies/ }));
    expect(await screen.findByText(/^1\.0 GB · kept /)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete Mu3Lab’s old settings' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete old settings' }));
    await waitFor(() =>
      expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/power-pc/previous-home/delete']),
    );
  });
});

describe('a lost app', () => {
  const lost = service('immich', 'Immich', 'optional', { machine: 'gone', machine_state: 'lost' });
  const plan = (extra = {}) => ({
    app: 'immich',
    name: 'Immich',
    machines: [
      { id: 'home', name: 'Home server', allowed: false, reason: 'Not enough room.' },
      { id: 'power-pc', name: 'Power PC', allowed: true, reason: '' },
    ],
    backup: { id: 's1', time: '2026-12-01T10:00:00Z', version: '', size: 1024 ** 3 },
    ...extra,
  });

  it('restores onto a chosen machine that is allowed', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/machines/lost-apps/immich' ? plan() : init?.method ? JOB : undefined,
    );
    renderWithDashboard(<LostAppActions service={lost} />, dashboardData([lost]));
    fireEvent.click(screen.getByRole('button', { name: 'Restore onto…' }));
    expect(await screen.findByText('Not enough room.')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Home server/ })).toBeDisabled();
    expect(screen.getByRole('radio', { name: /Power PC/ })).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/lost-apps/immich/restore']));
    expect(JSON.parse(String(fetchMock.mock.calls.find(([p]) => p.endsWith('/restore'))?.[1]?.body))).toEqual({
      machine: 'power-pc',
    });
  });

  it('cannot restore without a backup', async () => {
    stubFetch((path) => (path === '/api/v1/machines/lost-apps/immich' ? plan({ backup: null }) : undefined));
    renderWithDashboard(<LostAppActions service={lost} />, dashboardData([lost]));
    fireEvent.click(screen.getByRole('button', { name: 'Restore onto…' }));
    expect(await screen.findByText('Immich has no complete backup to restore.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Restore' })).toBeDisabled();
  });

  it('removes it only after its name is typed', async () => {
    const fetchMock = stubFetch((_path, init) => (init?.method ? JOB : undefined));
    renderWithDashboard(<LostAppActions service={lost} />, dashboardData([lost]));
    fireEvent.click(screen.getByRole('button', { name: 'Remove it' }));
    const remove = within(screen.getByRole('dialog')).getByRole('button', { name: 'Remove it' });
    expect(remove).toBeDisabled();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'immich' } });
    fireEvent.click(remove);
    await waitFor(() => expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/lost-apps/immich/remove']));
  });
});

describe('a library whose machine was forgotten', () => {
  const libraries = {
    ok: true,
    measuring: false,
    drives: [],
    libraries: [
      {
        id: 'media-movies',
        title: 'Movies',
        drive: 'main',
        drive_name: '',
        path: '/srv/mu3lab/media/movies',
        missing: false,
        bytes: 0,
        apps: ['Jellyfin'],
        old: [],
        attention: 'Its machine was removed. Restore it from a backup.',
      },
    ],
  };
  it('offers Restore from backup and Start empty, and keeps Start empty after a refused restore', async () => {
    const fetchMock = stubFetch((path, init) =>
      path === '/api/v1/system/storage/libraries'
        ? libraries
        : path.endsWith('/restore-lost')
          ? new Response(JSON.stringify({ ok: false, error: 'There is no backup of this library.' }), { status: 409 })
          : init?.method
            ? JOB
            : undefined,
    );
    renderWithDashboard(<LibrariesCard />, dashboardData([]));
    expect(await screen.findByText('Its machine was removed. Restore it from a backup.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Restore from backup' }));
    // The refusal's sentence is shown as a toast by useAction; the start-empty way stays open.
    await waitFor(() =>
      expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/system/storage/libraries/media-movies/restore-lost']),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Start empty' }));
    await waitFor(() =>
      expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/system/storage/libraries/media-movies/start-empty']),
    );
  });
});

describe('machines in the update and backup cards', () => {
  it('names each machine’s version and says which is being brought up to date', async () => {
    stubFetch((path) =>
      path === '/api/v1/machines'
        ? {
            ok: true,
            machines: [
              { ...HOME, version: 'v0.2.0', up_to_date: true },
              { ...POWER, version: 'v0.1.0', up_to_date: false },
            ],
          }
        : path.startsWith('/api/v1/system/update')
          ? {
              ok: true,
              version: '0.2.0',
              commit: 'a',
              date: '',
              available: false,
              behind: 0,
              changes: [],
              blocked_reason: '',
            }
          : undefined,
    );
    renderWithDashboard(<SystemSettings />, many());
    // On System's picture: one line per machine with its version.
    expect(await screen.findByText('v0.2.0, up to date')).toBeInTheDocument();
    expect(screen.getByText('Being brought up to date')).toBeInTheDocument();
  });

  it('labels an app’s backups with its machine', async () => {
    const photos = service('immich', 'Immich', 'optional');
    stubFetch((path) =>
      path === '/api/v1/services/immich/backups'
        ? { ok: true, backups: [], readiness: { available: true }, machine_id: 'power-pc', machine: 'Power PC' }
        : undefined,
    );
    renderWithDashboard(<BackupsCard service={photos} />, dashboardData([photos]));
    expect(await screen.findByText('Backed up from Power PC.')).toBeInTheDocument();
  });
});
