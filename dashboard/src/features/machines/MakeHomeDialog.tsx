import { AlertTriangle, Loader2 } from 'lucide-react';
import { useState } from 'react';
import {
  type BackupStarted,
  type MachineDetail,
  type MakeHomePlanResponse,
  type MakeHomeRenameResult,
  postApi,
  postJsonApi,
} from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout, Card } from '../../components/Layout';
import { bytes, errorText } from '../../lib/format';
import { useApi } from '../../lib/useApi';
import { useIsAdmin } from '../../state/dashboard';
import { showMoving } from '../../shell/MakeHomeOverlay';

const NAME = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/;
const STEPS = ['What moves', 'Address', 'Checks', 'Confirm'];

/** On an Always-on machine that isn't home: the way to make it home. Out of sight everywhere else. */
export function MakeHomeCard({ machine }: { machine: MachineDetail }) {
  const [open, setOpen] = useState(false);
  if (!useIsAdmin() || machine.is_home || machine.power !== 'always_on' || machine.state === 'joining') return null;
  return (
    <>
      <Card
        title="Home machine"
        description={`Move Mu3Lab’s sign-in, vault, backups and settings to ${machine.name}. Your other apps keep running where they are.`}
        actions={<Button onClick={() => setOpen(true)}>Make this the home machine</Button>}
      />
      {open && <MakeHomeDialog machine={machine} onClose={() => setOpen(false)} />}
    </>
  );
}

const minutes = (seconds: number) => {
  const count = Math.max(1, Math.ceil(seconds / 60));
  return `about ${count} minute${count === 1 ? '' : 's'}`;
};

/**
 * Make a machine the home machine, in four steps: what moves and what stays, the address, the
 * checks, and typing the machine's name to confirm. Starting it hands the screen to the moving overlay.
 */
export function MakeHomeDialog({ machine, onClose }: { machine: MachineDetail; onClose: () => void }) {
  const [step, setStep] = useState(0);
  const [backup, setBackup] = useState('');
  const [drive, setDrive] = useState('');
  const [address, setAddress] = useState('keep');
  const [keepName, setKeepName] = useState<string | null>(null);
  const [granted, setGranted] = useState<MakeHomeRenameResult | null>(null);
  const [backingUp, setBackingUp] = useState('');
  const [typed, setTyped] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const query = new URLSearchParams({ address });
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
  const grant = () =>
    attempt('grant', async () => {
      setGranted(await postApi<MakeHomeRenameResult>('/api/v1/machines/make-home/allow-rename'));
      await found.reload();
    });
  const start = () =>
    attempt('start', async () => {
      await postJsonApi(`/api/v1/machines/${encodeURIComponent(machine.id)}/make-home`, {
        address,
        keep_name: address === 'keep' ? (keepName ?? plan?.keep_name_default ?? '') : '',
        backup,
        backup_drive: backup === 'copy' ? drive : '',
      });
      showMoving();
      onClose();
    });

  const separate = Boolean(plan?.backup.installed && plan.backup.separate);
  const name = keepName ?? plan?.keep_name_default ?? '';
  const problems = [
    step === 0 && separate && !backup && 'Choose where the backups go.',
    step === 0 && separate && backup === 'copy' && !drive && 'Choose a drive for the backups.',
    step === 1 && address === 'keep' && !NAME.test(name) && 'Use lowercase letters, numbers and dashes in the name.',
  ].filter(Boolean);
  const blockers = plan?.blockers ?? [];
  const confirmed = typed.trim().toLowerCase() === machine.name.toLowerCase();
  const last_step = step === STEPS.length - 1;

  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title={`Make ${machine.name} the home machine`}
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
              Make {machine.name} the home machine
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
            unavailable for {minutes(plan.downtime_seconds)}.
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
                <select aria-label="Drive for the backups" value={drive} onChange={(e) => setDrive(e.target.value)}>
                  <option value="">Choose a drive</option>
                  {plan.drives.map((item) => (
                    <option key={item.id} value={item.id} disabled={Boolean(item.problem)} title={item.problem}>
                      {item.name}
                      {item.free_bytes != null ? ` · ${bytes(item.free_bytes)} free` : ''}
                      {item.problem ? ` · ${item.problem}` : ''}
                    </option>
                  ))}
                </select>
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
      {plan && step === 1 && (
        <fieldset className="field">
          <legend>The address people open Mu3Lab at</legend>
          {plan.addresses.map((choice) => (
            <label className="radio-row" key={choice.id}>
              <input
                type="radio"
                name="address"
                checked={address === choice.id}
                disabled={Boolean(choice.problem)}
                onChange={() => setAddress(choice.id)}
              />
              <span>
                {choice.id === 'keep' ? 'Keep the same address (recommended)' : `Use ${plan.target_name}’s address`}
                <small>{choice.problem || choice.detail}</small>
              </span>
            </label>
          ))}
          {address === 'keep' && (
            <>
              <label className="field">
                <span>Name for {plan.old_name} in Tailscale</span>
                <input autoComplete="off" value={name} onChange={(event) => setKeepName(event.target.value)} />
              </label>
              {!plan.can_rename && granted?.allowed !== true && (
                <Callout
                  tone="info"
                  title="Mu3Lab can’t rename machines in Tailscale yet"
                  action={
                    <Button loading={busy === 'grant'} onClick={() => void grant()}>
                      Grant
                    </Button>
                  }
                >
                  Grant it permission, or rename them yourself: when the move reaches that point, Mu3Lab waits and shows
                  the steps.
                </Callout>
              )}
              {granted?.message && <p className={granted.allowed ? 'muted' : 'error-text'}>{granted.message}</p>}
            </>
          )}
          {address === 'target' && (
            <p className="muted">
              Phone apps, Bitwarden’s server address and bookmarks must be changed by hand to {plan.target_name}’s
              address.
            </p>
          )}
        </fieldset>
      )}
      {plan && step === 2 && (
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
            <p>Everything is ready.</p>
          )}
          {backingUp && <p className="muted">{backingUp}</p>}
        </div>
      )}
      {plan && last_step && (
        <label className="field">
          <span>
            Type <strong>{machine.name}</strong> to confirm
          </span>
          <input autoComplete="off" data-autofocus value={typed} onChange={(event) => setTyped(event.target.value)} />
        </label>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
