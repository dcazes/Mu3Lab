import { Copy } from 'lucide-react';
import type { BackupCopy, JobResponse } from '../../api';
import { postApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Callout } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { toastUndo } from '../../lib/undo';
import { bytes } from '../../lib/format';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';
import { useAction } from '../../lib/useAction';
import { type ApiState, useApi } from '../../lib/useApi';
import { displayName } from '../machines/machineText';
import { driveLabel } from './StorageLibraries';

const NONE = '';

/**
 * A second copy of the backups on another machine (ctl/backup/second_copy.py): made after each
 * backup run, so losing either computer still leaves a full set of backups on the other.
 */
export function useBackupCopy() {
  return useApi<BackupCopy>('/api/v1/system/backups/copy', {
    interval: (latest) => (latest?.job && jobActive(latest.job.state) ? JOB_POLL_MS : 0),
  });
}

export function BackupCopySection({ source }: { source?: ApiState<BackupCopy> }) {
  const own = useBackupCopy();
  const { data, reload } = source ?? own;
  const { pending, run } = useAction();
  const choices = data?.choices ?? [];
  if (!data || (!choices.length && !data.machine_id)) return null;
  const copying = Boolean(data.job && jobActive(data.job.state));
  const choice = data.machine_id ? `${data.machine_id}|${data.drive || 'main'}` : NONE;
  const options = choices.flatMap((machine) =>
    machine.drives.map((drive) => ({
      value: `${machine.id}|${drive.id}`,
      label: `${displayName(machine.name)}, ${driveLabel(drive.id, drive.name)}: ${bytes(drive.free_bytes)} free`,
      problem: drive.problem,
    })),
  );
  // One choice, saved at once; Undo puts the previous one back.
  const save = async (next: string, undo = true) => {
    const [machine = '', drive = ''] = next ? next.split('|') : [];
    const saved = await run('save', () => putJsonApi<BackupCopy>('/api/v1/system/backups/copy', { machine, drive }));
    if (!saved) return;
    void reload();
    if (undo)
      toastUndo(
        machine ? 'Saved. The copy is made after the next backups, or now with Copy now.' : 'No copy is kept now.',
        () => void save(choice, false),
        'backup-copy',
      );
  };
  const copyNow = async () => {
    const started = await run(
      'copy',
      () => postApi<JobResponse>('/api/v1/system/backups/copy/run'),
      'Copying the backups. The first copy takes a while.',
    );
    if (started) void reload();
  };
  return (
    <section className="card-section" aria-labelledby="backup-copy">
      <h2 id="backup-copy">Copy on another machine</h2>
      <p className="muted">
        After each backup, Mu3Lab copies all of them to another of your computers and checks the copy there.
      </p>
      {copying && data.job && (
        <Callout tone="info" title="Copying the backups">
          {data.job.detail}
        </Callout>
      )}
      {!copying && data.machine_id && !data.last_ok && (
        <Callout tone="warning" title="The last copy did not finish">
          {data.detail} The copy made before stays as it was.
        </Callout>
      )}
      {!copying && data.behind && (
        <Callout tone="warning" title="The copy is behind">
          It is more than a week older than your newest backups. Check that {displayName(data.machine ?? '')} is on.
        </Callout>
      )}
      <div className="form schedule-form">
        <fieldset disabled={copying} className="plain-fieldset">
          <Picker
            label="Keep a copy on"
            value={choice}
            options={[
              { value: NONE, label: 'No copy' },
              ...options.map((option) => ({ ...option, detail: option.problem, disabled: Boolean(option.problem) })),
            ]}
            onChange={(next) => void save(next)}
            disabled={copying || pending === 'save'}
          />
          {data.machine_id && (
            <div className="button-row">
              <Button icon={Copy} loading={pending === 'copy'} disabled={copying} onClick={() => void copyNow()}>
                Copy now
              </Button>
            </div>
          )}
        </fieldset>
      </div>
    </section>
  );
}
