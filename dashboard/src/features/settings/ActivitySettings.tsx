import { ChevronRight, History } from 'lucide-react';
import { useState } from 'react';
import type { AuditEvent, Job } from '../../api';
import { EmptyState, PageHeader } from '../../components/Layout';
import { StateBadge } from '../../components/Status';
import { Summary } from '../../components/Viz';
import { humanize, relativeTime } from '../../lib/format';
import { useDashboard } from '../../state/dashboard';
import { JobDialog, useJobSubject } from '../activity/JobDialog';

type Filter = 'all' | 'jobs' | 'changes' | 'people';

const FILTERS: [Filter, string][] = [
  ['all', 'All'],
  ['jobs', 'Installs & updates'],
  ['changes', 'Changes'],
  ['people', 'People & sign-in'],
];

// Changes about who may use Mu3Lab and how they sign in.
const PEOPLE = /^(people|vault|identity|access|invite)\b/;

type Entry =
  { kind: 'job'; at: number; job: Job; steps: AuditEvent[] } | { kind: 'change'; at: number; event: AuditEvent };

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

function JobEntry({ job, steps, onOpen }: { job: Job; steps: AuditEvent[]; onOpen: () => void }) {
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
        <button type="button" className="row-text activity-open" onClick={onOpen}>
          <b>{title}</b>
          <small>{job.detail || humanize(job.step_id)}</small>
        </button>
        <small className="row-time">{relativeTime(job.updated_at || job.created_at)}</small>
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

  const today = all.filter((entry) => dayHeading(entry.at) === 'Today');
  const failedToday = today.filter(isFailure).length;
  const summary = today.length
    ? `${today.length} ${today.length === 1 ? 'action' : 'actions'} today${failedToday ? ` · ${failedToday} failed` : ''}`
    : 'Nothing has happened today.';

  return (
    <>
      <PageHeader
        title="Activity"
        description="What happened on this Mu3Lab: installs, updates and changes, newest first."
      />
      <Summary tone={failedToday ? 'red' : 'green'}>{summary}</Summary>
      <div className="activity-filters">
        <div className="segmented activity-filter" role="radiogroup" aria-label="Show">
          {FILTERS.map(([value, label]) => (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={filter === value}
              onClick={() => setFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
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
            <h3>{group.heading}</h3>
            <div className="activity-list">
              {group.entries.map((entry) =>
                entry.kind === 'job' ? (
                  <JobEntry
                    key={`job-${entry.job.id}`}
                    job={entry.job}
                    steps={entry.steps}
                    onOpen={() => setJobId(entry.job.id)}
                  />
                ) : (
                  <div className="row" key={`change-${entry.event.id}`}>
                    <span className="row-text">
                      <b>{humanize(entry.event.event.replace(/\./g, ' '))}</b>
                      <small>
                        {entry.event.actor} · {entry.event.detail}
                      </small>
                    </span>
                    <small className="row-time">{relativeTime(entry.event.created_at)}</small>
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
