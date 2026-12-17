import { AlertTriangle, Loader2 } from 'lucide-react';
import { useState } from 'react';
import { type BackupStarted, type MachineDetail, type MakeHomePlanResponse, postApi, postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { bytes, errorText } from '../../lib/format';
import { useApi } from '../../lib/useApi';
import { useIsAdmin } from '../../state/dashboard';
import { showMoving } from '../../shell/MakeHomeOverlay';
import { displayName } from './machineText';

const STEPS = ['What moves', 'Confirm'];

/** On a machine that isn't home: the way to move home to it, for a while or for good (plan 16.6). */
export function MakeHomeCard({ machine }: { machine: MachineDetail }) {
  const [open, setOpen] = useState(false);
  if (!useIsAdmin() || machine.is_home || machine.state !== 'on') return null;
  return (
    <>
      <div className="danger-row">
        <div>
          <h3>Home machine</h3>
          <p>
            Move Mu3Lab’s sign-in, vault and settings to {displayName(machine.name)}. Your other apps keep running where
            they are, and the address stays the same when Mu3Lab may rename machines in Tailscale.
          </p>
        </div>
        <Button onClick={() => setOpen(true)}>Move home to {displayName(machine.name)}</Button>
      </div>
      {open && <MakeHomeDialog machine={machine} onClose={() => setOpen(false)} />}
    </>
  );
}

const minutes = (seconds: number) => {
  const count = Math.max(1, Math.ceil(seconds / 60));
  return `about ${count} minute${count === 1 ? '' : 's'}`;
};

/**
 * Move home to a machine, in two steps: what moves and what stays (and whether it becomes the usual
 * home), then the checks with a one-line recap and typing the machine's name to confirm. Starting it hands the screen to the
 * moving overlay. The address follows by itself (renamed machines) or is the new home's own.
 */
export function MakeHomeDialog({ machine, onClose }: { machine: MachineDetail; onClose: () => void }) {
  const [step, setStep] = useState(0);
  const [backup, setBackup] = useState('');
  const [drive, setDrive] = useState('');
  const [usual, setUsual] = useState(false);
  const [backingUp, setBackingUp] = useState('');
  const [typed, setTyped] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const query = new URLSearchParams({ usual: String(usual) });
  if (backup) query.set('backup', backup);
  if (backup === 'copy' && drive) query.set('backup_drive', drive);
  const found = useApi<MakeHomePlanResponse>(`/api/v1/machines/${encodeURIComponent(machine.id)}/make-home?${query}`, {
    // After "Back up now", look again until the backup counts.
    interval: (data) => (backingUp && data?.backup_stale ? 10_000 : 0),
  });
  // Keep drawing the last plan while a new one loads, so a choice doesn't blank the dialog.
  const [last, setLast] = useState<MakeHomePlanResponse | null>(null);
  if (found.data && found.data !== last) setLast(found.data);
  const plan = found.data ?? last;

  const attempt = async (key: string, work: () => Promise<void>) => {
    setBusy(key);
    setError('');
    try {
      await work();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy('');
    }
  };
  const backUpNow = () =>
    attempt('backup', async () => {
      const started = await postApi<BackupStarted>('/api/v1/system/backups/platform');
      setBackingUp(started.detail);
      await found.reload();
    });
  const start = () =>
    attempt('start', async () => {
      await postJsonApi(`/api/v1/machines/${encodeURIComponent(machine.id)}/make-home`, {
        address: plan?.can_rename ? 'keep' : 'target',
        backup: usual ? backup : '',
        backup_drive: usual && backup === 'copy' ? drive : '',
        usual,
      });
      showMoving();
      onClose();
    });

  const separate = Boolean(usual && plan?.backup.installed && plan.backup.separate);
  const problems = [
    step === 0 && separate && !backup && 'Choose where the backups go.',
    step === 0 && separate && backup === 'copy' && !drive && 'Choose a drive for the backups.',
  ].filter(Boolean);
  const blockers = plan?.blockers ?? [];
  const confirmed = [machine.name, displayName(machine.name)].some(
    (name) => typed.trim().toLowerCase() === name.toLowerCase(),
  );
  const last_step = step === STEPS.length - 1;

  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title={`Move home to ${displayName(machine.name)}`}
      description={`Step ${step + 1} of ${STEPS.length}: ${STEPS[step]}`}
      footer={
        <>
          <Button onClick={step ? () => setStep(step - 1) : onClose}>{step ? 'Back' : 'Cancel'}</Button>
          {last_step ? (
            <Button
              variant="danger"
              loading={busy === 'start'}
              disabled={!plan || blockers.length > 0 || !confirmed || Boolean(busy)}
              onClick={() => void start()}
            >
              Move home to {displayName(machine.name)}
            </Button>
          ) : (
            <Button variant="primary" disabled={!plan || problems.length > 0} onClick={() => setStep(step + 1)}>
              Next
            </Button>
          )}
        </>
      }
    >
      {!plan && !found.error && (
        <p className="muted inline">
          <Loader2 className="spin" /> Counting what would move. This can take a little while.
        </p>
      )}
      {found.error && !plan && <p className="error-text">{found.error}</p>}
      {plan && step === 0 && (
        <div className="move-plan">
          <h3>Moves to {plan.target_name}</h3>
          <ul className="machine-steps">
            {plan.moves.map((move) => (
              <li key={`${move.kind}-${move.app_id}-${move.label}`}>
                {move.label} · {bytes(move.bytes)}
              </li>
            ))}
          </ul>
          <p className="muted">
            {bytes(plan.total_bytes)} in all, with {bytes(plan.target_free_bytes)} free on {plan.target_name}. Mu3Lab is
            unavailable for {minutes(plan.downtime_seconds)}. {plan.old_name} gets a secure connection (OpenSSH) if it
            has none, so {plan.target_name} can reach it.
          </p>
          <h3>Stays on {plan.old_name}</h3>
          {plan.stays.length > 0 ? (
            <>
              <p>{plan.stays.map((app) => app.name).join(', ')}</p>
              <p className="muted">
                They keep running on {plan.old_name} and become apps on another machine. Move them afterwards from each
                app’s page if you want them on {plan.target_name}.
              </p>
            </>
          ) : (
            <p className="muted">No other apps are installed.</p>
          )}
          <label className="radio-row">
            <input type="checkbox" checked={usual} onChange={(event) => setUsual(event.target.checked)} />
            <span>
              Make {plan.target_name} the usual home
              <small>
                {usual
                  ? `For good: home stays on ${plan.target_name}, and the backups can move with it.`
                  : `For a while: when ${plan.old_name} is back, you’re asked to move home back. Backups wait until then: they stay with their drive.`}
              </small>
            </span>
          </label>
          <p className="muted">
            {plan.can_rename
              ? 'People keep opening Mu3Lab at the same address.'
              : `Mu3Lab may not rename machines in Tailscale, so it will be at ${plan.target_name}’s own address. Settings › Machines says how to change that.`}
          </p>
          {separate && (
            <fieldset className="field">
              <legend>
                Backups ({bytes(plan.backup.bytes)}
                {plan.backup.drive_name ? ` on ${plan.backup.drive_name}` : ''})
              </legend>
              <label className="radio-row">
                <input type="radio" name="backup" checked={backup === 'copy'} onChange={() => setBackup('copy')} />
                <span>Copy them to a drive on {plan.target_name}</span>
              </label>
              {backup === 'copy' && (
                <Picker
                  label="Drive for the backups"
                  hideLabel
                  placeholder="Choose a drive"
                  value={drive}
                  options={plan.drives.map((item) => ({
                    value: item.id,
                    label: item.name,
                    detail: [item.free_bytes != null && `${bytes(item.free_bytes)} free`, item.problem]
                      .filter(Boolean)
                      .join(' · '),
                    disabled: Boolean(item.problem),
                  }))}
                  onChange={setDrive}
                />
              )}
              <label className="radio-row">
                <input type="radio" name="backup" checked={backup === 'new'} onChange={() => setBackup('new')} />
                <span>
                  Start new backups on {plan.target_name}
                  <small>The old backups stay on {plan.old_name}.</small>
                </span>
              </label>
            </fieldset>
          )}
        </div>
      )}
      {plan && last_step && (
        <div className="move-plan">
          {blockers.length > 0 ? (
            <Callout
              tone="danger"
              icon={AlertTriangle}
              title={`${plan.target_name} can’t become the home machine yet`}
              action={
                plan.backup_stale && (
                  <Button loading={busy === 'backup'} onClick={() => void backUpNow()}>
                    Back up now
                  </Button>
                )
              }
            >
              {blockers.map((blocker) => (
                <span key={blocker} className="move-line">
                  {blocker}
                </span>
              ))}
            </Callout>
          ) : (
            <>
              <p>
                Moves {bytes(plan.total_bytes)} to {plan.target_name}. Mu3Lab is unavailable for{' '}
                {minutes(plan.downtime_seconds)}, for everyone.
              </p>
              <label className="field">
                <span>
                  Type <strong>{displayName(machine.name)}</strong> to confirm
                </span>
                <input
                  autoComplete="off"
                  data-autofocus
                  value={typed}
                  onChange={(event) => setTyped(event.target.value)}
                />
              </label>
            </>
          )}
          {backingUp && <p className="muted">{backingUp}</p>}
        </div>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
