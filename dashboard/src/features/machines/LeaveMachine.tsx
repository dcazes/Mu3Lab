import { useState } from 'react';
import { api, deleteApi, type JobDetailResponse, type JobResponse, type MachineDetail, postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { navigate } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';
import { displayName } from './machineText';

/**
 * Remove a machine that is on and empty (its old copies are deleted first, as the confirm lists),
 * or forget one that is gone for good. Both follow the job, then go back to the machines list.
 */
export function LeaveMachineCard({ machine }: { machine: MachineDetail }) {
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();
  const { refresh } = useDashboard();
  const { pending, run } = useAction();
  const [jobId, setJobId] = useState<string | null>(null);
  if (!isAdmin || machine.is_home || machine.state === 'joining') return null;
  const deletes = machine.remove_deletes ?? [];
  const start = async (action: 'remove' | 'forget') => {
    const ok = await confirm(
      action === 'remove'
        ? {
            title: `Remove ${displayName(machine.name)}?`,
            description: (
              <>
                Mu3Lab stops using {displayName(machine.name)} and takes its link away.
                {deletes.length > 0 && ` The old copies of ${deletes.join(', ')} on it are deleted for good.`} To remove
                Mu3Lab from the computer itself, run <code>./uninstall.sh</code> there.
              </>
            ),
            confirmLabel: 'Remove',
            tone: 'danger',
          }
        : {
            title: `Forget ${displayName(machine.name)}?`,
            description: `Mu3Lab drops ${displayName(machine.name)} without contacting it. Its apps become “lost” and can be restored from a backup onto another machine. Media libraries on it come back to the home machine, to be restored from a backup or started empty.`,
            confirmLabel: 'Forget',
            tone: 'danger',
          },
    );
    if (!ok) return;
    const id = encodeURIComponent(machine.id);
    const started = await run(action, () =>
      action === 'remove'
        ? deleteApi<JobResponse>(`/api/v1/machines/${id}`)
        : postJsonApi<JobResponse>(`/api/v1/machines/${id}/forget`, {}),
    );
    if (started) setJobId(started.job.id);
  };
  const closed = async () => {
    const id = jobId;
    setJobId(null);
    void refresh();
    const job = id ? await api<JobDetailResponse>(`/api/v1/jobs/${id}`).catch(() => null) : null;
    if (job?.job.state === 'succeeded') navigate('/settings/machines');
  };
  return (
    <div className="danger-row">
      <div>
        <h3>Remove this machine</h3>
        <p>
          Remove deletes Mu3Lab from the machine and needs it on. Forget only drops it from this list and leaves its
          files.
        </p>
        {machine.cannot_remove && <p>{machine.cannot_remove}</p>}
      </div>
      <div className="machine-actions">
        <Button
          variant="danger"
          disabled={Boolean(machine.cannot_remove)}
          loading={pending === 'remove'}
          onClick={() => void start('remove')}
        >
          Remove
        </Button>
        {!machine.cannot_forget && (
          <Button className="btn-danger-outline" loading={pending === 'forget'} onClick={() => void start('forget')}>
            Forget
          </Button>
        )}
      </div>
      <JobDialog jobId={jobId} onClose={() => void closed()} />
    </div>
  );
}
