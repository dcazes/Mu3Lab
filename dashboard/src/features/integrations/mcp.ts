import { type McpRegistryResponse, type McpServer, postApi } from '../../api';
import type { ChatAssistant } from '../../api/models';
import { isRunning, type Tone } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { navigate } from '../../lib/router';
import { useDashboard } from '../../state/dashboard';

export const setsUpAutomatically = (server: McpServer) => server.auth.auto_provision || server.auth.type === 'none';

export function mcpTone(state: McpServer['state']): Tone {
  if (state === 'live') return 'green';
  if (['degraded', 'failed', 'incompatible'].includes(state)) return 'red';
  if (state === 'starting') return 'blue';
  if (state === 'authentication_required') return 'amber';
  return 'gray';
}

export const mcpStateLabel: Record<McpServer['state'], string> = {
  live: 'Connected',
  degraded: 'Not answering',
  authentication_required: 'Needs credential',
  disabled: 'Not connected',
  prepared: 'Prepared',
  unavailable: 'Unavailable',
  starting: 'Connecting',
  incompatible: 'Doesn’t fit',
  failed: 'Failed',
  stopped: 'App stopped',
};

/** A short, plain-language status line for a connection. */
export function mcpSummary(
  server: McpServer,
  appName: string,
  /** False when the connection is made but chat can't get through to the app right now. */
  reachable = true,
): { label: string; tone: Tone; detail: string } {
  switch (server.state) {
    case 'live':
      return {
        label: reachable ? 'Connected' : 'Connected, not reachable',
        tone: reachable ? 'green' : 'amber',
        detail: `${server.tools.length} tool${server.tools.length === 1 ? '' : 's'} offered; the tool gateway chooses which chat uses`,
      };
    case 'stopped':
      return { label: 'App stopped', tone: 'gray', detail: `Start ${appName} to use it from chat.` };
    case 'authentication_required':
      return server.auth.auto_provision
        ? {
            label: server.enabled ? 'Waiting' : 'Ready to connect',
            tone: 'gray',
            detail: server.error || 'Mu3Lab creates the credential when you connect.',
          }
        : { label: 'Needs credential', tone: 'amber', detail: `Add a credential from ${appName} to connect.` };
    case 'disabled':
    case 'prepared':
      return { label: 'Not connected', tone: 'gray', detail: 'Connect to let chat use this app.' };
    case 'starting':
      return { label: 'Connecting', tone: 'blue', detail: 'Verifying the connection…' };
    case 'unavailable':
      return { label: 'Unavailable', tone: 'gray', detail: server.error || `Install ${appName} first.` };
    default:
      return { label: mcpStateLabel[server.state], tone: mcpTone(server.state), detail: server.error || '' };
  }
}

export function useMcpRegistry() {
  const { data } = useDashboard();
  return useApi<McpRegistryResponse>(data.identity.writes_enabled ? '/api/v1/mcp/servers' : null, {
    // Only a connection that is starting changes on its own.
    interval: (registry) => (registry?.servers?.some((server) => server.state === 'starting') ? 3000 : 0),
  });
}

export type McpAction = 'prepare' | 'install' | 'restart' | 'disable' | 'verify' | 'update' | 'switch';

/** An app's connectors: the enabled one first, then the default, then the rest. */
export function connectorsFor(servers: McpServer[], serviceId: string): McpServer[] {
  const rank = (server: McpServer) => (server.enabled ? 0 : server.review?.preferred ? 1 : 2);
  return servers.filter((server) => server.service_id === serviceId).sort((a, b) => rank(a) - rank(b));
}

/** One connector per app: the one chat uses, or would use once connected. */
export function primaryConnectors(servers: McpServer[]): McpServer[] {
  const seen = new Set<string>();
  return servers.flatMap((server) => {
    if (seen.has(server.service_id)) return [];
    seen.add(server.service_id);
    return [connectorsFor(servers, server.service_id)[0]];
  });
}

export const queueMcp = (server: McpServer, action: McpAction) => postApi(`/api/v1/mcp/servers/${server.id}/${action}`);

/** The one thing a user should do next for this connection, if anything. */
export function nextMcpStep(server: McpServer): { action: McpAction | 'chat'; label: string } | null {
  if (server.state === 'live') return { action: 'chat', label: 'Open chat' };
  if (server.review?.status !== 'accepted') return null;
  if (server.state === 'stopped') return server.prepared ? null : { action: 'prepare', label: 'Prepare' };
  if (['unavailable', 'starting'].includes(server.state)) return null;
  if (!server.auth.configured && !server.auth.auto_provision) return null;
  return { action: 'install', label: server.auth.configured ? 'Connect' : 'Create credential and connect' };
}

export function openChatFor(server: McpServer) {
  window.sessionStorage.setItem(
    'mu3lab.expectedMcp',
    JSON.stringify({ name: server.name, serviceId: server.service_id }),
  );
  navigate('/chat');
}

export type Reach = 'reachable' | 'unreachable' | 'off';

/** Whether chat can use an app now: connected and answering, connected but cut off, or not connected at all. */
export function reach(
  server: McpServer,
  assistant: Pick<ChatAssistant, 'status'> | undefined,
  gatewayDown: boolean,
): Reach {
  if (server.state === 'live')
    return gatewayDown || ['connector_down', 'failed'].includes(assistant?.status ?? '') ? 'unreachable' : 'reachable';
  return ['degraded', 'failed', 'incompatible'].includes(server.state) ? 'unreachable' : 'off';
}

/** ``reach`` for one connector, from what the dashboard already knows about the gateway and chat's assistants. */
export function useReach(server: McpServer | undefined) {
  const { data } = useDashboard();
  const gateway = data.services.services.find((service) => service.id === 'contextforge');
  const gatewayDown = Boolean(gateway && !isRunning(gateway));
  const assistant = data.chat.assistants?.find((item) => item.id === server?.service_id);
  return { gatewayDown, assistant, reach: server ? reach(server, assistant, gatewayDown) : ('off' as const) };
}

/** Why chat can't reach an app, in one sentence that names the cause and leaves the fix to the page's one callout. */
export function unreachableText(appName: string, gatewayDown: boolean, detail = ''): string {
  if (gatewayDown) return `Chat can’t reach ${appName}: the tool gateway is stopped.`;
  const state = /^Its chat connector is (.+)\.$/.exec(detail)?.[1];
  if (state) return `Chat can’t reach ${appName}: its connector is ${state === 'failed' ? 'not working' : state}.`;
  return detail || `Chat can’t reach ${appName} right now.`;
}
