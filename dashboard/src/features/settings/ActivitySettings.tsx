import { ChevronRight, History } from 'lucide-react';
import { useState } from 'react';
import type { AuditEvent, Job } from '../../api';
import { EmptyState, PageHeader } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { StateBadge } from '../../components/Status';
import { Summary } from '../../components/Viz';
import { humanize, relativeTime } from '../../lib/format';
import { Link } from '../../lib/router';
import { useDashboard } from '../../state/dashboard';
import { JobDialog, useJobSubject } from '../activity/JobDialog';

type Filter = 'all' | 'jobs' | 'changes' | 'people';

const FILTERS: { value: Filter; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'jobs', label: 'Installs & updates' },
  { value: 'changes', label: 'Changes' },
  { value: 'people', label: 'People & sign-in' },
];

const FIX_PAGE: Record<string, string> = {
  provider: '/settings/ai-providers',
  mcp: '/settings/integrations',
  'system:machines': '/settings/machines',
  'system:backup-copy': '/settings/backups',
  'system:backup-location': '/settings/backups',
  'system:storage': '/settings/storage',
  'system:libraries': '/settings/storage',
  'system:imports': '/settings/move-in',
  mu3lab: '/settings/system',
  'core-suite': '/settings/system',
};

/** Where a failed job can be put right: its app's page, or the settings page of what it changed. */
export const fixPage = (serviceId: string) =>
  FIX_PAGE[serviceId] ?? FIX_PAGE[serviceId.split(':')[0]] ?? (isApp(serviceId) ? `/apps/${serviceId}` : '');

// Changes about who may use Mu3Lab and how they sign in.
const PEOPLE = /^(people|vault|identity|access|invite)\b/;

export type Entry =
  { kind: 'job'; at: number; job: Job; steps: AuditEvent[] } | { kind: 'change'; at: number; event: AuditEvent };

type JobEntryData = Extract<Entry, { kind: 'job' }>;
/** One row of the list: a single entry, or several jobs folded into one. */
export type Row = { kind: 'one'; entry: Entry } | { kind: 'repeat' | 'batch'; jobs: JobEntryData[] };

const BATCH_GAP = 5 * 60_000;
const BATCHED = ['start', 'stop'];
const isApp = (serviceId: string) => !serviceId.includes(':');

const compatible = (a: JobEntryData, b: JobEntryData): 'repeat' | 'batch' | null => {
  if (a.job.state !== b.job.state || a.job.action !== b.job.action) return null;
  if (a.job.service_id === b.job.service_id) return 'repeat';
  const together = BATCHED.includes(a.job.action) && isApp(a.job.service_id) && isApp(b.job.service_id);
  return together && a.at - b.at <= BATCH_GAP ? 'batch' : null;
};

/**
 * Folds a newest-first list: the same action with the same result in a row becomes one "N×" row, and app
 * starts or stops that follow each other within a few minutes become one "12 apps stopped" row.
 */
export function collapseRuns(entries: Entry[]): Row[] {
  const rows: Row[] = [];
  for (const entry of entries) {
    const last = rows[rows.length - 1];
    const prev = last && (last.kind === 'one' ? last.entry : last.jobs[last.jobs.length - 1]);
    const kind = entry.kind === 'job' && prev?.kind === 'job' ? compatible(prev, entry) : null;
    if (kind && last?.kind === 'one')
      rows[rows.length - 1] = { kind, jobs: [prev as JobEntryData, entry as JobEntryData] };
    else if (kind && last?.kind === kind) last.jobs.push(entry as JobEntryData);
    else rows.push({ kind: 'one', entry });
  }
  return rows;
}

const time = (value: string | undefined) => {
  const at = Date.parse(value ?? '');
  return Number.isFinite(at) ? at : 0;
};

const startOfDay = (at: number) => {
  const date = new Date(at);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
};

/** Today, Yesterday, then the weekday and date. */
export function dayHeading(at: number, now = Date.now()) {
  const days = Math.round((startOfDay(now) - startOfDay(at)) / 86_400_000);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return new Date(at).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' });
}

/** Consecutive entries (already newest first) under one heading per day. */
export function groupByDay<T extends { at: number }>(entries: T[], now = Date.now()) {
  const groups: { heading: string; entries: T[] }[] = [];
  for (const entry of entries) {
    const heading = dayHeading(entry.at, now);
    const last = groups[groups.length - 1];
    if (last?.heading === heading) last.entries.push(entry);
    else groups.push({ heading, entries: [entry] });
  }
  return groups;
}

const stepLine = (event: AuditEvent) =>
  `${new Date(event.created_at).toLocaleTimeString()}  ${event.actor} · ${event.event} · ${event.detail}`;

function JobEntry({ job, steps, onOpen }: { job: Job; steps: AuditEvent[]; onOpen: (id: string) => void }) {
  const subject = useJobSubject();
  const [open, setOpen] = useState(false);
  const title = `${subject(job.service_id)} · ${humanize(job.action)}`;
  return (
    <div className="activity-entry">
      <div className="row">
        <button
          type="button"
          className="activity-toggle"
          aria-expanded={open}
          aria-label={`Steps of ${title}`}
          onClick={() => setOpen(!open)}
        >
          <ChevronRight className={open ? 'is-open' : undefined} />
        </button>
        <button type="button" className="row-text activity-open" onClick={() => onOpen(job.id)}>
          <b>{title}</b>
          <small>{job.detail || humanize(job.step_id)}</small>
        </button>
        <small className="row-time">{relativeTime(job.updated_at || job.created_at)}</small>
        {job.state === 'failed' && fixPage(job.service_id) && (
          <Link className="link-button" to={fixPage(job.service_id)}>
            Open its page
          </Link>
        )}
        <StateBadge state={job.state} />
      </div>
      {open && (
        <pre className="log activity-steps">
          {steps.length ? [...steps].reverse().map(stepLine).join('\n') : 'No steps recorded.'}
        </pre>
      )}
    </div>
  );
}

const PAST: Record<string, string> = { start: 'started', stop: 'stopped' };
const RESULT: Record<string, string> = { failed: 'failed', succeeded: 'done', cancelled: 'cancelled' };

/** Several jobs folded into one row: "Update agent failed 4×" or "12 apps stopped", the runs behind a disclosure. */
function GroupEntry({
  row,
  steps,
  onOpen,
}: {
  row: Extract<Row, { jobs: JobEntryData[] }>;
  steps: Map<string, AuditEvent[]>;
  onOpen: (id: string) => void;
}) {
  const subject = useJobSubject();
  const [open, setOpen] = useState(false);
  const newest = row.jobs[0].job;
  const oldest = row.jobs[row.jobs.length - 1].job;
  const count = row.jobs.length;
  const title =
    row.kind === 'batch'
      ? `${count} apps ${PAST[newest.action] ?? humanize(newest.action).toLowerCase()}`
      : `${subject(newest.service_id)} · ${humanize(newest.action)} ${RESULT[newest.state] ?? newest.state} ${count}×`;
  const stamp = (job: Job) => relativeTime(job.updated_at || job.created_at);
  return (
    <div className="activity-entry">
      <div className="row">
        <button
          type="button"
          className="activity-toggle"
          aria-expanded={open}
          aria-label={`Runs of ${title}`}
          onClick={() => setOpen(!open)}
        >
          <ChevronRight className={open ? 'is-open' : undefined} />
        </button>
        <span className="row-text">
          <b>{title}</b>
          <small>
            {row.kind === 'batch'
              ? row.jobs.map((entry) => subject(entry.job.service_id)).join(', ')
              : `First ${stamp(oldest)}, last ${stamp(newest)}`}
          </small>
        </span>
        <small className="row-time">{stamp(newest)}</small>
        {newest.state === 'failed' && row.kind === 'repeat' && fixPage(newest.service_id) && (
          <Link className="link-button" to={fixPage(newest.service_id)}>
            Open its page
          </Link>
        )}
        <StateBadge state={newest.state} />
      </div>
      {open && (
        <div className="activity-group-runs">
          {row.jobs.map((entry) => (
            <JobEntry key={entry.job.id} job={entry.job} steps={steps.get(entry.job.id) ?? []} onOpen={onOpen} />
          ))}
        </div>
      )}
    </div>
  );
}

const DAY = 86_400_000;

/** The last seven days, oldest first: what was done and what failed on each, as small bars with day labels. */
function WeekStrip({ days }: { days: { label: string; done: number; failed: number }[] }) {
  const peak = Math.max(1, ...days.map((day) => day.done + day.failed));
  return (
    <ol className="activity-week" aria-label="Actions per day, last 7 days">
      {days.map((day) => (
        <li key={day.label} title={`${day.label}: ${day.done} done, ${day.failed} failed`}>
          <small className="activity-week-count" aria-hidden="true">
            {day.done + day.failed || ''}
          </small>
          <span className="activity-week-bars" aria-hidden="true">
            <i className="is-failed" style={{ height: `${(day.failed / peak) * 100}%` }} />
            <i className="is-done" style={{ height: `${(day.done / peak) * 100}%` }} />
          </span>
          <small>{day.label}</small>
          <span className="sr-only">
            {day.done} done, {day.failed} failed
          </span>
        </li>
      ))}
    </ol>
  );
}

/** The sentence and the week behind it, from every entry of the last 7 days (whatever filter is chosen below). */
export function weekSummary(entries: Entry[], isFailure: (entry: Entry) => boolean, now = Date.now()) {
  const days = Array.from({ length: 7 }, (_, index) => {
    const start = startOfDay(now - (6 - index) * DAY);
    return {
      start,
      label: index === 6 ? 'Today' : new Date(start).toLocaleDateString(undefined, { weekday: 'short' }),
      done: 0,
      failed: 0,
    };
  });
  const failedDays = new Set<number>();
  for (const entry of entries) {
    const day = days.find((item) => entry.at >= item.start && entry.at < item.start + DAY);
    if (!day) continue;
    if (isFailure(entry)) {
      day.failed += 1;
      failedDays.add(day.start);
    } else day.done += 1;
  }
  const total = days.reduce((sum, day) => sum + day.done + day.failed, 0);
  const failed = days.reduce((sum, day) => sum + day.failed, 0);
  const only = failedDays.size === 1 ? [...failedDays][0] : null;
  const when = only === null ? '' : `, all ${dayHeading(only, now).toLowerCase()}`;
  const text = total
    ? `${total} ${total === 1 ? 'action' : 'actions'} in the last 7 days${failed ? ` · ${failed} failed${when}` : ''}`
    : 'Nothing has happened in the last 7 days.';
  const tone: 'gray' | 'green' | 'amber' | 'red' = !total
    ? 'gray'
    : failedDays.has(days[6].start)
      ? 'red'
      : failed
        ? 'amber'
        : 'green';
  return { days, text, tone };
}

/**
 * Everything that happened on this Mu3Lab, newest first, under a heading per day: one row per install,
 * update or other job (its steps behind a disclosure, the full log in a dialog), and the changes people
 * made (who, what, when). Filters narrow it down; "Failures only" keeps what went wrong.
 */
export function ActivitySettings() {
  const { data } = useDashboard();
  const [filter, setFilter] = useState<Filter>('all');
  const [failuresOnly, setFailuresOnly] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);

  const known = new Set(data.jobs.jobs.map((job) => job.id));
  const stepsOf = new Map<string, AuditEvent[]>();
  const seenOrphans = new Set<string>();
  const changes: AuditEvent[] = [];
  for (const event of data.audit.events) {
    if (event.job_id && known.has(event.job_id)) {
      stepsOf.set(event.job_id, [...(stepsOf.get(event.job_id) ?? []), event]);
    } else if (event.job_id) {
      // A job that is no longer listed: its latest step stands for it.
      if (!seenOrphans.has(event.job_id)) changes.push(event);
      seenOrphans.add(event.job_id);
    } else changes.push(event);
  }
  const failedChange = (event: AuditEvent) => /fail/.test(event.event);
  const everything: Entry[] = [
    ...data.jobs.jobs.map((job) => ({
      kind: 'job' as const,
      at: time(job.updated_at || job.created_at),
      job,
      steps: stepsOf.get(job.id) ?? [],
    })),
    ...changes.map((event) => ({ kind: 'change' as const, at: time(event.created_at), event })),
  ];
  const all: Entry[] = [
    ...(filter === 'all' || filter === 'jobs'
      ? data.jobs.jobs.map((job) => ({
          kind: 'job' as const,
          at: time(job.updated_at || job.created_at),
          job,
          steps: stepsOf.get(job.id) ?? [],
        }))
      : []),
    ...(filter === 'jobs'
      ? []
      : changes
          .filter((event) => filter !== 'people' || PEOPLE.test(event.event))
          .map((event) => ({ kind: 'change' as const, at: time(event.created_at), event }))),
  ].sort((a, b) => b.at - a.at);
  const isFailure = (entry: Entry) => (entry.kind === 'job' ? entry.job.state === 'failed' : failedChange(entry.event));
  const entries = (failuresOnly ? all.filter(isFailure) : all).slice(0, 100);
  const groups = groupByDay(entries);

  const week = weekSummary(everything, isFailure);

  return (
    <>
      <PageHeader
        title="Activity"
        description="What happened on this Mu3Lab: installs, updates and changes, newest first."
        help={
          <>
            <p>Every install, update and change on this Mu3Lab is listed here, newest first.</p>
            <p>
              The same action with the same result in a row is folded into one line, and so are apps started or stopped
              together.
            </p>
            <p>Open a line to see each run; Failures only shows what went wrong.</p>
          </>
        }
      />
      <Summary tone={week.tone} picture={<WeekStrip days={week.days} />}>
        {week.text}
      </Summary>
      <div className="activity-filters">
        <Segmented className="activity-filter" label="Show" value={filter} options={FILTERS} onChange={setFilter} />
        <button
          type="button"
          className="btn btn-sm"
          aria-pressed={failuresOnly}
          onClick={() => setFailuresOnly(!failuresOnly)}
        >
          Failures only
        </button>
      </div>
      {groups.length ? (
        groups.map((group) => (
          <section key={group.heading} className="activity-day" aria-label={group.heading}>
            <h2>{group.heading}</h2>
            <div className="activity-list">
              {collapseRuns(group.entries).map((row) =>
                row.kind !== 'one' ? (
                  <GroupEntry key={`group-${row.jobs[0].job.id}`} row={row} steps={stepsOf} onOpen={setJobId} />
                ) : row.entry.kind === 'job' ? (
                  <JobEntry
                    key={`job-${row.entry.job.id}`}
                    job={row.entry.job}
                    steps={row.entry.steps}
                    onOpen={setJobId}
                  />
                ) : (
                  <div className="row" key={`change-${row.entry.event.id}`}>
                    <span className="row-text">
                      <b>{humanize(row.entry.event.event.replace(/\./g, ' '))}</b>
                      <small>
                        {row.entry.event.actor} · {row.entry.event.detail}
                      </small>
                    </span>
                    <small className="row-time">{relativeTime(row.entry.event.created_at)}</small>
                  </div>
                ),
              )}
            </div>
          </section>
        ))
      ) : (
        <EmptyState icon={History} title={failuresOnly ? 'No failures' : 'Nothing here yet'}>
          {failuresOnly
            ? 'Nothing has failed.'
            : filter === 'all'
              ? 'Installs, updates and changes show here as they happen.'
              : 'Nothing of this kind yet.'}
        </EmptyState>
      )}
      <JobDialog jobId={jobId} onClose={() => setJobId(null)} />
    </>
  );
}
