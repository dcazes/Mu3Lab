import { AlertTriangle, CheckCircle2, Copy, Network, Power, RefreshCw, Rocket, RotateCw, Sparkles } from 'lucide-react';
import { useState } from 'react';
import {
  api,
  postApi,
  postJsonApi,
  type MachinesResponse,
  type Mu3LabUpdate,
  type OkResponse,
  type SystemResponse,
  type TailscaleStatus,
} from '../../api';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { useConfirm } from '../../components/Dialog';
import { Callout, Card, Facts, PageHeader } from '../../components/Layout';
import { Badge, Dot, StateBadge } from '../../components/Status';
import { meterTone, Summary } from '../../components/Viz';
import type { Tone } from '../../lib/services';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { TurnOffDialog } from '../machines/TurnOffDialog';
import { showTurningOff } from '../../shell/PowerOverlay';
import { displayName, notAnswering, STATE, lastSeenText } from '../machines/machineText';
import { useMachineSystem } from '../machines/useMachineSystem';
import { Link } from '../../lib/router';
import { ResourceCharts } from '../home/ResourceCharts';

// A release is a tag or a 40-character commit; people only need the first 7 of a commit.
const short = (version = '') => (/^[0-9a-f]{40}$/.test(version) ? version.slice(0, 7) : version);

type Machine = MachinesResponse['machines'][number];

/** A machine's Mu3Lab version in words: up to date, waiting for it to wake, or being brought up to date. */
const versionText = (machine: Machine) =>
  machine.up_to_date
    ? `${short(machine.version)}, up to date`
    : machine.state === 'asleep'
      ? `${short(machine.version)}, updates when it next wakes`
      : notAnswering(machine)
        ? `Waiting: not answering since ${lastSeenText(machine).replace('Last seen ', '')}`
        : 'Being brought up to date';

/** One line of the picture: a dot, what it is, its state in words, and where to look closer. */
function Line({ tone, name, text, to }: { tone: Tone; name: string; text: string; to?: string }) {
  return (
    <div className="machine-row">
      <div className="machine-row-head">
        <Dot tone={tone} />
        <b>{name}</b>
        <span className="muted">{text}</span>
        {to && (
          <Link to={to} aria-label={`Details of ${name}`}>
            Details →
          </Link>
        )}
      </div>
    </div>
  );
}

/**
 * The sentence the page opens with, and its picture: Mu3Lab's version on each machine and whether the
 * private network reaches it. Memory and drives are Machines' picture; only a drive getting full is named.
 */
function ServerSummary({
  system,
  name,
  tailscale,
}: {
  system: SystemResponse;
  name: string;
  tailscale: TailscaleStatus;
}) {
  const many = (useDashboard().data.machines?.length ?? 0) > 1;
  const list = useApi<MachinesResponse>(many ? '/api/v1/machines' : null);
  const update = useApi<Mu3LabUpdate>('/api/v1/system/update').data;
  const rows = (list.data?.machines ?? []).filter((machine) => machine.state !== 'joining' && machine.version);
  const silent = rows.find(notAnswering);
  const drives = [{ mount: '/', name: 'Main drive', ...system.disk }, ...(system.drives ?? [])].map((drive) => ({
    name: drive.name,
    // The machine's own figure (it counts space only the system may use), as Home and Machines show it.
    percent: drive.percent,
  }));
  const fullest = [...drives].sort((a, b) => b.percent - a.percent)[0];
  const full = fullest ? meterTone(fullest.percent) : 'green';
  const network = tailscale.state === 'connected';
  const updateTrouble = update?.last_update?.state === 'needs_attention';
  const tone: Tone =
    !system.docker_ready || tailscale.state === 'disconnected' || full === 'red'
      ? 'red'
      : silent || updateTrouble || full === 'amber'
        ? 'amber'
        : update?.available
          ? 'gray'
          : 'green';
  const sentence = !system.docker_ready
    ? `${name} isn’t running its apps: Docker isn’t ready.`
    : tailscale.state === 'disconnected'
      ? 'The private network is disconnected, so your devices can’t reach Mu3Lab.'
      : updateTrouble
        ? 'The last update needs your attention.'
        : silent
          ? `${displayName(silent.name)} isn’t answering, so it can’t be brought up to date.`
          : update?.available
            ? 'An update to Mu3Lab is ready to install.'
            : update
              ? 'Mu3Lab is up to date and reachable from your devices.'
              : 'Mu3Lab is reachable from your devices.';
  const fullText =
    full !== 'green' && fullest ? ` ${fullest.name} on ${name} is ${Math.round(fullest.percent)}% full.` : '';
  return (
    <Summary
      tone={tone}
      picture={
        <div>
          {rows.length > 1 ? (
            rows.map((machine) => (
              <Line
                key={machine.id}
                tone={machine.up_to_date ? STATE[machine.state].tone : notAnswering(machine) ? 'amber' : 'gray'}
                name={displayName(machine.name)}
                text={versionText(machine)}
                to={`/settings/machine/${encodeURIComponent(machine.id)}`}
              />
            ))
          ) : (
            <Line
              tone={update?.available ? 'gray' : 'green'}
              name={name}
              text={update ? `${update.version}, ${update.available ? 'update ready' : 'up to date'}` : 'Checking…'}
            />
          )}
          <Line
            tone={network ? 'green' : tailscale.state === 'disconnected' ? 'red' : 'gray'}
            name="Private network"
            text={
              network
                ? `Connected${tailscale.dns_name ? ` · ${tailscale.dns_name}` : ''}`
                : tailscale.state === 'disconnected'
                  ? 'Disconnected'
                  : 'Unavailable'
            }
          />
          <p className="muted">
            Memory, drives and apps of each computer: <Link to="/settings/machines">Machines</Link>
          </p>
        </div>
      }
    >
      {sentence}
      {fullText}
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

const TURN_OFF_TEXT =
  'Every app, the chat assistants, sign-in and this dashboard stop, for everyone in the household. Only a small page stays on at this address, with a button to turn Mu3Lab back on. Turning off takes about a minute and turning on a few minutes. A backup that falls due while it is off runs once it is back on.';

/** Restart and Turn off, for administrators: each asks first. With several machines Turn off chooses machine by machine. */
export function PowerActions() {
  const { data } = useDashboard();
  const admin = useIsAdmin();
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const [choosing, setChoosing] = useState(false);
  if (!admin) return null;
  const machines = data.machines ?? [];
  const restart = async () => {
    // Asked now: the dashboard's code may have changed since this page loaded.
    const rebuild = await api<Mu3LabUpdate>('/api/v1/system/update').then(
      (current) => Boolean(current.dashboard_outdated),
      () => false,
    );
    if (
      !(await confirm({
        title: 'Restart Mu3Lab?',
        description: rebuild
          ? 'The dashboard’s code has changed since its page was built, so the page is rebuilt first. Then the dashboard and its background worker restart. Your apps keep running. The dashboard is back in about a minute.'
          : 'The dashboard and its background worker restart, which clears anything stuck in them. Your apps keep running. The dashboard is back in a few seconds.',
        confirmLabel: rebuild ? 'Rebuild and restart' : 'Restart Mu3Lab',
      }))
    )
      return;
    await run(
      'restart',
      () => postJsonApi<OkResponse>('/api/v1/system/restart', {}),
      (result) => result.message ?? '',
    );
  };
  const turnOff = async () => {
    if (machines.length > 1) return setChoosing(true);
    if (
      !(await confirm({
        title: 'Turn off Mu3Lab?',
        description: TURN_OFF_TEXT,
        confirmLabel: 'Turn off',
        tone: 'danger',
      }))
    )
      return;
    const result = await run('power-off', () => postJsonApi<OkResponse>('/api/v1/power/off', {}));
    if (result?.ok) showTurningOff();
  };
  return (
    <>
      <Card
        title="Restart or turn off"
        description="Restart clears anything stuck in the dashboard; your apps keep running. Turn off stops Mu3Lab for everyone."
        actions={
          <>
            <Button size="sm" icon={RotateCw} loading={pending === 'restart'} onClick={() => void restart()}>
              Restart Mu3Lab
            </Button>
            <Button size="sm" icon={Power} loading={pending === 'power-off'} onClick={() => void turnOff()}>
              Turn off Mu3Lab
            </Button>
          </>
        }
      />
      {choosing && <TurnOffDialog machines={machines} onClose={() => setChoosing(false)} />}
    </>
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
      <PageHeader
        title="System"
        description="Keep Mu3Lab up to date, and monitor server health and network access."
        help={
          <>
            <p>This page shows how healthy the server is and keeps Mu3Lab itself up to date.</p>
            <p>
              With several machines, each gets a row; open one for its power settings and apps. Checking for updates
              changes nothing until you choose Update Mu3Lab.
            </p>
          </>
        }
      />
      <SetupProblem />
      {shown ? (
        <ServerSummary system={system} name={displayName(machine.name)} tailscale={tailscale} />
      ) : (
        error && <p className="error-text">{error}</p>
      )}
      <Mu3LabUpdates />
      <PowerActions />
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
