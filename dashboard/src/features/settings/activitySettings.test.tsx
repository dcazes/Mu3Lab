import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { AuditEvent, Job } from '../../api';
import { dashboardData, renderWithDashboard } from '../../test/fixtures';
import { ActivitySettings, collapseRuns, type Entry, groupByDay, fixPage } from './ActivitySettings';

afterEach(cleanup);

const now = Date.now();
const iso = (ago: number) => new Date(now - ago).toISOString();
const job = (id: string, state: string, ago: number, action = 'update-agent'): Job =>
  ({
    id,
    kind: 'lifecycle',
    service_id: 'system:machines',
    action,
    state,
    actor: 'machine-upkeep',
    created_at: iso(ago),
    updated_at: iso(ago),
    detail: `${id} detail`,
    step_id: 'complete',
  }) as Job;
const step = (n: number, jobId: string, event: string, ago: number): AuditEvent =>
  ({ id: n, job_id: jobId, actor: 'worker:1', event, detail: `${event} text`, created_at: iso(ago) }) as AuditEvent;

const data = () =>
  dashboardData([], {
    jobs: { ok: true, available: true, jobs: [job('a', 'failed', 1000), job('b', 'succeeded', 2000)] },
    audit: {
      ok: true,
      available: true,
      events: [
        step(1, 'a', 'job.failed', 1000),
        step(2, 'a', 'job.claimed', 1500),
        step(3, 'a', 'job.created', 1600),
        step(4, 'b', 'job.created', 2100),
      ],
    },
  });

describe('Activity', () => {
  it('shows one row per job with its steps behind a disclosure', () => {
    renderWithDashboard(<ActivitySettings />, data());
    expect(screen.getAllByText('Machines · Update agent')).toHaveLength(2);
    expect(screen.getByText('2 actions in the last 7 days · 1 failed, all today')).toBeInTheDocument();
    expect(screen.queryByText(/job.claimed/)).toBeNull();
    const [toggle] = screen.getAllByRole('button', { name: /Steps of/ });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/job\.claimed · job\.claimed text/)).toBeInTheDocument();
  });

  it('Failures only keeps the failed ones', () => {
    renderWithDashboard(<ActivitySettings />, data());
    fireEvent.click(screen.getByRole('button', { name: 'Failures only' }));
    expect(screen.getAllByText('Machines · Update agent')).toHaveLength(1);
    expect(within(screen.getByRole('region', { name: 'Today' })).getByText('Failed')).toBeInTheDocument();
  });

  it('groups entries under Today and Yesterday', () => {
    const day = 86_400_000;
    const groups = groupByDay([{ at: now }, { at: now - 1000 }, { at: now - day }, { at: now - 5 * day }], now);
    expect(groups.map((group) => group.heading).slice(0, 2)).toEqual(['Today', 'Yesterday']);
    expect(groups[0].entries).toHaveLength(2);
    expect(groups).toHaveLength(3);
  });

  it('folds repeats and app stops done together into one row each', () => {
    const entry = (id: string, service: string, action: string, state: string, ago: number): Entry => ({
      kind: 'job',
      at: now - ago,
      job: { ...job(id, state, ago, action), service_id: service },
      steps: [],
    });
    const min = 60_000;
    const rows = collapseRuns([
      entry('1', 'system:machines', 'update-agent', 'failed', min),
      entry('2', 'system:machines', 'update-agent', 'failed', 61 * min),
      entry('3', 'homebox', 'stop', 'succeeded', 70 * min),
      entry('4', 'ollama', 'stop', 'succeeded', 71 * min),
      entry('5', 'wallos', 'stop', 'succeeded', 72 * min),
      entry('6', 'wallos', 'stop', 'succeeded', 200 * min),
    ]);
    expect(rows.map((row) => [row.kind, row.kind === 'one' ? 1 : row.jobs.length])).toEqual([
      ['repeat', 2],
      ['batch', 3],
      ['one', 1],
    ]);
  });

  it('says what the last 7 days held, amber when something failed earlier than today', () => {
    const day = 86_400_000;
    renderWithDashboard(
      <ActivitySettings />,
      dashboardData([], {
        jobs: {
          ok: true,
          available: true,
          jobs: [job('a', 'failed', day + 1000), job('b', 'succeeded', 2000)],
        },
        audit: { ok: true, available: true, events: [] },
      }),
    );
    expect(screen.getByText('2 actions in the last 7 days · 1 failed, all yesterday')).toBeInTheDocument();
  });

  it('points a failure at the page where it can be put right', () => {
    expect(fixPage('provider:nvidia')).toBe('/settings/ai-providers');
    expect(fixPage('system:machines')).toBe('/settings/machines');
    expect(fixPage('immich')).toBe('/apps/immich');
    expect(fixPage('system:cleanup')).toBe('');
  });
});
