import { History } from 'lucide-react';
import { useState } from 'react';
import type { AuditEvent, Job } from '../../api';
import { Card, EmptyState, PageHeader } from '../../components/Layout';
import { humanize, relativeTime } from '../../lib/format';
import { useDashboard } from '../../state/dashboard';
import { JobDialog, JobRow } from '../activity/JobDialog';

type Filter = 'all' | 'jobs' | 'changes' | 'people';

const FILTERS: [Filter, string][] = [
  ['all', 'All'],
  ['jobs', 'Installs & updates'],
  ['changes', 'Changes'],
  ['people', 'People & sign-in'],
];

// Changes about who may use Mu3Lab and how they sign in.
const PEOPLE = /^(people|vault|identity|access|invite)\b/;

type Entry = { kind: 'job'; at: number; job: Job } | { kind: 'change'; at: number; event: AuditEvent };

const time = (value: string | undefined) => {
  const at = Date.parse(value ?? '');
  return Number.isFinite(at) ? at : 0;
};

/**
 * Everything that happened on this Mu3Lab in one list, newest first: installs, updates and other jobs
 * (open one for its steps), and the changes people made (who, what, when). Filters narrow it down.
 */
export function ActivitySettings() {
  const { data } = useDashboard();
  const [filter, setFilter] = useState<Filter>('all');
  const [jobId, setJobId] = useState<string | null>(null);
  const entries: Entry[] = [
    ...(filter === 'all' || filter === 'jobs'
      ? data.jobs.jobs.map((job) => ({ kind: 'job' as const, at: time(job.updated_at || job.created_at), job }))
      : []),
    ...(filter === 'jobs'
      ? []
      : data.audit.events
          .filter((event) => filter !== 'people' || PEOPLE.test(event.event))
          .map((event) => ({ kind: 'change' as const, at: time(event.created_at), event }))),
  ].sort((a, b) => b.at - a.at);
  return (
    <>
      <PageHeader
        title="Activity"
        description="What happened on this Mu3Lab: installs, updates and changes, newest first."
      />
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
      {entries.length ? (
        <Card flush>
          <div className="rows">
            {entries.slice(0, 100).map((entry) =>
              entry.kind === 'job' ? (
                <JobRow key={`job-${entry.job.id}`} job={entry.job} onOpen={() => setJobId(entry.job.id)} />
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
        </Card>
      ) : (
        <EmptyState icon={History} title="Nothing here yet">
          {filter === 'all' ? 'Installs, updates and changes show here as they happen.' : 'Nothing of this kind yet.'}
        </EmptyState>
      )}
      <JobDialog jobId={jobId} onClose={() => setJobId(null)} />
    </>
  );
}
