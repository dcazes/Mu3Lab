import { AlertTriangle } from 'lucide-react';
import { useEffect, useState } from 'react';
import { type MachineSummary, type PowerPlan, postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout } from '../../components/Layout';
import { errorText } from '../../lib/format';
import { showMoving } from '../../shell/MakeHomeOverlay';
import { showTurningOff } from '../../shell/PowerOverlay';

// Turn off, machine by machine (docs/multi-machine-plan.md 16.11).

type Choice = 'keep' | 'stop' | 'sleep' | 'shutdown';

const LABELS: Record<Choice, string> = {
  keep: 'Keep on',
  stop: 'Stop Mu3Lab (the computer stays on)',
  sleep: 'Sleep',
  shutdown: 'Shut down',
};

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

  const all = (choice: Choice) => setChoices(Object.fromEntries(on.map((machine) => [machine.id, choice])));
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
  const nameOf = (id: string) => machines.find((machine) => machine.id === id)?.name ?? id;

  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title="Turn off"
      description="Choose what happens to each computer. Turning one on again: its wake button, its power button, or Start Mu3Lab on its page."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" loading={busy} disabled={!plan} onClick={() => void start()} data-autofocus>
            Turn off
          </Button>
        </>
      }
    >
      <div className="machine-actions">
        <Button size="sm" onClick={() => setChoices(startingChoices(on))}>
          Only the home machine
        </Button>
        <Button size="sm" onClick={() => all('sleep')}>
          All machines
        </Button>
        <Button size="sm" onClick={() => all('stop')}>
          Stop Mu3Lab everywhere
        </Button>
      </div>
      <div className="form">
        {on.map((machine) => (
          <label className="field" key={machine.id}>
            <span>
              {machine.name}
              {machine.is_home ? ' (home machine)' : ''}
            </span>
            <select
              value={choices[machine.id] ?? 'keep'}
              onChange={(event) => setChoices({ ...choices, [machine.id]: event.target.value as Choice })}
            >
              {(Object.keys(LABELS) as Choice[]).map((choice) => (
                <option key={choice} value={choice}>
                  {LABELS[choice]}
                </option>
              ))}
            </select>
          </label>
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
