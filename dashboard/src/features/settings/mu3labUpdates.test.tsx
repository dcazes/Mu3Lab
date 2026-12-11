import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Job } from '../../api';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { PowerOverlay, useTurningOff } from '../../shell/PowerOverlay';
import { Mu3LabUpdates, PowerActions } from './SystemSettings';

function TurningOff() {
  return useTurningOff() ? <PowerOverlay /> : null;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const status = (overrides = {}) => ({
  ok: true,
  version: '0.1.0',
  commit: 'a625b8b',
  date: '2026-10-01',
  available: true,
  behind: 2,
  changes: ['Approve Mealie v3.28.0', 'Fix a typo'],
  blocked_reason: '',
  checked_at: 1,
  ...overrides,
});

function setup(update = status(), jobs: Job[] = []) {
  const posts: string[] = [];
  stubFetch((path, init) => {
    if (path.startsWith('/api/v1/system/update') && init?.method === 'POST') {
      posts.push(path);
      return { ok: true, job: { id: 'job', state: 'queued' } };
    }
    if (path.startsWith('/api/v1/system/update')) return update;
    return undefined;
  });
  const data = dashboardData([]);
  data.jobs = { ...data.jobs, jobs };
  renderWithDashboard(<Mu3LabUpdates />, data);
  return posts;
}

const job = (overrides: Partial<Job>): Job => ({
  id: 'job',
  kind: 'update',
  service_id: 'mu3lab',
  action: 'self_update',
  state: 'succeeded',
  actor: 'owner',
  created_at: '',
  updated_at: '',
  detail: '',
  ...overrides,
});

describe('Mu3Lab updates', () => {
  it('lists what changed and updates after confirming', async () => {
    const posts = setup();
    expect(await screen.findByText('Approve Mealie v3.28.0')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Update Mu3Lab' }));
    const dialog = await screen.findByRole('dialog', { name: 'Update Mu3Lab?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Update' }));
    await vi.waitFor(() => expect(posts).toEqual(['/api/v1/system/update']));
  });

  it('sends a copy with its own changes to the terminal', async () => {
    setup(status({ blocked_reason: 'This copy has edited files, so update it from a terminal.' }));
    expect(await screen.findByText('This copy has edited files, so update it from a terminal.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Update Mu3Lab' })).not.toBeInTheDocument();
  });

  it('offers a reload once the update is installed', async () => {
    setup(status({ available: false }), [job({ detail: 'Mu3Lab updated to b1 (2026-10-02).' })]);
    expect(await screen.findByText('Mu3Lab was updated')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });

  it('explains an update that needs administrator access', async () => {
    setup(status(), [job({ state: 'failed', detail: 'This update needs administrator access for: Docker.' })]);
    expect(await screen.findByText('This update needs administrator access for: Docker.')).toBeInTheDocument();
  });

  it('says when an update was undone because the new version did not start', async () => {
    setup(
      status({
        available: false,
        last_update: {
          state: 'rolled_back',
          at: '2026-10-09T20:00:00+00:00',
          detail: 'Mu3Lab v1.0.2 did not start after the restart, so Mu3Lab went back to v1.0.1.',
          from: 'v1.0.1',
          to: 'v1.0.2',
        },
      }),
    );
    expect(await screen.findByText('Mu3Lab went back to v1.0.1')).toBeTruthy();
    expect(screen.getByText(/did not start after the restart/)).toBeTruthy();
  });
});

describe('Restart and Turn off on Settings > System', () => {
  it('says a restart rebuilds the page first when the dashboard’s code changed', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/system/update'
        ? { ok: true, available: false, changes: [], dashboard_outdated: true }
        : path === '/api/v1/system/restart'
          ? { ok: true, message: 'Rebuilding' }
          : undefined,
    );
    renderWithDashboard(<PowerActions />, dashboardData([]));
    fireEvent.click(screen.getByRole('button', { name: 'Restart Mu3Lab' }));
    expect(await screen.findByText(/the page is rebuilt first/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Rebuild and restart' }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path === '/api/v1/system/restart')).toBe(true));
  });

  it('turns Mu3Lab off after a warning, then follows it until the wake page answers', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/power/off'
        ? { ok: true, message: 'Mu3Lab is turning off.' }
        : path === '/api/v1/power'
          ? new Response(JSON.stringify({ state: 'turning_off', step: 'Stopping your apps', done: 4, total: 15 }), {
              headers: { 'Content-Type': 'application/json' },
            })
          : undefined,
    );
    renderWithDashboard(
      <>
        <PowerActions />
        <TurningOff />
      </>,
      dashboardData([]),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Turn off Mu3Lab' }));
    expect(await screen.findByText(/for everyone in the household/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Turn off' }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path === '/api/v1/power/off')).toBe(true));
    expect(await screen.findByText('Stopping your apps… (4 of 15)')).toBeInTheDocument();
  });

  it('is not shown to members', () => {
    stubFetch(() => undefined);
    const data = dashboardData([]);
    renderWithDashboard(<PowerActions />, { ...data, identity: { ...data.identity, is_admin: false, role: 'member' } });
    expect(screen.queryByRole('button', { name: 'Turn off Mu3Lab' })).toBeNull();
  });
});
