import { cleanup, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { BackupScheduleSection, describe as describeSchedule } from './BackupSchedule';
import { BackupsSettings, pastRuns } from './BackupsSettings';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const weekly = {
  ok: true,
  frequency: 'weekly' as const,
  weekday: 6,
  time: '03:30',
  next_run_at: '2026-10-11T07:30:00+00:00',
  service_running: true,
  problems: [] as string[],
};

function setup(current: Record<string, unknown> = weekly) {
  const puts: unknown[] = [];
  stubFetch((path, init) => {
    if (path !== '/api/v1/system/backups/schedule') return undefined;
    if (init?.method === 'PUT') {
      const body = JSON.parse(String(init.body));
      puts.push(body);
      return { ...weekly, ...body };
    }
    return current;
  });
  renderWithDashboard(<BackupScheduleSection />, dashboardData([]));
  return puts;
}

describe('Backup schedule', () => {
  it('describes each schedule in plain words', () => {
    expect(describeSchedule(weekly)).toBe('Every Sunday at 03:30');
    expect(describeSchedule({ ...weekly, frequency: 'daily' })).toBe('Every day at 03:30');
    expect(describeSchedule({ ...weekly, frequency: '6h' })).toBe('Every 6 hours, from 03:30');
    expect(describeSchedule({ ...weekly, frequency: 'off' })).toBe('Off');
  });

  it('saves a new day and time, and only once something changed', async () => {
    const puts = setup();
    await screen.findByRole('button', { name: 'Day Sunday' });
    expect(screen.queryByRole('button', { name: 'Save schedule' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Day Sunday' }));
    fireEvent.click(screen.getByRole('option', { name: 'Saturday' }));
    fireEvent.change(screen.getByLabelText('Time'), { target: { value: '02:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save schedule' }));
    await vi.waitFor(() => expect(puts).toEqual([{ frequency: 'weekly', weekday: 5, time: '02:00' }]));
  });

  it('warns when scheduled backups are off and hides the day and time', async () => {
    setup({ ...weekly, frequency: 'off', next_run_at: '' });
    expect(await screen.findByText('Scheduled backups are off')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Day/ })).toBeNull();
    expect(screen.queryByLabelText('Time')).toBeNull();
  });

  it('lists backups that did not finish and says when the backup service is down', async () => {
    setup({ ...weekly, service_running: false, problems: ['mealie: Another task is running on Mealie'] });
    expect(await screen.findByText('The backup service is not running')).toBeTruthy();
    expect(screen.getByText('mealie: Another task is running on Mealie')).toBeTruthy();
  });
});

describe('The Backups headline', () => {
  it('names no time until Mu3Lab’s own backup record has answered', () => {
    vi.stubGlobal('fetch', () => new Promise(() => {}));
    const base = dashboardData([service('kopia-ui', 'Kopia backups', 'optional', { group: 'infrastructure' })]);
    const backup = { ...base.system.backup, state: 'verified', last_verified_at: '2026-12-06T08:30:00+00:00' };
    renderWithDashboard(<BackupsSettings />, { ...base, system: { ...base.system, backup } });
    expect(screen.getByText('Looking up the last backup…')).toBeTruthy();
    expect(screen.queryByText(/Last backed up/)).toBeNull();
  });

  it('tells a member when the newest backup finished, not when the drive was checked', () => {
    stubFetch(() => undefined);
    const base = dashboardData([service('kopia-ui', 'Kopia backups', 'optional', { group: 'infrastructure' })]);
    const backup = {
      ...base.system.backup,
      state: 'verified',
      last_verified_at: '2026-12-09T08:30:00+00:00',
      newest_backup_at: '2026-12-06T03:31:00+00:00',
    };
    renderWithDashboard(<BackupsSettings />, {
      ...base,
      identity: { ...base.identity, is_admin: false, role: 'member' },
      system: { ...base.system, backup },
    });
    expect(screen.getByText(/Your files were last backed up/).textContent).toContain(
      new Date('2026-12-06T03:31:00+00:00').toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }),
    );
  });
});

describe('Past backup runs', () => {
  const next = { frequency: 'weekly' as const, next_run_at: '2026-12-13T03:30:00Z' };
  const now = Date.parse('2026-12-10T12:00:00Z');

  it('marks each scheduled week done or missed, from the first recorded backup on', () => {
    const recent = ['2026-11-15T03:40:00Z', '2026-11-22T03:41:00Z', '2026-12-06T09:00:00Z'];
    expect(pastRuns(next, recent, false, now).map((run) => run.state)).toEqual(['ok', 'ok', 'skipped', 'ok']);
  });

  it('calls the latest slot failed when the schedule reports a failure, and draws nothing without a history', () => {
    expect(pastRuns(next, ['2026-11-29T03:40:00Z'], true, now).map((run) => run.state)).toEqual(['ok', 'failed']);
    expect(pastRuns(next, [], false, now)).toEqual([]);
    expect(pastRuns({ ...next, frequency: 'off' }, ['2026-11-29T03:40:00Z'], false, now)).toEqual([]);
  });
});
