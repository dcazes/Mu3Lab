import { AlertTriangle } from 'lucide-react';
import { useEffect, useState } from 'react';
import { type MachineSummary, type PowerPlan, postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { errorText } from '../../lib/format';
import { showMoving } from '../../shell/MakeHomeOverlay';
import { showTurningOff } from '../../shell/PowerOverlay';
import { displayName, STATE } from './machineText';

// Turn off, machine by machine (docs/multi-machine-plan.md 16.11).

type Choice = 'keep' | 'stop' | 'sleep' | 'shutdown';

const CHOICES: { value: Choice; label: string; title?: string }[] = [
  { value: 'keep', label: 'Keep on' },
  { value: 'stop', label: 'Stop Mu3Lab', title: 'Stop Mu3Lab; the computer stays on' },
  { value: 'sleep', label: 'Sleep' },
  { value: 'shutdown', label: 'Shut down' },
];
type Preset = 'home' | 'sleep' | 'stop' | '';

const startingChoices = (machines: MachineSummary[]) =>
  Object.fromEntries(machines.map((machine) => [machine.id, machine.is_home ? 'stop' : 'keep'])) as Record<
    string,
    Choice
  >;

/** Each machine that is on gets a choice; the plan below says what happens, with its warnings. */
export function TurnOffDialog({ machines, onClose }: { machines: MachineSummary[]; onClose: () => void }) {
  const on = machines.filter((machine) => machine.state === 'on');
  const [choices, setChoices] = useState<Record<string, Choice>>(() => startingChoices(on));
  const [moveHome, setMoveHome] = useState(false);
  const [plan, setPlan] = useState<PowerPlan | null>(null);
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const home = on.find((machine) => machine.is_home);

  useEffect(() => {
    let current = true;
    postJsonApi<PowerPlan>('/api/v1/power/plan', { choices, move_home: moveHome }).then(
      (found) => current && (setPlan(found), setProblem('')),
      (cause) => current && (setPlan(null), setProblem(errorText(cause))),
    );
    return () => {
      current = false;
    };
  }, [choices, moveHome]);

  const all = (choice: Choice) => Object.fromEntries(on.map((machine) => [machine.id, choice]));
  const presets: Record<Exclude<Preset, ''>, Record<string, Choice>> = {
    home: startingChoices(on),
    sleep: all('sleep'),
    stop: all('stop'),
  };
  const same = (a: Record<string, Choice>) => on.every((machine) => a[machine.id] === choices[machine.id]);
  // The quick choice that matches what is set now, if any.
  const preset: Preset = (['home', 'sleep', 'stop'] as const).find((key) => same(presets[key])) ?? '';
  const away = machines.filter((machine) => machine.state !== 'on');
  const start = async () => {
    setBusy(true);
    setProblem('');
    try {
      const done = await postJsonApi<PowerPlan>('/api/v1/power/turn-off', { choices, move_home: moveHome });
      onClose();
      if (done.move_to) showMoving();
      else if (home && done.choices[home.id] !== 'keep') showTurningOff();
    } catch (cause) {
      setProblem(errorText(cause));
    } finally {
      setBusy(false);
    }
  };
  const nameOf = (id: string) => displayName(machines.find((machine) => machine.id === id)?.name ?? id);

  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title="Turn off"
      description="Choose what happens to each computer. Turning one on again: its wake button, its power button, or Start Mu3Lab on its page."
      footer={
        <>
          {/* A destructive confirmation starts on Cancel, so a stray Enter turns nothing off. */}
          <Button onClick={onClose} data-autofocus>
            Cancel
          </Button>
          <Button variant="danger" loading={busy} disabled={!plan} onClick={() => void start()}>
            Turn off
          </Button>
        </>
      }
    >
      <div className="form">
        {on.length > 1 && (
          <div className="field">
            <span>Quick choice</span>
            <Segmented<Preset>
              label="Quick choice"
              value={preset}
              options={[
                { value: 'home', label: 'Only the home machine' },
                { value: 'sleep', label: 'Sleep everything' },
                { value: 'stop', label: 'Stop Mu3Lab everywhere' },
              ]}
              onChange={(key) => key && setChoices(presets[key])}
            />
          </div>
        )}
        {on.map((machine) => (
          <div className="field" key={machine.id}>
            <span>
              {displayName(machine.name)}
              {machine.is_home ? ' (home machine)' : ''}
            </span>
            <Segmented
              label={displayName(machine.name)}
              value={choices[machine.id] ?? 'keep'}
              options={CHOICES}
              onChange={(choice) => setChoices({ ...choices, [machine.id]: choice })}
            />
          </div>
        ))}
        {away.map((machine) => (
          <p className="muted" key={machine.id}>
            {displayName(machine.name)} is {STATE[machine.state]?.label.toLowerCase() ?? machine.state}, so it isn’t
            listed.
          </p>
        ))}
        {plan?.ask_move && (
          <label className="radio-row">
            <input type="checkbox" checked={moveHome} onChange={(event) => setMoveHome(event.target.checked)} />
            <span>
              Move home to {nameOf(plan.ask_move)} first
              <small>The dashboard, sign-in and the vault keep working from there.</small>
            </span>
          </label>
        )}
        {plan && (
          <ol className="machine-steps">
            {plan.steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        )}
        {plan?.warnings.map((warning) => (
          <Callout key={warning} tone="warning" icon={AlertTriangle} title={warning} />
        ))}
        {plan?.move_to && <p className="muted">If home can’t move first, nothing is turned off.</p>}
        {problem && (
          <p className="error-text" role="alert">
            {problem}
          </p>
        )}
      </div>
    </Dialog>
  );
}
