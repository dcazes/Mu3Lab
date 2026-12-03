import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { MachineDetail, MachineSummary, MakeHomePlanResponse, MakeHomeStatus } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { MakeHomeOverlay } from '../../shell/MakeHomeOverlay';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { MachinePage } from './MachinePage';
import { MakeHomeDialog } from './MakeHomeDialog';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const GB = 1024 ** 3;
const summary = (id: string, name: string, extra: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'always_on',
  state: 'on',
  state_since: '',
  apps: 1,
  ...extra,
});
const HOME = summary('home', 'Big PC', { is_home: true, role: 'home' });
const detail = (extra: Partial<MachineDetail> = {}): MachineDetail => ({
  ...summary('mini', 'Mini PC'),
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

const plan = (extra: Partial<MakeHomePlanResponse> = {}): MakeHomePlanResponse => ({
  target: 'mini',
  target_name: 'Mini PC',
  old_home: 'home',
  old_name: 'Big PC',
  moves: [
    { kind: 'state', label: 'Mu3Lab’s settings and accounts', bytes: 2 * GB },
    { kind: 'folder', label: 'Passwords (Vaultwarden)', app_id: 'vaultwarden', bytes: GB },
  ],
  total_bytes: 3 * GB,
  stays: [
    { id: 'immich', name: 'Immich' },
    { id: 'jellyfin', name: 'Jellyfin' },
  ],
  drives: [
    { id: '/mnt/big', name: 'Big', mount: '/mnt/big', free_bytes: 900 * GB, problem: '' },
    { id: '/mnt/tiny', name: 'Tiny', mount: '/mnt/tiny', free_bytes: GB, problem: 'Tiny has 1.0 GB free.' },
  ],
  target_free_bytes: 500 * GB,
  backup: { installed: true, folder: '/b', drive_name: 'Games', separate: true, bytes: 80 * GB, choice: '', drive: '' },
  addresses: [
    { id: 'keep', title: 'Keep', detail: 'Phones and bookmarks keep working.' },
    { id: 'target', title: 'Use', detail: 'Everything must be changed by hand.' },
  ],
  address: 'keep',
  keep_name_default: 'mini-pc',
  can_rename: false,
  blockers: [],
  backup_stale: false,
  downtime_seconds: 300,
  ...extra,
});

const calls = (fetchMock: ReturnType<typeof stubFetch>) =>
  fetchMock.mock.calls.map(([path, init]) => [(init as RequestInit | undefined)?.method ?? 'GET', path]);
const next = () => fireEvent.click(screen.getByRole('button', { name: 'Next' }));

describe('the Make home card', () => {
  const show = (machine: MachineDetail, data = dashboardData([], { machines: [HOME, machine] })) => {
    stubFetch((path) => (path === `/api/v1/machines/${machine.id}` ? machine : undefined));
    renderWithDashboard(<MachinePage id={machine.id} />, data);
  };
  it('shows for an administrator on an Always-on machine that is not home', async () => {
    show(detail());
    expect(await screen.findByRole('button', { name: 'Make this the home machine' })).toBeInTheDocument();
  });
  it('stays out of sight for a Sleeps machine, the home machine and members', async () => {
    show(detail({ power: 'sleeps' }));
    await screen.findByRole('heading', { name: 'Power' });
    expect(screen.queryByRole('button', { name: 'Make this the home machine' })).toBeNull();
    cleanup();
    show(detail({ id: 'home', name: 'Big PC', is_home: true, role: 'home' }));
    await screen.findByRole('heading', { name: 'Apps on Big PC' });
    expect(screen.queryByRole('button', { name: 'Make this the home machine' })).toBeNull();
    cleanup();
    show(detail(), member(dashboardData([], { machines: [HOME, detail()] })));
    await screen.findByRole('heading', { name: 'Power' });
    expect(screen.queryByRole('button', { name: 'Make this the home machine' })).toBeNull();
  });
});

describe('the Make home dialog', () => {
  const open = (planFor: (path: string) => unknown, extra?: (path: string, init?: RequestInit) => unknown) => {
    const fetchMock = stubFetch((path, init) => {
      if (path.startsWith('/api/v1/machines/mini/make-home?')) return planFor(path);
      return extra?.(path, init);
    });
    renderWithDashboard(<MakeHomeDialog machine={detail()} onClose={vi.fn()} />, dashboardData([]));
    return fetchMock;
  };

  it('lists what moves and what stays without checkboxes, and asks where the backups go', async () => {
    open(() => plan());
    expect(await screen.findByText('Passwords (Vaultwarden) · 1.0 GB')).toBeInTheDocument();
    expect(screen.getByText('Immich, Jellyfin')).toBeInTheDocument();
    expect(
      screen.getByText(/Move them afterwards from each app’s page if you want them on Mini PC\./),
    ).toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('asks again with the backup choice and the drive picked', async () => {
    const fetchMock = open((path) =>
      plan({ backup: { ...plan().backup, choice: path.includes('backup=copy') ? 'copy' : '' } }),
    );
    fireEvent.click(await screen.findByRole('radio', { name: /Copy them to a drive/ }));
    const drive = await screen.findByRole('combobox', { name: 'Drive for the backups' });
    fireEvent.change(drive, { target: { value: '/mnt/big' } });
    await waitFor(() =>
      expect(calls(fetchMock).map(([, path]) => path)).toContain(
        '/api/v1/machines/mini/make-home?address=keep&backup=copy&backup_drive=%2Fmnt%2Fbig',
      ),
    );
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
  });

  it('grants renaming and shows the answer', async () => {
    const fetchMock = open(
      () => plan({ backup: { ...plan().backup, separate: false } }),
      (path) =>
        path === '/api/v1/machines/make-home/allow-rename'
          ? { allowed: false, message: 'Tailscale said no.' }
          : undefined,
    );
    await screen.findByText('Immich, Jellyfin');
    next();
    expect(screen.getByRole('radio', { name: /Keep the same address/ })).toBeChecked();
    expect(screen.getByLabelText('Name for Big PC in Tailscale')).toHaveValue('mini-pc');
    fireEvent.click(screen.getByRole('button', { name: 'Grant' }));
    expect(await screen.findByText('Tailscale said no.')).toBeInTheDocument();
    expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/machines/make-home/allow-rename']);
  });

  it('lists the blockers and starts a backup', async () => {
    const fetchMock = open(
      () =>
        plan({
          backup: { ...plan().backup, separate: false },
          blockers: ['Nothing was backed up today.'],
          backup_stale: true,
        }),
      (path) => (path === '/api/v1/system/backups/platform' ? { ok: true, detail: 'Backing up.' } : undefined),
    );
    await screen.findByText('Immich, Jellyfin');
    next();
    next();
    expect(screen.getByText('Nothing was backed up today.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Back up now' }));
    expect(await screen.findByText('Backing up.')).toBeInTheDocument();
    expect(calls(fetchMock)).toContainEqual(['POST', '/api/v1/system/backups/platform']);
  });

  it('needs the exact name, then posts the choices and shows an error as the API says it', async () => {
    let refuse = true;
    const fetchMock = open(
      () => plan(),
      (path, init) => {
        if (path !== '/api/v1/machines/mini/make-home' || init?.method !== 'POST') return undefined;
        return refuse
          ? new Response(JSON.stringify({ ok: false, error: 'A task is running.' }), { status: 409 })
          : { state: 'running' };
      },
    );
    fireEvent.click(await screen.findByRole('radio', { name: /Start new backups/ }));
    next();
    fireEvent.click(screen.getByRole('radio', { name: /Use Mini PC’s address/ }));
    next();
    next();
    const start = screen.getByRole('button', { name: 'Make Mini PC the home machine' });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type Mini PC to confirm/), { target: { value: 'Mini' } });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type Mini PC to confirm/), { target: { value: 'mini pc' } });
    fireEvent.click(start);
    expect(await screen.findByText('A task is running.')).toBeInTheDocument();
    refuse = false;
    fireEvent.click(screen.getByRole('button', { name: 'Make Mini PC the home machine' }));
    await waitFor(() => {
      const posts = fetchMock.mock.calls.filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST');
      const post = posts[posts.length - 1];
      expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({
        address: 'target',
        keep_name: '',
        backup: 'new',
        backup_drive: '',
      });
    });
  });
});

describe('the moving overlay', () => {
  const json = (body: unknown) =>
    new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });
  const show = (job: (path: string) => unknown) => {
    stubFetch((path) =>
      path.startsWith('/api/v1/machines/make-home') || path === '/api/v1/power' ? job(path) : undefined,
    );
    render(<MakeHomeOverlay />);
  };
  const running: MakeHomeStatus = {
    state: 'running',
    detail: 'Copying your files',
    target_name: 'Mini PC',
    minutes: 6,
  };

  it('shows the step and the target while the dashboard answers', async () => {
    show(() => json(running));
    expect(await screen.findByText('Moving Mu3Lab to Mini PC')).toBeInTheDocument();
    expect(screen.getByText('Copying your files…')).toBeInTheDocument();
  });

  it('follows the wake page when the dashboard stops, and shows the steps for renaming by hand', async () => {
    show((path) =>
      path === '/api/v1/power'
        ? json({
            state: 'moving',
            wake: true,
            detail: 'Waiting for you to rename the machines.',
            target_name: 'Mini PC',
            steps: ['Rename Big PC to mini-pc-old.'],
          })
        : new Response('<html>', { status: 503 }),
    );
    expect(await screen.findByText('Waiting for you to rename the machines.…')).toBeInTheDocument();
    expect(screen.getByText('Rename Big PC to mini-pc-old.')).toBeInTheDocument();
  });

  it('says why it went back, with Close and Reload', async () => {
    show(() =>
      json({ state: 'rolled_back', error: 'Mu3Lab stayed on Big PC: the copy differed.', target_name: 'Mini PC' }),
    );
    expect(await screen.findByText('Mu3Lab stayed on Big PC: the copy differed.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });

  it('offers the new address when it differs', async () => {
    show(() => json({ state: 'done', target_name: 'Mini PC', address: 'https://mini-pc.tail1.ts.net' }));
    expect(await screen.findByRole('button', { name: 'Open https://mini-pc.tail1.ts.net' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /Code for https:\/\/mini-pc/ })).toBeInTheDocument();
  });
});
