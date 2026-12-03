import { AlertTriangle } from 'lucide-react';
import { useState } from 'react';
import type { InstallPlanApp } from '../../api';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout } from '../../components/Layout';

/**
 * Installing one app when there is more than one machine: which machine it runs on, starting with
 * Mu3Lab's suggestion. A machine that can't take it is disabled with the reason, and the install
 * waits while the chosen one can't. This dialog is the install's confirmation.
 */
export function InstallOnDialog({
  name,
  plan,
  description,
  pending,
  onClose,
  onInstall,
}: {
  name: string;
  plan: InstallPlanApp;
  description: string;
  pending: boolean;
  onClose: () => void;
  onInstall: (machine: string) => void;
}) {
  const [picked, setPicked] = useState(plan.machine);
  const chosen = plan.machines.find((machine) => machine.id === picked);
  const refused = chosen && !chosen.allowed ? chosen.reason : '';
  return (
    <Dialog open onClose={onClose} title={`Install ${name}?`} description={description}>
      <label className="install-machine">
        <span>On:</span>
        <select aria-label={`Machine for ${name}`} value={picked} onChange={(event) => setPicked(event.target.value)}>
          {plan.machines.map((machine) => (
            <option key={machine.id} value={machine.id} disabled={!machine.allowed} title={machine.reason}>
              {machine.name}
            </option>
          ))}
        </select>
      </label>
      {refused && (
        <Callout tone="danger" icon={AlertTriangle} title="Pick another machine">
          {refused}
        </Callout>
      )}
      <footer className="form-footer">
        <span className="spacer" />
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={pending} disabled={!!refused} onClick={() => onInstall(picked)}>
          Install
        </Button>
      </footer>
    </Dialog>
  );
}
