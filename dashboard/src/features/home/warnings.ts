import { AlertTriangle, DatabaseBackup, HardDrive, type LucideIcon, Server } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import type { DismissedResponse, Metric } from '../../api';
import { postJsonApi } from '../../api/client';
import { needsAttention } from '../../lib/services';
import { driveFree, driveTone } from '../../components/Viz';
import { bytes } from '../../lib/format';
import { useDashboard, useIsAdmin, useMachine } from '../../state/dashboard';
import { displayName, notAnswering } from '../machines/machineText';
import { useCoreSetupActive } from './CoreSetupProgress';

export interface HomeNotice {
  key: string;
  /** What dismissing it records; empty for progress, which clears by itself. */
  warnings: string[];
  icon: LucideIcon;
  /** Red when something failed, amber when someone should look (the Tone Rule). */
  tone: 'amber' | 'red';
  title: string;
  /** Why, or what happens if it is left. */
  detail: string;
  /** The button: where it leads, in words. */
  action: string;
  /** Further warnings folded into this row, such as a second backup warning. */
  more: number;
  to: string;
}

/**
 * Warnings the person dismissed, on all their devices. Each warning is named by what it says and
 * when its problem began, so a dismissal lasts only while that same problem continues.
 */
function useDismissed() {
  const { data, refresh } = useDashboard();
  // Hidden at once on a click, before the server has answered.
  const [pending, setPending] = useState<string[]>([]);
  const dismissed = [...(data.dismissed || []), ...pending];
  const dismiss = (warnings: string[]) => {
    setPending((current) => [...current, ...warnings]);
    Promise.all(warnings.map((warning) => postJsonApi<DismissedResponse>('/api/v1/dismissed', { warning })))
      .then(() => refresh())
      .catch(() => {
        setPending((current) => current.filter((item) => !warnings.includes(item)));
        toast.error('That warning could not be hidden. Try again.');
      });
  };
  return [dismissed, dismiss] as const;
}

/** Amber or red on the same figure and levels as the System chip and every drive bar (the server's percent, driveTone). */
export function lowOnSpace(drive: Pick<Metric, 'total' | 'percent'>) {
  return drive.total > 0 && driveTone(drive.percent) !== 'green';
}

/** Home's warnings and the apps at work; the sidebar's status counts the same warnings. */
export function useHomeNotices() {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const { current } = useMachine();
  const [dismissed, dismiss] = useDismissed();
  // Machines that stopped answering: their apps fold into the machine's one notice (or the
  // selected machine's banner), instead of a row each that says the same thing.
  const down = new Set((data.machines ?? []).filter(notAnswering).map((machine) => machine.id));
  const failing = data.services.services.filter(needsAttention);
  const onDown = (service: (typeof failing)[number]) => Boolean(service.machine && down.has(service.machine));
  // The core apps' own progress card covers them while their setup runs.
  const coreActive = useCoreSetupActive();
  const coreApps = new Set(coreActive ? (data.core.apps || []).map((app) => app.service_id) : []);
  // Apps at work, which Home shows as one notice with their turns.
  const working = data.services.services.filter((service) => !coreApps.has(service.id));
  const setupIncomplete = data.provisioning.available && !data.provisioning.complete;
  const setupFailed = setupIncomplete && (data.provisioning.blocked || data.core.current_job?.state === 'failed');
  const worker = data.system.worker_state || '';
  const workerDown = data.system.ok && !['', 'active', 'activating', 'unknown'].includes(worker);
  const warning = (
    key: string,
    id: string,
    title: string,
    detail: string,
    to: string,
    action: string,
    tone: HomeNotice['tone'] = 'amber',
    icon: LucideIcon = AlertTriangle,
  ): HomeNotice => ({ key, warnings: [id], icon, tone, title, detail, action, more: 0, to });
  const notices: HomeNotice[] = [
    // Nothing runs without these two, so they lead.
    ...(data.system.ok && !data.system.docker_ready
      ? [
          warning(
            'docker',
            'docker|down',
            'Docker isn’t reachable',
            'Apps can’t start or run until it is.',
            '/settings/system',
            'See details',
            'red',
          ),
        ]
      : []),
    ...(workerDown
      ? [
          warning(
            'worker',
            `worker|${worker}`,
            `Mu3Lab’s background worker is ${worker}`,
            'Installs, backups and repairs wait until it runs again.',
            '/settings/system',
            'See details',
            'red',
          ),
        ]
      : []),
    // The button that tries again sits in System settings.
    ...(setupFailed
      ? [
          warning(
            'setup-failed',
            `setup-failed|${data.core.current_job?.id || ''}`,
            'A setup step didn’t finish',
            'Some apps wait for it.',
            '/settings/system',
            'Try again',
            'red',
          ),
        ]
      : []),
    // Administrators can make room; each drive on its own. A dismissal lasts until it turns from amber to red.
    ...(isAdmin && data.system.ok
      ? [{ mount: 'main', name: 'The main drive', role: '', ...data.system.disk }, ...(data.system.drives || [])]
          .filter(lowOnSpace)
          .map((drive) => {
            const free = bytes(driveFree(drive));
            return warning(
              `disk-${drive.mount}`,
              `disk|${drive.mount}|${driveTone(drive.percent)}`,
              `${drive.name}${drive.role === 'backups' ? ', the backup drive,' : ''} is ${Math.round(drive.percent)}% full`,
              `${free} left. ${drive.role === 'backups' ? 'Backups stop' : 'Installs and updates fail'} once it is full.`,
              // The main drive holds the apps, which System lists one by one; Storage lists the rest.
              drive.mount === 'main' ? '/settings/system' : '/settings/storage',
              'See what uses it',
              driveTone(drive.percent) === 'red' ? 'red' : 'amber',
              HardDrive,
            );
          })
      : []),
    // Another machine that stopped answering (the selected one has its own banner above).
    ...(data.machines ?? [])
      .filter((machine) => notAnswering(machine) && machine.id !== current.id)
      .map((machine) => {
        const apps = failing.filter((service) => service.machine === machine.id);
        const which = apps.length === 1 ? apps[0].name : apps.length ? `its ${apps.length} apps` : 'its apps';
        return warning(
          `machine-${machine.id}`,
          `machine|${machine.id}|${machine.state_since}`,
          `${displayName(machine.name)} isn’t answering`,
          `${which.charAt(0).toUpperCase()}${which.slice(1)} can’t be opened.`,
          `/settings/machine/${encodeURIComponent(machine.id)}`,
          'See details',
          'amber',
          Server,
        );
      }),
    ...failing
      .filter((service) => !onDown(service))
      .map((service) =>
        warning(
          service.id,
          // An app that recovered in between has a newer last success, so a new failure shows again.
          `app|${service.id}|${service.display_state}|${service.reason}|${service.checks?.process?.last_success_at || ''}`,
          `${service.name} needs attention`,
          service.reason ?? '',
          `/apps/${service.id}`,
          'See what’s wrong',
          'red',
        ),
      ),
  ].filter((item) => !dismissed.includes(item.warnings[0]));
  // Sent to administrators only, and only while backups fall behind the schedule. They share one
  // page, so they share one row: the first (most basic) problem leads and the rest are counted.
  const backups = (setupIncomplete ? [] : data.backup_attention || [])
    .map((item) => ({ ...item, warning: `backup|${item.key}|${item.message}` }))
    .filter((item) => !dismissed.includes(item.warning));
  if (backups.length)
    notices.push({
      key: 'backups',
      warnings: backups.map((item) => item.warning),
      icon: DatabaseBackup,
      tone: 'amber',
      title: 'Backups need a look',
      detail: backups[0].message,
      action: 'Open Backups',
      more: backups.length - 1,
      to: '/settings/backups',
    });
  // Administrators only: a new drive to set up, or a drive with shared folders that is missing.
  const storage = (setupIncomplete ? [] : data.storage_attention || [])
    .map((item) => ({ ...item, warning: `storage|${item.key}|${item.message}` }))
    .filter((item) => !dismissed.includes(item.warning));
  if (storage.length)
    notices.push({
      key: 'storage',
      warnings: storage.map((item) => item.warning),
      icon: HardDrive,
      tone: 'amber',
      title: 'Storage needs a look',
      detail: storage[0].message,
      action: 'Open Storage',
      more: storage.length - 1,
      to: '/settings/storage',
    });
  const count = notices.reduce((total, item) => total + 1 + item.more, 0);
  return { notices, working, count, dismiss };
}
