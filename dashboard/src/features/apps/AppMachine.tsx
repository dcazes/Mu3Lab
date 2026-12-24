import { useState } from 'react';
import { type JobResponse, postJsonApi, type Service } from '../../api';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { bytes } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';
import { MachineGlyph } from '../machines/machineText';
import { MoveAppDialog } from '../machines/MoveAppDialog';

const AWAY: Record<string, string> = {
  asleep: 'is asleep',
  going_to_sleep: 'is asleep',
  waking: 'is waking up',
  offline: 'isn’t answering',
};

/** Why nothing can be done to the app on its machine right now ("Dak PC isn't answering."), or ''. */
export function awayReason(service: Service): string {
  const state = service.machine_state ?? '';
  if (state === 'lost') return 'Its machine was removed.';
  return AWAY[state] ? `${service.machine_name || 'Its machine'} ${AWAY[state]}.` : '';
}

/** Which machine the app runs on, with Move… for administrators; null while there is only one machine. */
export function RunsOn({ service }: { service: Service }) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const [moving, setMoving] = useState(false);
  const machines = data.machines ?? [];
  const machine = machines.find((item) => item.id === service.machine);
  if (machines.length < 2 || !machine) return null;
  return (
    <span className="inline wrap">
      <b className="inline">
        <MachineGlyph icon={machine.icon} />
        {machine.name}
      </b>
      {isAdmin && (
        <Button size="sm" variant="ghost" onClick={() => setMoving(true)}>
          Move…
        </Button>
      )}
      {moving && <MoveAppDialog service={service} onClose={() => setMoving(false)} />}
    </span>
  );
}

/** What a move left on the old machine, and a way to delete it (the same confirm as a library's old copy). */
export function OldCopy({ service }: { service: Service }) {
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();
  const { data, refresh } = useDashboard();
  const { pending, run } = useAction();
  const [jobId, setJobId] = useState<string | null>(null);
  const copy = service.old_copy;
  if (!copy) return null;
  const here = data.machines?.find((item) => item.id === service.machine)?.name ?? 'its machine';
  const remove = async () => {
    if (
      !(await confirm({
        title: `Delete the old copy of ${service.name}?`,
        description: `The copy on ${copy.machine_name} (${bytes(copy.bytes)}) is deleted for good. ${service.name} itself keeps running on ${here}.`,
        confirmLabel: 'Delete old copy',
        tone: 'danger',
      }))
    )
      return;
    const started = await run('delete-old', () =>
      postJsonApi<JobResponse>(`/api/v1/services/${service.id}/old-copy/delete`, {}),
    );
    if (started) setJobId(started.job.id);
  };
  return (
    <p className="muted inline wrap">
      An old copy is still on {copy.machine_name} ({bytes(copy.bytes)}). It goes by itself two weeks after the move,
      once the app is backed up again.
      {isAdmin && (
        <Button
          size="sm"
          variant="ghost"
          loading={pending === 'delete-old'}
          disabled={Boolean(awayReason(service))}
          title={awayReason(service) || undefined}
          onClick={() => void remove()}
        >
          Delete old copy
        </Button>
      )}
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          void refresh();
        }}
      />
    </p>
  );
}
