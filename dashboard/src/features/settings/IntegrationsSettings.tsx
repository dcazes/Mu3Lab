import { ChevronDown, ChevronRight, MessageSquare, Plug, PlugZap } from 'lucide-react';
import { useState } from 'react';
import type { McpServer } from '../../api';
import type { ChatAssistant } from '../../api/models';
import { AppIcon } from '../../components/AppIcon';
import { Button, LinkButton } from '../../components/Button';
import { Callout, Card, Collapsible, EmptyState, PageHeader } from '../../components/Layout';
import { PageHelp } from '../../components/PageHelp';
import { Badge, Dot } from '../../components/Status';
import { Summary } from '../../components/Viz';
import { Link } from '../../lib/router';
import { isEverydayApp, isInstalled, isRunning, type Tone } from '../../lib/services';
import { useAction } from '../../lib/useAction';
import {
  mcpSummary,
  nextMcpStep,
  openChatFor,
  primaryConnectors,
  queueMcp,
  reach,
  type Reach,
  setsUpAutomatically,
  unreachableText,
  useMcpRegistry,
} from '../integrations/mcp';
import { StartApp } from './StartApp';
import { useDashboard, useIsAdmin } from '../../state/dashboard';

/** The assistant's own line, with the server's "connector is failed" put in words people use. */
function assistantNote(appName: string, detail: string) {
  const text = unreachableText(appName, false, detail);
  return text === detail ? `Assistant: ${detail}` : text;
}

const REACH_COLOR: Record<Reach, string> = {
  reachable: 'var(--green)',
  unreachable: 'var(--amber)',
  off: 'var(--text-3)',
};
const REACH_LABEL: Record<Reach, string> = {
  reachable: 'Reachable from chat',
  unreachable: 'Not reachable',
  off: 'Off or waiting',
};

/** Every app as one bar split by whether chat can use it now, with what each colour means. */
function ReachBar({ counts }: { counts: Record<Reach, number> }) {
  const total = counts.reachable + counts.unreachable + counts.off;
  const kinds = (Object.keys(REACH_LABEL) as Reach[]).filter((kind) => counts[kind] > 0);
  return (
    <div className="reach-bar">
      <div
        className="viz-drive-bar"
        role="img"
        aria-label={kinds.map((kind) => `${counts[kind]} ${REACH_LABEL[kind].toLowerCase()}`).join(', ')}
      >
        {kinds.map((kind) => (
          <i
            key={kind}
            style={{ width: `${(counts[kind] / total) * 100}%`, background: REACH_COLOR[kind] }}
            title={`${REACH_LABEL[kind]}: ${counts[kind]}`}
          />
        ))}
      </div>
      <ul className="viz-legend">
        {kinds.map((kind) => (
          <li key={kind}>
            <span>
              <i style={{ background: REACH_COLOR[kind] }} aria-hidden="true" />
              {REACH_LABEL[kind]}
              <span>{counts[kind]}</span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function IntegrationRow({
  server,
  assistant,
  gatewayDown,
  reload,
}: {
  server: McpServer;
  /** The app's assistant in chat, when the chat app reports one. */
  assistant?: ChatAssistant;
  /** The tool gateway is stopped, so chat can't reach any app. */
  gatewayDown: boolean;
  reload: () => void;
}) {
  const { pending, run } = useAction();
  const { data } = useDashboard();
  const appName = data.services.services.find((service) => service.id === server.service_id)?.name || server.name;
  const blocked = reach(server, assistant, gatewayDown) === 'unreachable';
  const summary = mcpSummary(server, appName, !blocked);
  const cut = blocked && server.state === 'live';
  const next = nextMcpStep(server);
  // Preparing a stopped app's connection is an advanced step; keep it on the app's Chat tab.
  const step = next?.action === 'prepare' ? null : next;
  return (
    <div className="row integration-row">
      <Link to={`/apps/${server.service_id}/chat`} className="row-main">
        <AppIcon id={server.service_id} />
        <span className="row-text">
          {/* The app's own name; the connector's name ("… MCP") is a technical detail on its page. */}
          <b title={server.name}>{appName}</b>
          <small>{cut ? unreachableText(appName, gatewayDown, assistant?.detail) : summary.detail}</small>
          {/* Why the app's assistant is not in chat yet; a ready one needs no extra line, and a stopped
              app's is explained once for the whole group. */}
          {!cut && assistant && assistant.status !== 'ready' && !['stopped', 'unavailable'].includes(server.state) && (
            <small>{assistantNote(appName, assistant.detail)}</small>
          )}
        </span>
      </Link>
      <Badge tone={summary.tone}>
        <Dot tone={summary.tone} />
        {summary.label}
      </Badge>
      <span className="row-actions">
        {step?.action === 'chat' ? (
          <Button size="sm" icon={MessageSquare} onClick={() => openChatFor(server)}>
            Chat
          </Button>
        ) : step ? (
          <Button
            size="sm"
            icon={PlugZap}
            loading={pending === step.action}
            onClick={async () => {
              await run(step.action, () => queueMcp(server, step.action as 'install' | 'prepare'), 'Connecting…');
              window.setTimeout(reload, 1200);
            }}
          >
            {step.action === 'install' ? 'Connect' : step.label}
          </Button>
        ) : !setsUpAutomatically(server) && server.state === 'authentication_required' ? (
          <LinkButton size="sm" to={`/apps/${server.service_id}/chat`}>
            Add credential
          </LinkButton>
        ) : (
          <span className="row-action-placeholder" />
        )}
        <Link
          to={`/apps/${server.service_id}/chat`}
          className="btn btn-ghost btn-sm btn-icon"
          aria-label={`Manage ${appName}`}
        >
          <ChevronRight />
        </Link>
      </span>
    </div>
  );
}

/** Stopped apps' integrations in one folded row: they all wait for the same thing. */
function StoppedRows({ servers, row }: { servers: McpServer[]; row: (server: McpServer) => JSX.Element }) {
  const [open, setOpen] = useState(false);
  if (!servers.length) return null;
  if (open) return <>{servers.map(row)}</>;
  return (
    <button type="button" className="row row-more" aria-expanded={false} onClick={() => setOpen(true)}>
      <ChevronDown />
      <span className="row-more-text">
        {servers.length} {servers.length === 1 ? 'app is' : 'apps are'} stopped
        <small>Their integrations and assistants come back when each app starts.</small>
      </span>
      <span className="row-more-icons" aria-hidden="true">
        {servers.slice(0, 8).map((server) => (
          <AppIcon key={server.id} id={server.service_id} size="sm" />
        ))}
      </span>
    </button>
  );
}

/** Installed apps Mu3Lab has no chat integration for yet, so every app is accounted for. */
function WithoutIntegration({ servers }: { servers: McpServer[] }) {
  const { data } = useDashboard();
  const covered = new Set(servers.map((server) => server.service_id));
  const apps = data.services.services.filter(
    (service) => isEverydayApp(service) && isInstalled(service) && !covered.has(service.id),
  );
  if (!apps.length) return null;
  return (
    <Card
      title="No integration yet"
      description="Mu3Lab doesn’t offer a reviewed chat integration for these apps yet. Each one is added only after its code is checked."
      flush
    >
      <section className="rows" aria-label="Apps without an integration">
        {apps.map((service) => (
          <div className="row" key={service.id}>
            <Link to={`/apps/${service.id}`} className="row-main">
              <AppIcon id={service.id} />
              <span className="row-text">
                <b>{service.name}</b>
                <small>Not available in chat yet</small>
              </span>
            </Link>
          </div>
        ))}
      </section>
    </Card>
  );
}

export function IntegrationsSettings() {
  const registry = useMcpRegistry();
  const servers = primaryConnectors(registry.data?.servers || []);
  const automatic = servers.filter(setsUpAutomatically);
  const manual = servers.filter((server) => !setsUpAutomatically(server));
  // Connected first, then the ones to act on; stopped apps fold into one row at the end.
  const rank = (server: McpServer) => (server.state === 'live' ? 0 : 1);
  const awake = automatic.filter((server) => server.state !== 'stopped').sort((a, b) => rank(a) - rank(b));
  const asleep = automatic.filter((server) => server.state === 'stopped');
  const reload = () => void registry.reload();
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const assistants = data.chat.assistants || [];
  const assistantFor = (server: McpServer) => assistants.find((item) => item.id === server.service_id);
  const gateway = data.services.services.find((service) => service.id === 'contextforge');
  const gatewayDown = Boolean(gateway && !isRunning(gateway));
  const counts = { reachable: 0, unreachable: 0, off: 0 };
  for (const server of servers) counts[reach(server, assistantFor(server), gatewayDown)] += 1;
  const tone: Tone = counts.unreachable ? 'amber' : counts.reachable ? 'green' : 'gray';
  const row = (server: McpServer) => (
    <IntegrationRow
      key={server.id}
      server={server}
      assistant={assistantFor(server)}
      gatewayDown={gatewayDown}
      reload={reload}
    />
  );
  return (
    <>
      <PageHeader
        title="Chat integrations"
        description="Connect supported apps to chat. The tool gateway chooses which of their tools chat can use."
      />
      <PageHelp>
        <p>An integration lets chat use one of your apps, such as searching your photos or reading your documents.</p>
        <p>
          Connecting creates a credential for that app only. The tool gateway then decides which of its tools chat may
          use.
        </p>
        <p>An app that is stopped can’t be reached from chat until it starts again.</p>
      </PageHelp>
      {registry.data && servers.length > 0 && (
        <Summary tone={tone} picture={<ReachBar counts={counts} />}>
          {`${counts.reachable} of ${servers.length} apps can be used from chat.`}
          {counts.unreachable > 0 &&
            ` ${counts.unreachable} can’t be reached${gatewayDown ? ': the tool gateway is stopped' : ''}.`}
          {counts.off > 0 &&
            ` ${counts.off} ${counts.off === 1 ? 'is' : 'are'} off or waiting for ${counts.off === 1 ? 'its' : 'their'} app${manual.length ? ' or a credential' : ''}.`}
        </Summary>
      )}
      {gatewayDown && servers.length > 0 && (
        <Callout tone="warning" title="The tool gateway is stopped" action={<StartApp id="contextforge" />}>
          It lets chat use your apps’ tools, so chat can’t reach any app until it runs.
        </Callout>
      )}
      {!registry.data ? (
        <p className="muted">{registry.error || 'Loading integrations…'}</p>
      ) : !servers.length ? (
        <>
          <WithoutIntegration servers={servers} />
          <EmptyState
            icon={Plug}
            title="No integrations yet"
            action={<LinkButton to="/apps/discover">Discover apps</LinkButton>}
          >
            Integrations appear here for installed apps that support chat.
          </EmptyState>
        </>
      ) : (
        <>
          <Card
            title="Set up automatically"
            description="Mu3Lab creates the credentials when you connect. Each app's assistant is the same for everyone; the tool gateway chooses its tools and logs every call."
            actions={
              isAdmin && (
                <LinkButton size="sm" to="/apps/contextforge">
                  Manage tools
                </LinkButton>
              )
            }
            flush
          >
            <section className="rows" aria-label="Set up automatically">
              {automatic.length ? (
                <>
                  {awake.map(row)}
                  <StoppedRows servers={asleep} row={row} />
                </>
              ) : (
                <p className="muted card-pad">None yet.</p>
              )}
            </section>
          </Card>
          {manual.length > 0 && (
            <Card
              title="Needs your credential"
              description="Create a credential in the app, then add it to Mu3Lab to connect the integration."
              flush
            >
              <section className="rows" aria-label="Manual integration">
                {manual.map(row)}
              </section>
            </Card>
          )}
          <WithoutIntegration servers={servers} />
          <Collapsible title="How integrations are secured">
            <ul className="bullets">
              <li>Credentials are scoped to one app, stored encrypted, and never shown again.</li>
              <li>Tools become available only after the connection is verified.</li>
              <li>Chat reaches apps only through the tool gateway, which checks who is asking and logs every call.</li>
              <li>Tools that change data run without asking; switch off any you don't want in the tool gateway.</li>
              <li>Vaultwarden and infrastructure services are never exposed to chat.</li>
            </ul>
            {registry.data.policy && <p className="muted">{registry.data.policy}</p>}
          </Collapsible>
        </>
      )}
    </>
  );
}
