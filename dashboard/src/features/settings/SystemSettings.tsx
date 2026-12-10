import { AlertTriangle, CheckCircle2, Copy, Network, RefreshCw, Rocket, Sparkles } from 'lucide-react';
import { useState } from 'react';
import {
  api,
  postApi,
  postJsonApi,
  type MachinesResponse,
  type Mu3LabUpdate,
  type SystemResponse,
  type TailscaleStatus,
} from '../../api';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { useConfirm } from '../../components/Dialog';
import { Callout, Card, Facts, PageHeader } from '../../components/Layout';
import { Badge, Dot, StateBadge } from '../../components/Status';
import { DriveBar, driveFree, Meter, meterTone, Summary } from '../../components/Viz';
import { PageHelp } from '../../components/PageHelp';
import { bytes } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { MachineGlance } from '../machines/MachineCards';
import { displayName, notAnswering, STATE, lastSeenText } from '../machines/machineText';
import { useMachineSystem } from '../machines/useMachineSystem';
import { Link } from '../../lib/router';
import { ResourceCharts } from '../home/ResourceCharts';

/** One machine as a compact row: its name and state, memory, a thin bar per drive, and a link to its page. */
function MachineRow({ machine }: { machine: MachinesResponse['machines'][number] }) {
  const { system } = useMachineSystem(machine.id);
  const state = STATE[machine.state];
  return (
    <div className="machine-row">
      <div className="machine-row-head">
        <Dot tone={state.tone} />
        <b>{displayName(machine.name)}</b>
        <span className="muted">{state.label}</span>
        <Link
          to={`/settings/machine/${encodeURIComponent(machine.id)}`}
          aria-label={`Details of ${displayName(machine.name)}`}
        >
          Details →
        </Link>
      </div>
      <MachineGlance machine={machine} system={system} />
    </div>
  );
}

/** The sentence the page opens with, and the picture under it: with several machines one compact row each, else meters then one bar per drive. */
function ServerSummary({ system, name }: { system: SystemResponse; name: string }) {
  const many = (useDashboard().data.machines?.length ?? 0) > 1;
  const list = useApi<MachinesResponse>(many ? '/api/v1/machines' : null);
  const rows = (list.data?.machines ?? []).filter((machine) => machine.state !== 'joining');
  const silent = rows.find(notAnswering);
  const meters = [
    {
      label: 'Memory',
      percent: system.memory.percent,
      detail: `${bytes(system.memory.used)} of ${bytes(system.memory.total)}`,
    },
    ...(system.gpu && system.gpu.total > 0
      ? [
          {
            label: 'Graphics memory',
            percent: (system.gpu.used / system.gpu.total) * 100,
            detail: `${bytes(system.gpu.used)} of ${bytes(system.gpu.total)}`,
          },
        ]
      : []),
    { label: 'Processor', percent: system.cpu_percent, detail: `${Math.round(system.cpu_percent)}%` },
  ];
  const drives = [{ mount: '/', name: 'Main drive', ...system.disk }, ...(system.drives ?? [])];
  const worst = Math.max(...meters.map((m) => m.percent), ...drives.map((d) => (d.used / Math.max(d.total, 1)) * 100));
  const tone = !system.docker_ready
    ? 'red'
    : meterTone(worst) !== 'green'
      ? meterTone(worst)
      : silent
        ? 'amber'
        : 'green';
  const single = (
    <div className="machine-picture">
      <div className="machine-meters machine-meters-strip">
        {meters.map((meter) => (
          <Meter key={meter.label} {...meter} />
        ))}
      </div>
      {drives.map((drive) => (
        <DriveBar
          key={drive.mount}
          name={<span title={drive.mount}>{drive.name}</span>}
          total={drive.total}
          used={drive.used}
          free={driveFree(drive)}
        />
      ))}
    </div>
  );
  return (
    <Summary
      tone={tone}
      picture={
        rows.length > 1 ? (
          <div>
            {rows.map((machine) => (
              <MachineRow key={machine.id} machine={machine} />
            ))}
          </div>
        ) : (
          single
        )
      }
    >
      {!system.docker_ready
        ? `${name} isn’t running its apps: Docker isn’t ready.`
        : silent
          ? `${displayName(silent.name)} isn’t answering, so its apps can’t be checked.`
          : `${name} is running normally${tone === 'green' ? '' : ' but is getting full'}.`}
    </Summary>
  );
}

/** Setup normally finishes in the installer; this shows only when a setup step has failed. */
function SetupProblem() {
  const { data, refresh } = useDashboard();
  const { provisioning, core, identity } = data;
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const failedJob = core.current_job?.state === 'failed';
  if (!provisioning.available || provisioning.complete || !(provisioning.blocked || failedJob)) return null;
  const next = provisioning.next_action;
  return (
    <Callout
      tone="danger"
      icon={AlertTriangle}
      title="A setup step didn’t finish"
      action={
        next?.kind === 'link' && next.href ? (
          <LinkButton to={next.href}>{next.label}</LinkButton>
        ) : next?.kind === 'job' && next.endpoint && identity.writes_enabled ? (
          <Button
            icon={Rocket}
            loading={pending === 'setup'}
            onClick={async () => {
              if (!(await confirm({ title: `${next.label}?`, description: 'Existing apps and accounts are kept.' })))
                return;
              await run('setup', () => postApi(next.endpoint!), 'Setup started');
              void refresh();
            }}
          >
            {next.label}
          </Button>
        ) : undefined
      }
    >
      {provisioning.blocked?.detail || core.current_job?.detail || core.next_action}
      {next?.kind === 'bootstrap' && (
        <>
          {' '}
          Run <code>./install.sh</code> on the server to finish it.
        </>
      )}
    </Callout>
  );
}

function Tailnet({ status }: { status: TailscaleStatus }) {
  const tone = status.state === 'connected' ? 'green' : status.state === 'disconnected' ? 'red' : 'gray';
  const label =
    status.state === 'connected' ? 'Connected' : status.state === 'disconnected' ? 'Disconnected' : 'Unavailable';
  return (
    <Card
      title={
        <>
          <Network className="inline-icon" /> Private network
        </>
      }
      description="Tailscale provides private access to Mu3Lab for authorized devices on your network."
      actions={
        <ExternalButton size="sm" href="https://login.tailscale.com/admin">
          Tailscale admin
        </ExternalButton>
      }
    >
      <Facts
        items={[
          {
            label: 'Status',
            value: (
              <Badge tone={tone}>
                <Dot tone={tone} />
                {label}
              </Badge>
            ),
          },
          {
            label: 'Address',
            value: status.dns_name ? (
              <span className="inline">
                <code>{status.dns_name}</code>
                <Button
                  size="sm"
                  variant="ghost"
                  icon={Copy}
                  aria-label="Copy tailnet address"
                  onClick={() => void copyText(status.dns_name, 'Tailnet address copied')}
                />
              </span>
            ) : (
              'Not assigned'
            ),
          },
          {
            label: 'Published ports',
            value:
              status.serve.state === 'unavailable' ? (
                'Unavailable'
              ) : status.serve.ports.length ? (
                <span title={status.serve.ports.join(', ')}>{status.serve.ports.length} private HTTPS routes</span>
              ) : (
                'None'
              ),
          },
        ]}
      />
    </Card>
  );
}

// A release is a tag or a 40-character commit; people only need the first 7 of a commit.
const short = (version = '') => (/^[0-9a-f]{40}$/.test(version) ? version.slice(0, 7) : version);

/** Each machine's Mu3Lab version and whether it matches the home machine's; nothing while there is one machine. */
function MachineVersions() {
  const many = (useDashboard().data.machines?.length ?? 0) > 1;
  const list = useApi<MachinesResponse>(many ? '/api/v1/machines' : null);
  const machines = list.data?.machines.filter((machine) => machine.state !== 'joining' && machine.version) ?? [];
  if (!many || !machines.length) return null;
  const status = (machine: MachinesResponse['machines'][number]) =>
    machine.up_to_date
      ? `${short(machine.version)}, up to date`
      : machine.state === 'asleep'
        ? `${short(machine.version)}, updates when it next wakes`
        : machine.state === 'offline'
          ? `Waiting: not answering since ${lastSeenText(machine).replace('Last seen ', '')}`
          : 'being brought up to date';
  return (
    <ul className="change-list">
      {machines.map((machine) => (
        <li key={machine.id}>
          {displayName(machine.name)} — {status(machine)}
        </li>
      ))}
    </ul>
  );
}

export function Mu3LabUpdates() {
  const { data, refresh } = useDashboard();
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const loaded = useApi<Mu3LabUpdate>('/api/v1/system/update');
  const [checked, setChecked] = useState<Mu3LabUpdate | null>(null);
  const update = checked || loaded.data;
  const job = data.jobs.jobs.find((item) => item.service_id === 'mu3lab');
  const running = Boolean(job && ['queued', 'running'].includes(job.state));
  const finished = job?.state === 'succeeded' && job.detail.startsWith('Mu3Lab updated');
  const check = () =>
    run('check', async () => setChecked(await api<Mu3LabUpdate>('/api/v1/system/update?refresh=true')));
  const apply = async () => {
    if (
      !(await confirm({
        title: 'Update Mu3Lab?',
        description:
          'Mu3Lab downloads the update from GitHub, installs it, and restarts the dashboard. Your apps keep running, and their versions don’t change: apps with a newly tested version show “Update ready” afterwards.',
        confirmLabel: 'Update',
      }))
    )
      return;
    const result = await run('update', () => postJsonApi('/api/v1/system/update', {}), 'Updating Mu3Lab');
    if (result !== undefined) void refresh();
  };
  // An older control plane, mid-restart, may not know this endpoint's shape yet.
  const changes = update?.changes ?? [];
  const more = changes.length - 8;
  return (
    <Card
      title="Mu3Lab updates"
      description={
        update
          ? `Version ${update.version} · ${(update.commit ?? '').slice(0, 7)} (${update.date})`
          : 'Checking the installed version…'
      }
      actions={
        <>
          <LinkButton size="sm" variant="ghost" icon={Sparkles} to="/settings/whats-new">
            What’s new
          </LinkButton>
          <Button
            size="sm"
            icon={RefreshCw}
            loading={pending === 'check'}
            disabled={running}
            onClick={() => void check()}
          >
            Check now
          </Button>
        </>
      }
    >
      {finished ? (
        <Callout
          tone="success"
          icon={CheckCircle2}
          title="Mu3Lab was updated"
          action={<Button onClick={() => window.location.reload()}>Reload</Button>}
        >
          {job?.detail}
        </Callout>
      ) : running ? (
        <p>Updating Mu3Lab… The dashboard restarts when it’s done.</p>
      ) : !update ? (
        loaded.error && <p className="muted">{loaded.error}</p>
      ) : (
        <div className="stack">
          <MachineVersions />
          {update.last_update?.state === 'rolled_back' && (
            <Callout tone="warning" title={`Mu3Lab went back to ${update.last_update.from || 'the previous version'}`}>
              {update.last_update.detail} Nothing else needs doing; you can try the update again later.
            </Callout>
          )}
          {update.last_update?.state === 'needs_attention' && (
            <Callout tone="danger" title="The last update needs your attention">
              {update.last_update.detail}
            </Callout>
          )}
          {job?.state === 'failed' && (
            <Callout tone="warning" title="The last update didn’t finish">
              {job.detail}
            </Callout>
          )}
          {update.available ? (
            <>
              <p>{update.behind === 1 ? 'One change is' : `${update.behind} changes are`} ready to install:</p>
              <ul className="change-list">
                {changes.slice(0, 8).map((change) => (
                  <li key={change}>{change}</li>
                ))}
                {more > 0 && <li className="muted">and {more} more</li>}
              </ul>
            </>
          ) : (
            !update.blocked_reason && <p>Mu3Lab is up to date.</p>
          )}
          {update.blocked_reason && <p className="muted">{update.blocked_reason}</p>}
          {update.available && !update.blocked_reason && (
            <div className="button-row">
              <Button variant="primary" icon={Rocket} loading={pending === 'update'} onClick={() => void apply()}>
                Update Mu3Lab
              </Button>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

export function SystemSettings() {
  const { data } = useDashboard();
  // The Server card is the selected machine's; updates and the private network stay global.
  const { machine, system: shown, error } = useMachineSystem();
  const system = shown ?? data.system;
  const tailscale: TailscaleStatus = system.tailscale || {
    state: system.tailnet_dns_name ? 'connected' : 'unavailable',
    backend_state: '',
    online: Boolean(system.tailnet_dns_name),
    dns_name: system.tailnet_dns_name,
    detail: '',
    serve: { state: 'unavailable', ports: [] },
  };
  return (
    <>
      <PageHeader title="System" description="Keep Mu3Lab up to date, and monitor server health and network access." />
      <PageHelp>
        <p>This page shows how healthy the server is and keeps Mu3Lab itself up to date.</p>
        <p>
          With several machines, each gets a row; open one for its power settings and apps. Checking for updates changes
          nothing until you choose Update Mu3Lab.
        </p>
      </PageHelp>
      <SetupProblem />
      {shown ? (
        <ServerSummary system={system} name={displayName(machine.name)} />
      ) : (
        error && <p className="error-text">{error}</p>
      )}
      <Mu3LabUpdates />
      {/* Its one-line summary says enough most days; the per-app table opens on demand. */}
      <Card
        title={data.machines && data.machines.length > 1 ? `Server: ${displayName(machine.name)}` : 'Server'}
        description={shown ? 'Memory and disk, app by app' : 'Loading…'}
        collapsible
        defaultOpen={false}
      >
        <ResourceCharts detailed system={system} />
        <Facts
          items={[
            {
              label: 'Docker',
              value: <StateBadge state={system.docker_ready ? 'ready' : 'failed'} />,
            },
            { label: 'Data location', value: <code>{system.runtime_root}</code> },
          ]}
        />
      </Card>
      <Tailnet status={tailscale} />
      <Card
        title="Advanced"
        description="For finding your way around the server itself."
        collapsible
        defaultOpen={false}
      >
        <div className="rows">
          <Link to="/settings/ports" className="row">
            <span className="row-text">
              <b>Ports</b>
              <small>Every port each installed app uses on this server, and how to reach it.</small>
            </span>
          </Link>
          <Link to="/settings/activity" className="row">
            <span className="row-text">
              <b>Activity</b>
              <small>Installs, updates and changes, newest first.</small>
            </span>
          </Link>
        </div>
      </Card>
    </>
  );
}
