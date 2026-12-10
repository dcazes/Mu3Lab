import { Copy } from 'lucide-react';
import { useState } from 'react';
import type { BackupCopy, JobResponse } from '../../api';
import { postApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Callout } from '../../components/Layout';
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
  const [picked, setPicked] = useState<string | null>(null);
  const choices = data?.choices ?? [];
  if (!data || (!choices.length && !data.machine_id)) return null;
  const copying = Boolean(data.job && jobActive(data.job.state));
  const choice = picked ?? (data.machine_id ? `${data.machine_id}|${data.drive || 'main'}` : NONE);
  const options = choices.flatMap((machine) =>
    machine.drives.map((drive) => ({
      value: `${machine.id}|${drive.id}`,
      label: `${displayName(machine.name)}, ${driveLabel(drive.id, drive.name)}: ${bytes(drive.free_bytes)} free`,
      problem: drive.problem,
    })),
  );
  const changed = choice !== (data.machine_id ? `${data.machine_id}|${data.drive || 'main'}` : NONE);
  const save = async () => {
    const [machine = '', drive = ''] = choice ? choice.split('|') : [];
    const saved = await run(
      'save',
      () => putJsonApi<BackupCopy>('/api/v1/system/backups/copy', { machine, drive }),
      machine ? 'Saved. The copy is made after the next backups, or now with Copy now.' : 'No copy is kept now.',
    );
    if (saved) {
      setPicked(null);
      void reload();
    }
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
      <h3 id="backup-copy">Copy on another machine</h3>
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
          <label className="field">
            <span>Keep a copy on</span>
            <select value={choice} onChange={(event) => setPicked(event.target.value)}>
              <option value={NONE}>No copy</option>
              {options.map((option) => (
                <option key={option.value} value={option.value} disabled={Boolean(option.problem)}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <div className="button-row">
            <Button loading={pending === 'save'} disabled={!changed || copying} onClick={() => void save()}>
              Save
            </Button>
            {data.machine_id && (
              <Button
                icon={Copy}
                loading={pending === 'copy'}
                disabled={changed || copying}
                onClick={() => void copyNow()}
              >
                Copy now
              </Button>
            )}
          </div>
        </fieldset>
      </div>
    </section>
  );
}
