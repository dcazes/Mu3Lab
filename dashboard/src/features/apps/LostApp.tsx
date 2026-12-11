import { useState } from 'react';
import { type JobResponse, type LostAppPlan, postJsonApi, type Service } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { bytes } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';

function RestoreOntoDialog({
  service,
  onClose,
  started,
}: {
  service: Service;
  onClose: () => void;
  started: (id: string) => void;
}) {
  const plan = useApi<LostAppPlan>(`/api/v1/machines/lost-apps/${encodeURIComponent(service.id)}`);
  const { pending, run } = useAction();
  const [chosen, setChosen] = useState('');
  const data = plan.data;
  const machine = chosen || data?.machines.find((item) => item.allowed)?.id || '';
  const restore = async () => {
    const result = await run('restore', () =>
      postJsonApi<JobResponse>(`/api/v1/machines/lost-apps/${encodeURIComponent(service.id)}/restore`, { machine }),
    );
    if (result) started(result.job.id);
  };
  const backup = data?.backup;
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Restore ${service.name} onto…`}
      description={
        backup
          ? `Its newest backup is from ${new Date(backup.time).toLocaleString()}${backup.size ? ` (${bytes(backup.size)})` : ''}.`
          : data
            ? `${service.name} has no complete backup to restore.`
            : undefined
      }
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            disabled={!machine || !backup}
            loading={pending === 'restore'}
            onClick={() => void restore()}
          >
            Restore
          </Button>
        </>
      }
    >
      {plan.error && <p className="error-text">{plan.error}</p>}
      {data && (
        <fieldset className="field">
          <legend>Onto which machine</legend>
          {data.machines.map((item) => (
            <label className="radio-row" key={item.id}>
              <input
                type="radio"
                name="machine"
                disabled={!item.allowed}
                checked={machine === item.id}
                onChange={() => setChosen(item.id)}
              />
              <span>
                <b>{item.name}</b>
                {item.reason && <small>{item.reason}</small>}
              </span>
            </label>
          ))}
        </fieldset>
      )}
    </Dialog>
  );
}

function RemoveLostDialog({
  service,
  onClose,
  started,
}: {
  service: Service;
  onClose: () => void;
  started: (id: string) => void;
}) {
  const { pending, run } = useAction();
  const [typed, setTyped] = useState('');
  const remove = async () => {
    const result = await run('remove', () =>
      postJsonApi<JobResponse>(`/api/v1/machines/lost-apps/${encodeURIComponent(service.id)}/remove`, {
        confirm: typed.trim(),
      }),
    );
    if (result) started(result.job.id);
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Remove ${service.name}?`}
      description={`${service.name} is taken off this Mu3Lab. Its data on the lost machine can’t be reached; its backups are kept.`}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="danger"
            disabled={typed.trim().toLowerCase() !== service.name.toLowerCase()}
            loading={pending === 'remove'}
            onClick={() => void remove()}
          >
            Remove it
          </Button>
        </>
      }
    >
      <label className="field">
        <span>
          Type <strong>{service.name}</strong> to confirm
        </span>
        <input autoComplete="off" data-autofocus value={typed} onChange={(event) => setTyped(event.target.value)} />
      </label>
    </Dialog>
  );
}

/** For an app whose machine was removed or forgotten: restore it from a backup onto another machine, or remove it. */
export function LostAppActions({ service }: { service: Service }) {
  const { refresh } = useDashboard();
  const [dialog, setDialog] = useState<'restore' | 'remove' | ''>('');
  const [jobId, setJobId] = useState<string | null>(null);
  return (
    <span className="inline wrap">
      <Button variant="primary" onClick={() => setDialog('restore')}>
        Restore onto…
      </Button>
      <Button onClick={() => setDialog('remove')}>Remove it</Button>
      {dialog === 'restore' && (
        <RestoreOntoDialog
          service={service}
          onClose={() => setDialog('')}
          started={(id) => {
            setDialog('');
            setJobId(id);
          }}
        />
      )}
      {dialog === 'remove' && (
        <RemoveLostDialog
          service={service}
          onClose={() => setDialog('')}
          started={(id) => {
            setDialog('');
            setJobId(id);
          }}
        />
      )}
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          void refresh();
        }}
      />
    </span>
  );
}
