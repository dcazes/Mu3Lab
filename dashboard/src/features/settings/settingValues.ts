import type { AiModels, AlertSettingsResponse, AutomationsResponse, Mu3LabUpdate } from '../../api';
import { driveFree, driveTone } from '../../components/Viz';
import { bytes, relativeTime } from '../../lib/format';
import { backupsOn, isInstalled, stateLabel, type Tone } from '../../lib/services';
import { useAppearance } from '../../lib/theme';
import { useApi } from '../../lib/useApi';
import { type DashboardData, useDashboard, useIsAdmin } from '../../state/dashboard';

/** How a setting is now, in a word or two, with a dot only where the state matters (the Tone Rule). */
export interface SettingValue {
  text: string;
  tone?: Tone;
}

const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

/** What the dashboard already knows, without asking for anything: the parts of the front page that show at once. */
export function knownValues(data: DashboardData): Record<string, SettingValue> {
  const values: Record<string, SettingValue> = {
    'home-devices': { text: 'Thermostat, camera' },
    'move-in': { text: 'Google, Dropbox' },
  };
  const signIns = data.services.services.filter(
    (service) => isInstalled(service) && service.identity && service.identity.mode !== 'none',
  );
  const unavailable = signIns.filter((service) => service.identity!.state === 'degraded').length;
  if (unavailable) values['sign-in'] = { text: `${unavailable} unavailable`, tone: 'amber' };
  else if (signIns.length) values['sign-in'] = { text: plural(signIns.length, 'app'), tone: 'green' };

  const voice = data.services.services.find((service) => service.id === 'livekit');
  values.voice =
    voice && isInstalled(voice)
      ? {
          text: stateLabel[voice.display_state],
          tone:
            voice.display_state === 'running' ? 'green' : voice.display_state === 'needs_attention' ? 'red' : 'gray',
        }
      : { text: 'Not installed' };

  const machines = data.machines ?? [];
  if (machines.length > 1) {
    const on = machines.filter((machine) => machine.state === 'on').length;
    values.machines = { text: `${on} of ${machines.length} on`, tone: on < machines.length ? 'gray' : 'green' };
  } else values.machines = { text: 'This computer' };

  if (data.system.ok) {
    const drives = [data.system.disk, ...(data.system.drives ?? [])].filter((drive) => drive.total > 0);
    const fullest = [...drives].sort((a, b) => b.percent - a.percent)[0];
    if (data.storage_attention?.length) values.storage = { text: 'Needs you', tone: 'amber' };
    else if (fullest && driveTone(fullest.percent) !== 'green')
      values.storage = { text: `${Math.round(fullest.percent)}% full`, tone: driveTone(fullest.percent) };
    else if (drives.length) values.storage = { text: `${bytes(driveFree(drives[0]))} free`, tone: 'green' };
  }

  const newest = data.system.backup.newest_backup_at;
  if (data.backup_attention?.length) values.backups = { text: 'Needs you', tone: 'amber' };
  else if (!backupsOn(data.services.services)) values.backups = { text: 'Off', tone: 'amber' };
  else if (newest) values.backups = { text: relativeTime(newest), tone: 'green' };
  return values;
}

const RUNS_ON: Record<string, string> = {
  local: 'On this server',
  outside: 'Outside providers',
};

/** Every setting as it is now, for the front page. The few the dashboard does not know arrive a moment later. */
export function useSettingValues(): Record<string, SettingValue> {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const { resolved } = useAppearance();
  const alerts = useApi<AlertSettingsResponse>('/api/v1/alerts/settings').data;
  const automations = useApi<AutomationsResponse>('/api/v1/automations').data;
  const models = useApi<AiModels>('/api/v1/ai/models').data;
  const update = useApi<Mu3LabUpdate>(isAdmin ? '/api/v1/system/update' : null).data;
  const values = knownValues(data);
  values.appearance = { text: `${resolved.theme.name}, ${resolved.dark ? 'dark' : 'light'}` };
  if (alerts?.devices)
    values.notifications = {
      text: alerts.devices.length ? `Bell and ${plural(alerts.devices.length, 'device')}` : 'Bell only',
    };
  if (automations?.automations) {
    const waiting = automations.pending?.length ?? 0;
    const on = automations.automations.filter((item) => (item.settings as { on?: boolean }).on === true).length;
    values.automations = waiting ? { text: `${waiting} waiting for you`, tone: 'amber' } : { text: `${on} on` };
  }
  const sources = models?.settings?.sources;
  if (sources?.length) values.ai = { text: sources.length > 1 ? 'This server and outside' : RUNS_ON[sources[0]] };
  if (update)
    values.system = update.available
      ? { text: 'Update ready', tone: 'blue' }
      : update.last_update?.state === 'needs_attention'
        ? { text: 'Needs you', tone: 'amber' }
        : { text: 'Up to date', tone: 'green' };
  return values;
}
