import { Moon, Plus, Server } from 'lucide-react';
import { useState } from 'react';
import type { MachineView, MachinesResponse } from '../../api';
import { Button, LinkButton } from '../../components/Button';
import { Card, EmptyState, PageHeader } from '../../components/Layout';
import { Badge, Dot } from '../../components/Status';
import { jobActive, JOB_POLL_MS } from '../../lib/jobs';
import { useApi } from '../../lib/useApi';
import { AddMachineDialog } from './AddMachineDialog';
import { MachineSetupStatus } from './MachineSetup';
import { factsLine, MachineGlyph, STATE } from './machineText';

const POWER = { always_on: 'Always on', sleeps: 'Sleeps when idle' } as const;

function MachineCard({ machine, onChange }: { machine: MachineView; onChange: () => void }) {
  const state = STATE[machine.state];
  const facts = factsLine(machine);
  const settingUp = machine.state === 'joining';
  return (
    <Card className="machine-card">
      <div className="machine-head">
        <span className="machine-icon">
          <MachineGlyph icon={machine.icon} />
        </span>
        <div className="machine-title">
          <h2>{machine.name}</h2>
          <p className="muted">{machine.is_home ? `Home machine · ${POWER[machine.power]}` : POWER[machine.power]}</p>
        </div>
        <Badge tone={state.tone}>
          {machine.state === 'asleep' ? (
            <Moon className="state-moon" size={11} strokeWidth={2.25} aria-hidden="true" />
          ) : (
            <Dot tone={state.tone} />
          )}
          {state.label}
        </Badge>
      </div>
      {facts && <p className="muted">{facts}</p>}
      {!settingUp && <p className="muted">{machine.apps === 1 ? '1 app' : `${machine.apps} apps`}</p>}
      <MachineSetupStatus machine={machine} onChange={onChange} />
      {/* The machine's own page holds its sleep and wake settings, hardware, old copies and Make home. */}
      {!settingUp && (
        <div className="machine-actions">
          <LinkButton
            to={`/settings/machine/${encodeURIComponent(machine.id)}`}
            size="sm"
            aria-label={`Open ${machine.name}`}
          >
            Open
          </LinkButton>
        </div>
      )}
    </Card>
  );
}

/** Settings > Machines: the computers Mu3Lab runs on (docs/multi-machine-plan.md 8.8). */
export function MachinesSettings() {
  const list = useApi<MachinesResponse>('/api/v1/machines', {
    interval: (latest) =>
      latest?.machines.some((m) => m.state === 'joining' || (m.setup && jobActive(m.setup.state))) ? JOB_POLL_MS : 0,
  });
  const [adding, setAdding] = useState(false);
  const machines = [...(list.data?.machines ?? [])].sort(
    (a, b) => Number(b.is_home) - Number(a.is_home) || a.name.localeCompare(b.name),
  );
  const add = (
    <Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>
      Add a machine
    </Button>
  );
  return (
    <>
      <PageHeader
        title="Machines"
        description="The computers Mu3Lab runs on. The home machine keeps sign-in, passwords and this dashboard; other machines run apps and can sleep when idle."
        actions={add}
      />
      {list.error && !list.data && <p className="error-text">{list.error}</p>}
      <div className="stack">
        {machines.map((machine) => (
          <MachineCard key={machine.id} machine={machine} onChange={() => void list.reload()} />
        ))}
      </div>
      {list.data && machines.length <= 1 && (
        <EmptyState icon={Server} title="Only this computer so far" action={add}>
          Add a computer to run heavy apps that don't need to be on all the time, like local AI models, or to spread
          apps over two computers.
        </EmptyState>
      )}
      <AddMachineDialog
        open={adding}
        home={machines.find((m) => m.is_home)}
        onClose={() => {
          setAdding(false);
          void list.reload();
        }}
      />
    </>
  );
}
