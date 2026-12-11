import {
  Bell,
  BellRing,
  Boxes,
  DatabaseBackup,
  Download,
  HardDrive,
  Network,
  Send,
  Server,
  Monitor,
  Smartphone,
  User,
  X,
  type LucideIcon,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import type { AlertSettingsResponse, OkResponse } from '../../api';
import { postJsonApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Callout, Card, PageHeader } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { Flow, setDriveWarning, Summary } from '../../components/Viz';
import { toastUndo } from '../../lib/undo';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { currentSubscription, deviceId, pushBlocker, turnOffHere, turnOnHere } from '../../lib/push';

function when(stamp: string) {
  return stamp ? new Date(stamp).toLocaleDateString(undefined, { dateStyle: 'medium' }) : '';
}

/** A phone or a computer, guessed from the browser's own name for the device. */
export const deviceType = (name: string) => (/android|iphone|ipad|ios|mobile|phone/i.test(name) ? 'Phone' : 'Computer');

/** The kinds of alert, in two groups, each with the icon that says what it is about. */
const GROUPS: { title: string; kinds: Record<string, LucideIcon> }[] = [
  { title: 'Server health', kinds: { backups: DatabaseBackup, storage: HardDrive, apps: Boxes, network: Network } },
  { title: 'Changes', kinds: { updates: Download, machines: Server, personal: User } },
];

/** Which of this person's devices is the one they are using now (its push address's id). */
function useThisDevice(settings: AlertSettingsResponse | null) {
  const [here, setHere] = useState('');
  useEffect(() => {
    let current = true;
    void currentSubscription()
      .then((subscription) => (subscription ? deviceId(subscription.endpoint) : ''))
      .then((id) => current && setHere(id))
      .catch(() => current && setHere(''));
    return () => {
      current = false;
    };
  }, [settings]);
  return here;
}

/**
 * Settings > Notifications: alerts on this phone or computer, the other devices that get them, and
 * which kinds to hear about. Alerts always show in the bell; this is about being told elsewhere.
 */
export function NotificationsSettings() {
  const { data, reload } = useApi<AlertSettingsResponse>('/api/v1/alerts/settings');
  const [settings, setSettings] = useState<AlertSettingsResponse | null>(null);
  const { pending, run } = useAction();
  const shown = settings ?? data;
  const here = useThisDevice(shown);
  const blocker = pushBlocker();
  const on = Boolean(here && shown?.devices.some((device) => device.id === here));

  const update = (next: AlertSettingsResponse | null | undefined) => {
    if (next) setSettings(next);
    else void reload().then((fresh) => fresh && setSettings(fresh));
  };
  // A switch saves at once: one or several kinds (a group's All on / All off) are heard or muted.
  const saveMuted = async (muted: string[], before?: string[]) => {
    const next = await run('kinds', () => putJsonApi<AlertSettingsResponse>('/api/v1/alerts/settings', { muted }));
    if (!next) return;
    update(next);
    if (before) toastUndo('Saved', () => void saveMuted(before), 'alert-kinds');
  };
  // Household-wide (administrators only): how full a drive gets before it turns amber and alerts.
  const saveDriveWarning = async (level: number, before: number) => {
    if (!shown) return;
    const muted = shown.kinds.filter((item) => item.muted).map((item) => item.id);
    const next = await run('drive', () =>
      putJsonApi<AlertSettingsResponse>('/api/v1/alerts/settings', { muted, drive_warning: level }),
    );
    if (!next) return;
    update(next);
    setDriveWarning(level);
    toastUndo('Saved', () => void saveDriveWarning(before, level), 'drive-warning');
  };
  const toggle = (kinds: string[], hear: boolean) => {
    if (!shown) return;
    const muted = shown.kinds.filter((item) => (kinds.includes(item.id) ? !hear : item.muted)).map((item) => item.id);
    void saveMuted(
      muted,
      shown.kinds.filter((item) => item.muted).map((item) => item.id),
    );
  };
  const others = (shown?.devices.length ?? 0) - (on ? 1 : 0);

  return (
    <>
      <PageHeader
        title="Notifications"
        description="Mu3Lab speaks up when something needs you: a backup that failed, a drive filling up, an app that stopped. Alerts always show in the bell; here you choose where else they reach you."
        help={
          <>
            <p>
              Alerts always show in the bell. Turning on notifications on a phone or computer also sends them there.
            </p>
            <p>
              Each switch below is a kind of alert; turning it off keeps that kind in the bell only. Switches save as
              soon as you move them.
            </p>
          </>
        }
      />
      {shown && (
        <Summary
          tone={shown.devices.length ? 'green' : 'gray'}
          picture={
            // Where an alert goes: the bell always, then this device, then your other ones.
            <Flow
              label="Where alerts reach you"
              steps={[
                { key: 'bell', icon: <Bell aria-hidden />, title: 'The bell', detail: 'Always', tone: 'green' },
                {
                  key: 'here',
                  icon: <Monitor aria-hidden />,
                  title: 'This device',
                  detail: on
                    ? 'Gets them'
                    : !shown.push_available
                      ? 'Not ready yet'
                      : blocker
                        ? 'Not on this browser'
                        : 'Off',
                  tone: on ? 'green' : 'gray',
                },
                {
                  key: 'others',
                  icon: <Smartphone aria-hidden />,
                  title: 'Your other devices',
                  detail: others ? `${others} ${others === 1 ? 'gets' : 'get'} them` : 'None',
                  tone: others ? 'green' : 'gray',
                },
              ]}
            />
          }
        >
          {shown.devices.length
            ? `Alerts reach ${shown.devices.length} ${shown.devices.length === 1 ? 'device' : 'devices'}${on ? ', this one included' : ''}, and always show in the bell.`
            : 'Alerts only show in the bell, no phone or computer is set up to hear them.'}
        </Summary>
      )}
      <Card
        title="This device"
        description="Get alerts here even when Mu3Lab isn’t open. The message goes straight to this device, encrypted, through its maker’s notification service."
      >
        {!shown ? null : !shown.push_available ? (
          <Callout title="Not ready yet">
            Phone and computer notifications need Mu3Lab’s installer to run once more (./install.sh).
          </Callout>
        ) : blocker ? (
          <Callout title="Not on this browser">{blocker}</Callout>
        ) : (
          <div className="row-actions">
            {on ? (
              <>
                <Button
                  icon={Send}
                  loading={pending === 'test'}
                  onClick={() =>
                    void run(
                      'test',
                      () => postJsonApi<OkResponse>('/api/v1/alerts/devices/test', {}),
                      (result) => result.message ?? 'Sent.',
                    )
                  }
                >
                  Send a test
                </Button>
                <Button
                  variant="ghost"
                  loading={pending === 'off'}
                  onClick={() => void run('off', turnOffHere).then(update)}
                >
                  Turn off here
                </Button>
              </>
            ) : (
              <Button
                variant="primary"
                icon={BellRing}
                loading={pending === 'on'}
                onClick={() =>
                  void run('on', () => turnOnHere(shown.public_key), 'Alerts will reach this device.').then(update)
                }
              >
                Turn on notifications here
              </Button>
            )}
          </div>
        )}
      </Card>
      {shown && shown.devices.length > 0 && (
        <Card title="Your devices" description="Every phone and computer where you turned notifications on.">
          <ul className="device-list">
            {shown.devices.map((device) => (
              <li key={device.id}>
                <Smartphone aria-hidden="true" />
                <span>
                  <b>
                    {device.device}
                    {device.id === here ? ' (this device)' : ''}
                  </b>
                  <small>
                    Since {when(device.created_at)}
                    {device.last_sent_at ? ` · last alert ${when(device.last_sent_at)}` : ''}
                  </small>
                </span>
                <Button
                  variant="ghost"
                  size="sm"
                  icon={X}
                  aria-label={`Stop alerts on ${device.device}`}
                  loading={pending === device.id}
                  onClick={() =>
                    void run(device.id, () =>
                      device.id === here
                        ? turnOffHere()
                        : postJsonApi<AlertSettingsResponse>('/api/v1/alerts/devices/remove', { id: device.id }),
                    ).then(update)
                  }
                />
              </li>
            ))}
          </ul>
        </Card>
      )}
      {shown && (
        <>
          <p className="muted">Turn off a kind to keep it in the bell only.</p>
          {GROUPS.map((group, index) => {
            // A kind the groups do not know yet lands under Changes.
            const known = GROUPS.flatMap((item) => Object.keys(item.kinds));
            const kinds = shown.kinds.filter((kind) =>
              index === GROUPS.length - 1 ? !known.includes(kind.id) || kind.id in group.kinds : kind.id in group.kinds,
            );
            return kinds.length ? (
              <section key={group.title} className="notify-group" aria-label={group.title}>
                <div className="you-group-head">
                  <h3>{group.title}</h3>
                  <span>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`All on, ${group.title}`}
                      disabled={pending === 'kinds'}
                      onClick={() =>
                        toggle(
                          kinds.map((kind) => kind.id),
                          true,
                        )
                      }
                    >
                      All on
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`All off, ${group.title}`}
                      disabled={pending === 'kinds'}
                      onClick={() =>
                        toggle(
                          kinds.map((kind) => kind.id),
                          false,
                        )
                      }
                    >
                      All off
                    </Button>
                  </span>
                </div>
                <Card flush>
                  <ul className="notify-list">
                    {kinds.map((kind) => {
                      const Icon = group.kinds[kind.id] ?? BellRing;
                      return (
                        <li key={kind.id}>
                          <label className="notify-row">
                            <Icon aria-hidden="true" />
                            <span>{kind.label}</span>
                            <input
                              type="checkbox"
                              role="switch"
                              aria-label={kind.label}
                              checked={!kind.muted}
                              disabled={pending === 'kinds'}
                              onChange={(event) => toggle([kind.id], event.target.checked)}
                            />
                          </label>
                          {kind.id === 'storage' && (
                            <div className="notify-level">
                              <span>Warn when a drive is</span>
                              <Segmented
                                label="Warn when a drive is"
                                value={String(shown.drive_warning ?? 85)}
                                options={[75, 85, 90].map((level) => ({
                                  value: String(level),
                                  label: `${level}% full`,
                                }))}
                                disabled={pending === 'drive'}
                                onChange={(value) => void saveDriveWarning(Number(value), shown.drive_warning ?? 85)}
                              />
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </Card>
              </section>
            ) : null;
          })}
        </>
      )}
    </>
  );
}
