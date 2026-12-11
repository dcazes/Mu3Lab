import { AlertTriangle, Loader2 } from 'lucide-react';
import { useState } from 'react';
import {
  type JobResponse,
  type MachinesResponse,
  type MachineView,
  type MoveLibrary,
  type MovePlanResponse,
  postJsonApi,
  type Service,
} from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { Link } from '../../lib/router';
import { bytes } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';
import { displayName, freeBytes, MachineGlyph, STATE } from './machineText';

/** Why a machine can't be picked, as the list shows it ('' when it can). */
function unavailable(machine: MachineView, current: string) {
  if (machine.id === current) return 'Runs it now';
  if (machine.state === 'on') return '';
  if (machine.state === 'asleep' || machine.state === 'going_to_sleep') return 'Wake it to move here';
  return STATE[machine.state]?.label ?? machine.state;
}

const minutes = (seconds: number) => {
  const count = Math.max(1, Math.ceil(seconds / 60));
  return `about ${count} minute${count === 1 ? '' : 's'}`;
};

/** The drive a library goes to: the person's pick, else the one the plan suggests. */
const driveOf = (library: MoveLibrary, picked: Record<string, string>) => picked[library.id] ?? library.default_drive;

/**
 * Move an app, with its data and what goes with it, to another machine. Choosing a machine asks the
 * server what the move would copy and change; each library that moves with the app gets a drive to
 * pick on the new machine. Blockers disable the button; Move starts the job and shows its progress.
 */
export function MoveAppDialog({ service, onClose }: { service: Service; onClose: () => void }) {
  const { data, refresh } = useDashboard();
  const machines = useApi<MachinesResponse>('/api/v1/machines');
  const { pending, run } = useAction();
  const [target, setTarget] = useState('');
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [jobId, setJobId] = useState<string | null>(null);
  const plan = useApi<MovePlanResponse>(
    target ? `/api/v1/services/${service.id}/move-plan?machine=${encodeURIComponent(target)}` : null,
  );
  const chosen = machines.data?.machines.find((machine) => machine.id === target);
  // A plan left from the machine picked before never shows against the one picked now.
  const current = plan.data && plan.data.target === target ? plan.data : null;
  const names = new Map(data.services.services.map((item) => [item.id, item.name]));
  const libraryBytes = current?.libraries.reduce((sum, library) => sum + library.bytes, 0) ?? 0;
  const blockers = current?.blockers ?? [];
  const waiting = Boolean(target) && !current && !plan.error;

  const pick = (id: string) => {
    setTarget(id);
    setPicked({});
  };
  const start = async () => {
    if (!current || !chosen) return;
    const libraries = Object.fromEntries(current.libraries.map((library) => [library.id, driveOf(library, picked)]));
    const started = await run('move', () =>
      postJsonApi<JobResponse>(`/api/v1/services/${service.id}/move`, { machine: target, libraries }),
    );
    if (started) setJobId(started.job.id);
  };
  const finish = () => {
    void refresh();
    onClose();
  };

  if (jobId) return <JobDialog jobId={jobId} onClose={finish} />;
  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title={`Move ${service.name} to another machine`}
      description="Its data is copied first and checked against the original. Nothing is deleted from the old machine."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            loading={pending === 'move'}
            disabled={!current || blockers.length > 0 || Boolean(pending)}
            onClick={() => void start()}
          >
            {chosen ? `Move to ${displayName(chosen.name)}` : 'Move'}
          </Button>
        </>
      }
    >
      <fieldset className="field move-machines">
        <legend>Machine</legend>
        {machines.error && <p className="error-text">{machines.error}</p>}
        {machines.data?.machines.map((machine) => {
          const reason = unavailable(machine, service.machine ?? '');
          const free = freeBytes(machine);
          const gpu = machine.facts.gpu_kind !== 'cpu' && machine.facts.gpu_name ? machine.facts.gpu_name : '';
          return (
            <label className="radio-row" key={machine.id}>
              <input
                type="radio"
                name="move-machine"
                checked={target === machine.id}
                disabled={Boolean(reason)}
                onChange={() => pick(machine.id)}
              />
              <span>
                <b className="inline">
                  <MachineGlyph icon={machine.icon} />
                  {displayName(machine.name)}
                </b>
                <small>
                  {[reason || STATE[machine.state]?.label || machine.state, free ? `${bytes(free)} free` : '', gpu]
                    .filter(Boolean)
                    .join(' · ')}
                </small>
              </span>
            </label>
          );
        })}
        {machines.data && !machines.data.machines.some((machine) => !unavailable(machine, service.machine ?? '')) && (
          <p className="muted">
            No other machine can take it now. <Link to="/settings/machines">Machines</Link> says why and how to wake
            one.
          </p>
        )}
      </fieldset>
      {waiting && (
        <p className="muted inline">
          <Loader2 className="spin" /> Counting what would move. Large libraries take a little while.
        </p>
      )}
      {plan.error && <p className="error-text">{plan.error}</p>}
      {current && (
        <div className="move-plan">
          {blockers.length > 0 && (
            <Callout tone="danger" icon={AlertTriangle} title={`${service.name} can't move there yet`}>
              {blockers.map((blocker) => (
                <span key={blocker} className="move-line">
                  {blocker}
                </span>
              ))}
            </Callout>
          )}
          <dl className="facts">
            {current.group.length > 1 && (
              <div>
                <dt>Moves with it</dt>
                <dd>
                  {current.group
                    .filter((id) => id !== service.id)
                    .map((id) => names.get(id) ?? id)
                    .join(', ')}
                </dd>
              </div>
            )}
            <div>
              <dt>Data to copy</dt>
              <dd>
                {bytes(current.total_bytes)}
                {current.total_bytes > 0 &&
                  ` (${[
                    ...current.libraries.map((library) => `${library.title} ${bytes(library.bytes)}`),
                    `settings and databases ${bytes(Math.max(0, current.total_bytes - libraryBytes))}`,
                  ].join(', ')})`}
              </dd>
            </div>
            <div>
              <dt>Unavailable for</dt>
              <dd>{minutes(current.downtime_seconds)}, near the end.</dd>
            </div>
          </dl>
          {current.libraries.length > 0 && (
            <section className="move-libraries" aria-label="Libraries">
              <h3>Libraries</h3>
              <p className="muted">
                A library goes with its apps. Settings and databases always go to Mu3Lab’s own folder on{' '}
                {chosen ? displayName(chosen.name) : 'the new machine'}.
              </p>
              {current.libraries.map((library) => {
                const drive = driveOf(library, picked);
                const choice = library.choices.find((item) => item.id === drive);
                return (
                  <div className="move-library" key={library.id}>
                    <div className="move-library-head">
                      <span>
                        <b>{library.title}</b>
                        <small>
                          {bytes(library.bytes)} · now on {library.drive_name} of {displayName(library.machine_name)}
                        </small>
                      </span>
                      <Picker
                        label={`Drive for ${library.title}`}
                        hideLabel
                        value={drive}
                        options={library.choices.map((item) => ({
                          value: item.id,
                          label: item.name,
                          detail: [item.free_bytes != null && `${bytes(item.free_bytes)} free`, item.reason]
                            .filter(Boolean)
                            .join(' · '),
                          disabled: !item.allowed,
                        }))}
                        onChange={(value) => setPicked({ ...picked, [library.id]: value })}
                      />
                    </div>
                    <small className={choice && !choice.allowed ? 'error-text' : 'muted'}>
                      {choice && !choice.allowed
                        ? choice.reason
                        : drive === library.default_drive
                          ? library.default_reason
                          : ''}
                    </small>
                  </div>
                );
              })}
            </section>
          )}
          {current.warnings.length > 0 && (
            <ul className="move-warnings">
              {current.warnings.map((warning) => (
                <li key={warning}>
                  <AlertTriangle aria-hidden="true" />
                  {warning}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Dialog>
  );
}
