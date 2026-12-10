import { AlertTriangle, Cpu, KeyRound, Plug, Share2, UserPlus } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { type AppSizesResponse, type InstallPlanResponse, postJsonApi, type Service } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { Callout, Card, Facts, PageHeader, Tabs } from '../../components/Layout';
import { Menu } from '../../components/Menu';
import { Badge, Dot, StatusBadge } from '../../components/Status';
import { CopyField } from '../../components/CopyField';
import { bytes, humanize, relativeTime } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { cameFrom, Link } from '../../lib/router';
import { isInstalled, isRunning, isWorking, launchTarget, statusText } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin, useMachine } from '../../state/dashboard';
import { McpPanel } from '../integrations/McpPanel';
import { connectorsFor, useMcpRegistry, useReach } from '../integrations/mcp';
import { MachineBanner } from '../machines/MachineBanner';
import { AdvancedTab } from './AdvancedTab';
import { OldCopy, RunsOn } from './AppMachine';
import { LostAppActions } from './LostApp';
import { ConfigurationForm } from './ConfigurationForm';
import { DevicesSection } from './DevicesSection';
import { InstallOnDialog } from './InstallOnDialog';
import { sizeLabel } from './InstallPlanDialog';
import { JobProgress } from './JobProgress';
import { UninstallDialog } from './UninstallDialog';
import { ACTIONS, type ServiceAction, useServiceActions } from './useServiceActions';

const COMPUTE_LABEL: Record<string, string> = { cpu: 'CPU', nvidia: 'NVIDIA GPU', amd: 'AMD GPU' };

function HeaderActions({ service }: { service: Service }) {
  const { pending, perform, actions } = useServiceActions(service);
  const { current } = useMachine();
  const [uninstalling, setUninstalling] = useState(false);
  const target = launchTarget(service);
  const primaryAction = (['start', 'install', 'retry_setup'] as ServiceAction[]).find((action) =>
    actions.includes(action),
  );
  const menuActions = actions.filter((action) => action !== primaryAction || target);
  // With more than one machine, Install asks which one first (its dialog is the confirmation).
  const plan = useApi<InstallPlanResponse>(
    actions.includes('install') ? `/api/v1/install-plan?ids=${encodeURIComponent(service.id)}` : null,
  );
  const placing = plan.data?.apps.find((app) => app.id === service.id);
  const [choosing, setChoosing] = useState(false);
  const run = (action: ServiceAction) =>
    action === 'install' && placing && placing.machines.length > 1 ? setChoosing(true) : void perform(action);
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
      {choosing && placing && (
        <InstallOnDialog
          name={service.name}
          here={current.id}
          plan={placing}
          description={ACTIONS.install.confirm ?? ''}
          pending={pending === 'install'}
          onClose={() => setChoosing(false)}
          onInstall={(machine) => {
            setChoosing(false);
            void perform('install', { machine });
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
        title={`${compute.wanted === 'cpu' ? 'A' : 'An'} ${COMPUTE_LABEL[compute.wanted] || compute.wanted} version is available`}
        action={
          <Button loading={switching === 'switch'} onClick={() => void switchCompute()}>
            Switch to {compute.wanted === 'cpu' ? 'CPU' : 'GPU'} version
          </Button>
        }
      >
        {service.name} runs its {COMPUTE_LABEL[compute.running] || compute.running} version, but this computer is set to
        use {COMPUTE_LABEL[compute.wanted] || compute.wanted}. Switching downloads the other version and restarts{' '}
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
  // With more than one machine, "Runs on" names the machine and the graphics-card build says "Version".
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
              ? [
                  {
                    label: manyMachines ? 'Version' : 'Runs on',
                    value: COMPUTE_LABEL[service.compute.running] || service.compute.running,
                  },
                ]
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
            { label: 'Resources', value: <Resources service={service} /> },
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

/** What the app uses now, or what installing it takes. */
function Resources({ service }: { service: Service }) {
  const { data } = useDashboard();
  const installed = isInstalled(service);
  const size = useApi<AppSizesResponse>(installed ? null : `/api/v1/app-sizes?ids=${encodeURIComponent(service.id)}`, {
    interval: (sizes) => (sizes && sizes.measured ? 0 : 10000),
  }).data?.apps?.[service.id];
  if (!installed) return <>{sizeLabel(size)}</>;
  const system = data.system;
  const disk = system.disk_usage?.owners?.[service.id];
  const graphics = system.gpu?.by_owner?.[service.id];
  return (
    <span className="inline wrap">
      Memory {bytes(system.memory_by_owner?.[service.id] || 0)}
      {graphics ? ` · Graphics memory ${bytes(graphics)}` : ''}
      {system.disk_usage ? ` · Disk ${bytes((disk?.data || 0) + (disk?.program || 0))}` : ''}
    </span>
  );
}

export function AppDetailPage({ id, tab }: { id: string; tab: string }) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const service = data.services.services.find((item) => item.id === id)!;
  // An app on another machine opens with that machine selected (once per app, so choosing another later sticks).
  const { current, select, many } = useMachine();
  const shownFor = useRef('');
  useEffect(() => {
    if (!many || !service.machine || shownFor.current === id) return;
    shownFor.current = id;
    if (service.machine !== current.id) {
      void select(service.machine);
      toast(`Showing ${service.machine_name}`);
    }
  }, [many, id, service.machine, service.machine_name, current.id, select]);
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
