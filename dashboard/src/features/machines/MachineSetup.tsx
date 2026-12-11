import { Loader2 } from 'lucide-react';
import type { JobResponse, MachineView } from '../../api';
import { deleteApi, postApi } from '../../api/client';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { jobActive } from '../../lib/jobs';
import { useAction } from '../../lib/useAction';
import { displayName } from './machineText';

/** What the Remove confirm says; the same words wherever a failed computer can be removed. */
export function useRemoveMachine(onQueued: () => void) {
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const remove = async (machine: MachineView) => {
    if (
      !(await confirm({
        title: `Remove ${displayName(machine.name)}?`,
        description: `This undoes what Mu3Lab set up for ${displayName(machine.name)}. Nothing else on that computer is touched.`,
        confirmLabel: 'Remove',
        tone: 'danger',
      }))
    )
      return false;
    const done = await run(
      `remove-${machine.id}`,
      () => deleteApi<JobResponse>(`/api/v1/machines/${encodeURIComponent(machine.id)}`),
      `Removing ${displayName(machine.name)}. Once it's gone you can run the join command on it again with a new code.`,
    );
    if (done) onQueued();
    return Boolean(done);
  };
  return { remove, pending };
}

/**
 * A computer that joined but isn't set up: progress while its job runs, otherwise why it stopped,
 * with Try again and Remove. The machine list carries the job (`MachineView.setup`).
 */
export function MachineSetupStatus({ machine, onChange }: { machine: MachineView; onChange: () => void }) {
  const { pending, run } = useAction();
  const { remove, pending: removing } = useRemoveMachine(onChange);
  const job = machine.setup;
  if (machine.state !== 'joining') return null;
  if (job && jobActive(job.state)) {
    return (
      <p className="machine-progress" role="status">
        <Loader2 className="spin" aria-hidden="true" />
        {job.action === 'remove'
          ? `Removing ${displayName(machine.name)}…`
          : `Setting up ${displayName(machine.name)}…`}
      </p>
    );
  }
  const retry = async () => {
    if (
      await run(`retry-${machine.id}`, () =>
        postApi<JobResponse>(`/api/v1/machines/${encodeURIComponent(machine.id)}/retry-setup`),
      )
    )
      onChange();
  };
  const sentence = job?.detail || `Setting up ${displayName(machine.name)} didn't finish.`;
  return (
    <div className="machine-failed" role="alert">
      <p className="error-text">{sentence}</p>
      <div className="machine-actions">
        {job?.action !== 'remove' && (
          <Button size="sm" variant="primary" loading={pending === `retry-${machine.id}`} onClick={() => void retry()}>
            Try again
          </Button>
        )}
        <Button
          size="sm"
          variant="danger"
          loading={removing === `remove-${machine.id}`}
          onClick={() => void remove(machine)}
        >
          Remove
        </Button>
      </div>
    </div>
  );
}
