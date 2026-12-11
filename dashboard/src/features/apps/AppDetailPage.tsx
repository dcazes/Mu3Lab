import { AlertTriangle, Cpu, KeyRound, MonitorSmartphone, Plug, Share2, UserPlus } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { type AppSizesResponse, postJsonApi, type Service } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { Callout, Card, Facts, PageHeader, Tabs } from '../../components/Layout';
import { Menu } from '../../components/Menu';
import { Badge, Dot, StatusBadge } from '../../components/Status';
import { CopyField } from '../../components/CopyField';
import { Meter, Summary } from '../../components/Viz';
import { bytes, humanize, relativeTime } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { cameFrom, Link, navigate } from '../../lib/router';
import { isInstalled, isRunning, isWorking, launchTarget, stateTone, statusText } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin, useMachine } from '../../state/dashboard';
import { McpPanel } from '../integrations/McpPanel';
import { connectorsFor, useMcpRegistry, useReach } from '../integrations/mcp';
import { MachineBanner } from '../machines/MachineBanner';
import { AdvancedTab } from './AdvancedTab';
import { awayReason, OldCopy, RunsOn } from './AppMachine';
import { LostAppActions } from './LostApp';
import { ConfigurationForm } from './ConfigurationForm';
import { DevicesSection } from './DevicesSection';
import { InstallPlanDialog, sizeLabel } from './InstallPlanDialog';
import { JobProgress } from './JobProgress';
import { UninstallDialog } from './UninstallDialog';
import { ACTIONS, type ServiceAction, useServiceActions } from './useServiceActions';

const COMPUTE_LABEL: Record<string, string> = {
  cpu: 'the processor (CPU)',
  nvidia: 'an NVIDIA graphics card',
  amd: 'an AMD graphics card',
};

function HeaderActions({ service }: { service: Service }) {
  const { pending, perform, actions } = useServiceActions(service);
  const { current } = useMachine();
  const [uninstalling, setUninstalling] = useState(false);
  const target = launchTarget(service);
  const primaryAction = (['start', 'install', 'retry_setup'] as ServiceAction[]).find((action) =>
    actions.includes(action),
  );
  const menuActions = actions.filter((action) => action !== primaryAction || target);
  // Install opens the same dialog as Discover: size, free space and (with several machines) where it goes.
  const [choosing, setChoosing] = useState(false);
  const sizes = useApi<AppSizesResponse>(choosing ? `/api/v1/app-sizes?ids=${encodeURIComponent(service.id)}` : null, {
    interval: (data) => (data && data.measured ? 0 : 10000),
  }).data;
  const run = (action: ServiceAction) => (action === 'install' ? setChoosing(true) : void perform(action));
  // While a start, stop or install runs, its place says so and nothing else can be started.
  const busy = isWorking(service);
  return (
    <>
      {service.id === 'freellmapi' && <LinkButton to="/settings/ai-providers">Manage providers</LinkButton>}
      {service.id === 'nextcloud' && target && (
        <LinkButton to="/people/send" icon={Share2}>
          Share outside…
        </LinkButton>
      )}
      {target &&
        (service.links || []).map((link) => (
          <ExternalButton key={link.url} href={link.url}>
            {link.label}
          </ExternalButton>
        ))}
      {busy && !target ? (
        <Button variant="primary" loading disabled>
          {statusText(service)}
        </Button>
      ) : target ? (
        <ExternalButton variant="primary" href={target.url}>
          {target.label}
        </ExternalButton>
      ) : (
        primaryAction && (
          <Button
            variant="primary"
            icon={ACTIONS[primaryAction].icon}
            loading={pending === primaryAction}
            onClick={() => run(primaryAction)}
          >
            {ACTIONS[primaryAction].label}
          </Button>
        )
      )}
      <Menu
        label={`${service.name} actions`}
        items={menuActions
          .filter((action) => !(target && action === 'start') && action !== 'uninstall_delete_data')
          .map((action) => ({
            label: ACTIONS[action].label,
            icon: ACTIONS[action].icon,
            danger: ACTIONS[action].danger,
            disabled: Boolean(pending) || busy,
            onSelect: () => (action === 'uninstall' ? setUninstalling(true) : run(action)),
          }))}
      />
      <UninstallDialog service={service} open={uninstalling} onClose={() => setUninstalling(false)} />
      {choosing && (
        <InstallPlanDialog
          ids={[service.id]}
          names={{ [service.id]: service.name }}
          sizes={sizes}
          here={current.id}
          pending={pending === 'install'}
          onClose={() => setChoosing(false)}
          onInstall={(_order, _parallel, machines) => {
            setChoosing(false);
            // The dialog was the confirmation; a machine is sent only when there was a choice.
            void perform('install', machines ? { machine: machines[service.id] } : {});
          }}
        />
      )}
    </>
  );
}

function NextSteps({ service }: { service: Service }) {
  const target = launchTarget(service);
  const identity = service.identity;
  const { pending, perform } = useServiceActions(service);
  const retry = service.recommended_action === 'retry_setup';
  const isAdmin = useIsAdmin();
  const { refresh } = useDashboard();
  const { pending: switching, run } = useAction();
  const switchCompute = async () => {
    await run(
      'switch',
      () => postJsonApi(`/api/v1/services/${service.id}/actions`, { action: 'switch_compute' }),
      `Switching ${service.name}'s version`,
    );
    void refresh();
  };
  const steps = [];

  if (['failed', 'needs_attention', 'degraded'].includes(service.display_state) && isInstalled(service))
    steps.push(
      <Callout
        key="failed"
        tone="danger"
        icon={AlertTriangle}
        title={`${service.name} needs attention`}
        action={
          service.machine_state === 'lost' ? (
            isAdmin && <LostAppActions service={service} />
          ) : retry ? (
            <Button
              icon={ACTIONS.retry_setup.icon}
              loading={pending === 'retry_setup'}
              onClick={() => void perform('retry_setup')}
            >
              {ACTIONS.retry_setup.label}
            </Button>
          ) : (
            <LinkButton to={`/apps/${service.id}/advanced`}>View logs</LinkButton>
          )
        }
      >
        {(service.last_job?.state === 'failed' && service.last_job.detail) || service.detail}
        {retry && ' Retry setup sets up its address again; its data is kept.'}
      </Callout>,
    );

  if (service.display_state === 'needs_setup')
    steps.push(
      <Callout key="setup" tone="warning" title={`Finish setting up ${service.name}`}>
        {service.detail} It stays stopped until then.
      </Callout>,
    );

  if (
    service.display_state === 'needs_attention' &&
    !service.installed &&
    (service.configuration || []).some((field) => field.required && !field.value && !field.secret_present)
  )
    steps.push(
      <Callout
        key="config"
        tone="warning"
        title="Finish configuration"
        action={<LinkButton to={`/apps/${service.id}/settings`}>Open settings</LinkButton>}
      >
        {service.name} needs a few settings before it can be installed.
      </Callout>,
    );

  if (service.initialization?.state === 'awaiting_user')
    steps.push(
      <Callout
        key="account"
        tone="info"
        icon={UserPlus}
        title="Ready for your first visit"
        action={target && <ExternalButton href={target.url}>Open {service.name}</ExternalButton>}
      >
        {service.account?.user_action ||
          `Open ${service.name} to finish signing in. Mu3Lab checks setup automatically.`}
      </Callout>,
    );

  const compute = service.compute;
  if (compute && compute.running !== compute.wanted && isAdmin)
    steps.push(
      <Callout
        key="compute"
        tone="info"
        icon={Cpu}
        title={`A version for ${COMPUTE_LABEL[compute.wanted] || compute.wanted} is available`}
        action={
          <Button loading={switching === 'switch'} onClick={() => void switchCompute()}>
            Switch to {compute.wanted === 'cpu' ? 'CPU' : 'GPU'} version
          </Button>
        }
      >
        {service.name} runs its version for {COMPUTE_LABEL[compute.running] || compute.running}, but this computer is
        set to use {COMPUTE_LABEL[compute.wanted] || compute.wanted}. Switching downloads the other version and restarts{' '}
        {service.name}; its data stays as it is.
      </Callout>,
    );

  if (identity?.state === 'degraded' && isRunning(service))
    steps.push(
      <Callout key="sign-in" tone="warning" icon={KeyRound} title="Sign-in is not working">
        {identity.detail || `${service.name} could not confirm its Authentik sign-in.`}
      </Callout>,
    );

  return steps.length ? <div className="stack">{steps}</div> : null;
}

function Overview({ service, address, devices }: { service: Service; address: string; devices: boolean }) {
  const { data } = useDashboard();
  const info = data.catalog.services[service.id];
  const summary = info?.summary || service.detail;
  // With more than one machine, "Runs on" names the machine.
  const manyMachines = (data.machines?.length ?? 0) > 1;
  const note = service.identity_note && service.identity_note !== summary ? service.identity_note : '';
  const dependencies = service.dependencies
    .map((id) => data.services.services.find((item) => item.id === id))
    .filter((item): item is Service => Boolean(item));
  return (
    <div className="stack">
      <NextSteps service={service} />
      <Card title="About">
        <p className="lead">{summary}</p>
        {note && <p className="muted">{note}</p>}
        <Facts
          items={[
            // The status badge sits under the app's name in the header, so it isn't repeated here.
            // With a devices section below, its server address card carries the address.
            ...(address && !devices
              ? [{ label: 'Web address', value: <CopyField value={address} label="Web address" /> }]
              : []),
            ...(dependencies.length
              ? [
                  {
                    label: 'Uses',
                    value: (
                      <span className="inline wrap">
                        {dependencies.map((item) => (
                          <Link key={item.id} to={`/apps/${item.id}`} className="chip">
                            <AppIcon id={item.id} size="sm" />
                            {item.name}
                          </Link>
                        ))}
                      </span>
                    ),
                  },
                ]
              : []),
            ...(manyMachines && isInstalled(service) && service.machine
              ? [{ label: 'Runs on', value: <RunsOn service={service} /> }]
              : []),
            ...(service.compute
              ? [{ label: 'Built for', value: COMPUTE_LABEL[service.compute.running] || service.compute.running }]
              : []),
            ...(isInstalled(service) && Object.keys(service.parts || {}).length
              ? [{ label: 'Includes', value: <Parts service={service} /> }]
              : []),
            ...(service.last_job
              ? [
                  {
                    label: 'Last activity',
                    value: `${humanize(service.last_job.action)} ${service.last_job.state} ${relativeTime(service.last_job.updated_at || service.last_job.created_at)}`,
                  },
                ]
              : []),
            // An installed app's memory and disk are in the page's picture.
            ...(isInstalled(service) ? [] : [{ label: 'Download size', value: <DownloadSize service={service} /> }]),
          ]}
        />
        <OldCopy service={service} />
      </Card>
      {devices && <DevicesSection service={service} address={address} />}
    </div>
  );
}

/** Named parts that run inside the app (Dawarich's Photon), with each one's container state. */
function Parts({ service }: { service: Service }) {
  return (
    <ul className="check-list">
      {Object.entries(service.parts || {}).map(([name, label]) => {
        const container = service.containers?.find((item) => item.service === name);
        const running = container?.state === 'running';
        return (
          <li key={name} className="inline wrap">
            <Dot tone={running ? 'green' : 'gray'} />
            {label}
            <span className="muted">· {running ? 'Running' : container ? humanize(container.state) : 'Stopped'}</span>
          </li>
        );
      })}
    </ul>
  );
}

/** What installing the app takes. */
function DownloadSize({ service }: { service: Service }) {
  const size = useApi<AppSizesResponse>(`/api/v1/app-sizes?ids=${encodeURIComponent(service.id)}`, {
    interval: (sizes) => (sizes && sizes.measured ? 0 : 10000),
  }).data?.apps?.[service.id];
  return <>{sizeLabel(size)}</>;
}

/** The page's sentence and picture: the app's state, and what it takes of its machine's memory and disk. */
function AppStatus({ service }: { service: Service }) {
  const { system } = useDashboard().data;
  const away = awayReason(service);
  // An away machine's banner just below says why, with what to do.
  if (away) return null;
  if (!isInstalled(service)) return <Summary>{`${service.name} isn’t installed.`}</Summary>;
  const running = isRunning(service);
  const memory = system.memory_by_owner?.[service.id] || 0;
  const graphics = system.gpu?.by_owner?.[service.id] || 0;
  const share = system.disk_usage?.owners?.[service.id];
  const disk = (share?.data || 0) + (share?.program || 0);
  const uses = [
    running && memory > 0 && `${bytes(memory)} of memory`,
    running && graphics > 0 && `${bytes(graphics)} of graphics memory`,
    disk > 0 && `${bytes(disk)} of disk`,
  ].filter(Boolean);
  // The memory it takes of its machine; disk stays a figure in the sentence, as its data may be on any drive.
  const meter = running && memory > 0 && system.memory.total > 0 && (
    <Meter
      label="Memory"
      percent={(memory / system.memory.total) * 100}
      detail={`${bytes(memory)} of ${bytes(system.memory.total)}`}
    />
  );
  return (
    <Summary tone={stateTone(service.display_state)} picture={meter || undefined}>
      {`${service.name} is ${statusText(service).toLowerCase().replace('…', '')}.${uses.length ? ` It uses ${uses.join(' and ')}.` : ''}`}
    </Summary>
  );
}

export function AppDetailPage({ id, tab }: { id: string; tab: string }) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const service = data.services.services.find((item) => item.id === id)!;
  // An app on another machine opens with that machine selected, so its figures are that machine's
  // (once per app, so choosing another later sticks). The page says so, with the way back.
  const { current, machines, select, many } = useMachine();
  const shownFor = useRef('');
  const [cameFromMachine, setCameFromMachine] = useState('');
  useEffect(() => {
    if (!many || !service.machine || shownFor.current === id) return;
    shownFor.current = id;
    if (service.machine !== current.id) {
      const from = current.id;
      void select(service.machine).then(() => setCameFromMachine(from));
    }
  }, [many, id, service.machine, current.id, select]);
  const previous = machines.find((machine) => machine.id === cameFromMachine && machine.id !== current.id);
  const registry = useMcpRegistry();
  const connectors = connectorsFor(registry.data?.servers || [], id);
  const mcp = connectors[0];
  const chat = useReach(mcp);
  const installed = isInstalled(service);
  const address = service.ui?.state === 'ready' && service.ui.url ? service.ui.url : '';
  const hasDevices =
    installed &&
    Boolean(address) &&
    (Boolean(service.mobile && 'clients' in service.mobile) || service.stage === 'optional' || id === 'vaultwarden');
  const hasSettings = Boolean(service.configuration?.length);
  const base = `/apps/${id}`;
  const tabs = [
    { label: 'Overview', to: base, key: 'overview' },
    ...(mcp ? [{ label: 'Chat', to: `${base}/chat`, key: 'chat' }] : []),
    ...(hasSettings ? [{ label: 'Settings', to: `${base}/settings`, key: 'settings' }] : []),
    ...(installed && isAdmin ? [{ label: 'Advanced', to: `${base}/advanced`, key: 'advanced' }] : []),
  ];
  const active = tabs.some((item) => item.key === tab) ? tab : 'overview';

  return (
    <div className="page">
      <PageHeader
        breadcrumb={
          cameFrom() === '/'
            ? { label: 'Home', to: '/' }
            : { label: 'Apps', to: installed ? '/apps' : '/apps/discover' }
        }
        title={
          <span className="title-with-icon">
            <AppIcon id={service.id} size="xl" />
            <span>
              {service.name}
              <small>
                <StatusBadge state={service.display_state} service={service} />
                {mcp?.state === 'live' && (
                  <Badge tone={chat.reach === 'reachable' ? 'gray' : 'amber'}>
                    <Plug /> {chat.reach === 'reachable' ? 'In chat' : 'Chat can’t reach it'}
                  </Badge>
                )}
              </small>
            </span>
          </span>
        }
        actions={<HeaderActions service={service} />}
      />
      {previous && (
        <Callout
          icon={MonitorSmartphone}
          title={`Showing ${current.name}`}
          action={
            <Button
              size="sm"
              onClick={() => {
                void select(previous.id);
                navigate('/apps');
              }}
            >
              Back to {previous.name}
            </Button>
          }
        >
          {service.name} runs there, so the dashboard switched to it.
        </Callout>
      )}
      <AppStatus service={service} />
      {/* The banner speaks for the selected machine, so only while that is this app's. */}
      {(!service.machine || service.machine === current.id) && <MachineBanner />}
      <JobProgress service={service} />
      {tabs.length > 1 && <Tabs label={`${service.name} sections`} items={tabs} />}
      {active === 'overview' && <Overview service={service} address={address} devices={hasDevices} />}
      {active === 'chat' && mcp && (
        <McpPanel server={mcp} connectors={connectors} appName={service.name} reload={() => void registry.reload()} />
      )}
      {active === 'settings' && <ConfigurationForm service={service} />}
      {active === 'advanced' && <AdvancedTab service={service} mcp={mcp} reloadMcp={() => void registry.reload()} />}
    </div>
  );
}
