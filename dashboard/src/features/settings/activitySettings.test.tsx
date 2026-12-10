import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { AuditEvent, Job } from '../../api';
import { dashboardData, renderWithDashboard } from '../../test/fixtures';
import { ActivitySettings, groupByDay } from './ActivitySettings';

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
    expect(screen.getByText('2 actions today · 1 failed')).toBeInTheDocument();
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
});
