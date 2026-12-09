import { Pause, Play, RotateCcw, X } from 'lucide-react';
import { useState } from 'react';
import { type Job, type JobDetailResponse, type JobResponse, postApi } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { StateBadge } from '../../components/Status';
import { humanize, relativeTime } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';

/** A readable subject for a job: the app's name, or its chat integration. */
export function useJobSubject() {
  const { data } = useDashboard();
  return (serviceId: string) => {
    const [kind, id] = serviceId.includes(':') ? serviceId.split(':', 2) : ['', serviceId];
    const service = data.services.services.find((item) => (kind === 'mcp' ? id.startsWith(item.id) : item.id === id));
    if (kind === 'mcp') return `${service?.name || id} chat integration`;
    if (kind === 'provider') return `${humanize(id)} provider`;
    if (serviceId === 'core-suite') return 'Core platform';
    if (serviceId === 'system:machines') return 'Machines';
    if (serviceId === 'mu3lab') return 'Mu3Lab';
    return service?.name || humanize(serviceId);
  };
}

export function JobRow({ job, onOpen, showService = true }: { job: Job; onOpen: () => void; showService?: boolean }) {
  const subject = useJobSubject();
  return (
    <button type="button" className="row row-button" onClick={onOpen}>
      <span className="row-text">
        <b>{showService ? `${subject(job.service_id)} · ${humanize(job.action)}` : humanize(job.action)}</b>
        <small>{job.detail || humanize(job.step_id)}</small>
      </span>
      <small className="row-time">{relativeTime(job.updated_at || job.created_at)}</small>
      <StateBadge state={job.state} />
    </button>
  );
}

export function JobDialog({ jobId, onClose }: { jobId: string | null; onClose: () => void }) {
  // A resumed move is a new job: the dialog follows it.
  const [resumed, setResumed] = useState<{ from: string; id: string } | null>(null);
  const shownId = resumed && resumed.from === jobId ? resumed.id : jobId;
  const detail = useApi<JobDetailResponse>(shownId ? `/api/v1/jobs/${shownId}` : null, {
    interval: (data) => (jobActive(data?.job.state) ? JOB_POLL_MS : 0),
  });
  const { pending, run } = useAction();
  const subject = useJobSubject();
  const job = detail.data?.job;
  // A move can be paused while it copies and resumed later; what was copied is kept.
  const move = job?.action === 'move-app';
  const events = detail.data?.events || [];
  const progress = events.filter((event) => event.event === 'progress').pop()?.detail;
  const act = async (action: 'retry' | 'cancel') => {
    if (!job) return;
    const done = await run(
      action,
      () => postApi<JobResponse>(`/api/v1/jobs/${job.id}/${action}`),
      action === 'retry' ? (move ? 'Move resumed' : 'Retry started') : move ? 'Pausing' : 'Cancelling',
    );
    if (action === 'retry' && done?.job && jobId) setResumed({ from: jobId, id: done.job.id });
    else void detail.reload();
  };
  return (
    <Dialog
      open={Boolean(jobId)}
      onClose={onClose}
      size="lg"
      title={job ? `${subject(job.service_id)} · ${humanize(job.action)}` : 'Job'}
      description={job ? <StateBadge state={job.state} /> : undefined}
      footer={
        job && (
          <>
            {['queued', 'running'].includes(job.state) && (
              <Button icon={move ? Pause : X} loading={pending === 'cancel'} onClick={() => void act('cancel')}>
                {move ? 'Pause move' : 'Cancel job'}
              </Button>
            )}
            {move && job.state === 'cancelled' && (
              <Button variant="primary" icon={Play} loading={pending === 'retry'} onClick={() => void act('retry')}>
                Resume move
              </Button>
            )}
            {['failed', 'waiting_for_confirmation'].includes(job.state) && (
              <Button
                variant="primary"
                icon={RotateCcw}
                loading={pending === 'retry'}
                onClick={() => void act('retry')}
              >
                Retry
              </Button>
            )}
          </>
        )
      }
    >
      {detail.error && <p className="error-text">{detail.error}</p>}
      {job && (
        <>
          <p>{job.detail}</p>
          {progress && jobActive(job.state) && <p className="muted">{progress}</p>}
          {move && job.state === 'cancelled' && (
            <p className="muted">
              What was already copied stays on the other machine; Resume move sends only the rest.
            </p>
          )}
          {job.error_code && <p className="muted">Error code: {job.error_code}</p>}
          <pre className="log">
            {events
              .map((event) => `${new Date(event.created_at).toLocaleTimeString()}  ${event.detail || event.event}`)
              .join('\n') || 'No events recorded.'}
          </pre>
        </>
      )}
    </Dialog>
  );
}
