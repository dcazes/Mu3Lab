import { Check, Cpu, Loader2, Network, ShieldCheck } from 'lucide-react';
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import type { JoinCode, JoinStatus, MachineView } from '../../api';
import { api, deleteApi, patchJsonApi, postApi } from '../../api';
import { Button } from '../../components/Button';
import { CopyField } from '../../components/CopyField';
import { Dialog } from '../../components/Dialog';
import { errorText } from '../../lib/format';
import { JOB_POLL_MS } from '../../lib/jobs';
import { MachineSetupStatus } from './MachineSetup';
import { ADD_MACHINE_GUIDE, displayName, factsLine, MACHINE_ICONS, sleepReason } from './machineText';

type Step = 'before' | 'command' | 'found' | 'power' | 'done';

const STEPS: Partial<Record<Step, { at: number; name: string }>> = {
  before: { at: 1, name: 'What it needs' },
  command: { at: 2, name: 'Connect it' },
  found: { at: 3, name: 'Name it' },
  power: { at: 4, name: 'How it runs' },
};

const titleCase = (value: string) =>
  value
    .split(/[\s._-]+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;

/**
 * Add a machine (docs/multi-machine-plan.md 8.8): get a code, run its command on the new computer,
 * name it, say how it runs. Joining only connects the computer; it never moves apps.
 */
export function AddMachineDialog({
  open,
  ...props
}: {
  open: boolean;
  home: MachineView | undefined;
  onClose: () => void;
}) {
  // Closed, it keeps nothing: each opening starts again at the checklist.
  return open ? <AddMachine {...props} /> : null;
}

function AddMachine({ home, onClose }: { home: MachineView | undefined; onClose: () => void }) {
  const [step, setStep] = useState<Step>('before');
  const [code, setCode] = useState<JoinCode | null>(null);
  const [state, setState] = useState<JoinStatus['state']>('waiting');
  const [machine, setMachine] = useState<MachineView | null>(null);
  const [removed, setRemoved] = useState(false);
  const [name, setName] = useState('');
  const [icon, setIcon] = useState<MachineView['icon']>('server');
  const [power, setPower] = useState<MachineView['power']>('always_on');
  const [now, setNow] = useState(() => Date.now());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const named = useRef(false);
  const saved = useRef(false);

  const reset = useCallback(() => {
    setStep('before');
    setCode(null);
    setState('waiting');
    setMachine(null);
    setRemoved(false);
    setName('');
    setIcon('server');
    setPower('always_on');
    setError('');
    named.current = false;
    saved.current = false;
  }, []);

  const secondsLeft = code ? Math.max(0, Math.floor((Date.parse(code.expires_at) - now) / 1000)) : 0;
  const expired = Boolean(code) && !machine && (state === 'expired' || secondsLeft === 0);

  // The countdown.
  useEffect(() => {
    if (step !== 'command') return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [step]);

  // Follow the code: until a computer uses it, then until that computer is set up (or removed).
  const codeId = code?.id;
  const following = Boolean(codeId) && !removed && machine?.state !== 'on' && !(expired && !machine);
  const poll = useCallback(async () => {
    if (!codeId) return;
    try {
      const status = await api<JoinStatus>(`/api/v1/machines/joins/${encodeURIComponent(codeId)}`);
      setState(status.state);
      if (status.state === 'joined') {
        if (!status.machine) {
          setRemoved(true);
          return;
        }
        const fresh = status.machine;
        // Once saved, the person's name, icon and power stay as saved; only set-up progress follows.
        setMachine((prev) => (saved.current && prev ? { ...prev, state: fresh.state, setup: fresh.setup } : fresh));
        if (!named.current) {
          named.current = true;
          setName(titleCase(status.machine.name));
          setIcon(status.machine.icon);
          setStep((current) => (current === 'command' ? 'found' : current));
        }
      }
    } catch {
      // A missed answer is tried again on the next look.
    }
  }, [codeId]);
  useEffect(() => {
    if (!following) return;
    const first = window.setTimeout(() => void poll(), 0);
    const timer = window.setInterval(() => void poll(), JOB_POLL_MS);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [following, poll]);

  const attempt = async (work: () => Promise<void>) => {
    setBusy(true);
    setError('');
    try {
      await work();
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  };

  const getCode = () =>
    attempt(async () => {
      setState('waiting');
      setNow(Date.now());
      setCode(await postApi<JoinCode>('/api/v1/machines/joins'));
      setStep('command');
    });
  const endCode = async () => {
    if (code && step === 'command' && !machine) {
      try {
        await deleteApi(`/api/v1/machines/joins/${encodeURIComponent(code.id)}`);
      } catch {
        // The code ends by itself within 30 minutes.
      }
    }
  };
  const close = async () => {
    await endCode();
    onClose();
  };
  const newCode = async () => {
    await endCode();
    setCode(null);
    await getCode();
  };
  const save = (changes: Record<string, string>, next: Step) =>
    attempt(async () => {
      if (!machine) return;
      saved.current = true;
      setMachine(await patchJsonApi<MachineView>(`/api/v1/machines/${encodeURIComponent(machine.id)}`, changes));
      setStep(next);
    });

  const reason = machine ? sleepReason(machine, home) : '';
  const display = machine ? displayName(machine.name) : name;
  const ready = machine?.state === 'on';
  const refresh = () => void poll();

  let body: ReactNode;
  let footer: ReactNode;
  if (removed) {
    body = <p>{`${display} was removed. You can run the join command on it again with a new code.`}</p>;
    footer = (
      <>
        <Button onClick={() => void close()}>Close</Button>
        <Button
          variant="primary"
          onClick={() => {
            reset();
            void getCode();
          }}
        >
          New code
        </Button>
      </>
    );
  } else if (step === 'before') {
    body = (
      <>
        <ul className="machine-checklist">
          <li>
            <Cpu aria-hidden="true" />A 64-bit Intel or AMD computer with Ubuntu 22.04 or newer, or Debian 12 or newer.
          </li>
          <li>
            <Network aria-hidden="true" />
            {`On the same home network as ${home ? displayName(home.name) : 'the home machine'}, preferably by cable (needed to wake it).`}
          </li>
          <li>
            <ShieldCheck aria-hidden="true" />
            Mu3Lab will fully manage its apps: anyone who is an administrator here controls that computer.
          </li>
        </ul>
        <a className="link-button" href={ADD_MACHINE_GUIDE} target="_blank" rel="noreferrer">
          Step-by-step guide
        </a>
      </>
    );
    footer = (
      <>
        <Button onClick={() => void close()}>Cancel</Button>
        <Button variant="primary" loading={busy} onClick={() => void getCode()}>
          Get the command
        </Button>
      </>
    );
  } else if (step === 'command' && code) {
    body = (
      <div className="stack">
        <p>Run this on the new computer.</p>
        <CopyField value={code.command} label="command" />
        <p className="muted">
          The code works once and for 30 minutes.{expired ? '' : ` Time left: ${clock(secondsLeft)}`}
        </p>
        {expired ? (
          <p className="warning-text">The code expired.</p>
        ) : (
          <p className="machine-progress" role="status">
            <Loader2 className="spin" aria-hidden="true" />
            Waiting for the new computer…
          </p>
        )}
      </div>
    );
    footer = (
      <>
        <Button onClick={() => void close()}>Cancel</Button>
        {expired && (
          <Button variant="primary" loading={busy} onClick={() => void newCode()}>
            New code
          </Button>
        )}
      </>
    );
  } else if (step === 'found' && machine) {
    body = (
      <div className="stack">
        <p>{`Found ${displayName(machine.name)}: ${factsLine(machine, { noGpuText: 'no graphics card' })}.`}</p>
        <MachineSetupStatus machine={machine} onChange={refresh} />
        <label className="field">
          <span>Name</span>
          <input value={name} maxLength={60} onChange={(event) => setName(event.target.value)} />
        </label>
        <fieldset className="field">
          <legend>Icon</legend>
          <div className="machine-icons">
            {MACHINE_ICONS.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                className={`machine-icon-choice${icon === id ? ' selected' : ''}`}
                aria-label={label}
                aria-pressed={icon === id}
                onClick={() => setIcon(id)}
              >
                <Icon aria-hidden="true" />
              </button>
            ))}
          </div>
        </fieldset>
      </div>
    );
    footer = (
      <Button
        variant="primary"
        loading={busy}
        disabled={!name.trim()}
        onClick={() => void save({ name: name.trim(), icon }, 'power')}
      >
        Next
      </Button>
    );
  } else if (step === 'power' && machine) {
    body = (
      <fieldset className="field">
        <legend>How should it run?</legend>
        <label className="radio-row">
          <input
            type="radio"
            name="machine-power"
            checked={power === 'always_on'}
            onChange={() => setPower('always_on')}
          />
          <span>
            <b>Always on</b>
            <small>Its apps are there whenever someone opens them.</small>
          </span>
        </label>
        <label className="radio-row">
          <input
            type="radio"
            name="machine-power"
            checked={power === 'sleeps'}
            disabled={Boolean(reason)}
            onChange={() => setPower('sleeps')}
          />
          <span>
            <b>Sleeps when idle</b>
            <small>
              {`Saves power. It goes to sleep after ${machine.idle_minutes} minutes without use, and an administrator wakes it when it's needed.`}
            </small>
            {reason && <small className="warning-text">{reason}</small>}
          </span>
        </label>
      </fieldset>
    );
    footer = (
      <Button variant="primary" loading={busy} onClick={() => void save({ power }, 'done')}>
        Next
      </Button>
    );
  } else if (step === 'done' && machine) {
    body = ready ? (
      <p className="machine-ready">
        <Check aria-hidden="true" />
        {`${displayName(machine.name)} is ready.`}
      </p>
    ) : (
      <MachineSetupStatus machine={machine} onChange={refresh} />
    );
    footer = ready ? (
      <Button variant="primary" onClick={() => void close()}>
        Finish
      </Button>
    ) : (
      <Button onClick={() => void close()}>Close</Button>
    );
  } else {
    body = null;
    footer = null;
  }

  return (
    <Dialog
      open
      onClose={() => void close()}
      title="Add a machine"
      // The same step line as Move home: where this is, of how many.
      description={STEPS[step] && !removed ? `Step ${STEPS[step].at} of 4: ${STEPS[step].name}` : undefined}
      size="lg"
      footer={footer}
    >
      <div className="stack">
        {body}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
      </div>
    </Dialog>
  );
}
