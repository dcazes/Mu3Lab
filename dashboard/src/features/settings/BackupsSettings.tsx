import { FolderSearch } from 'lucide-react';
import { useState } from 'react';
import type { BackupProtection, BackupSchedule, PlatformBackupStatus } from '../../api';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { Card, Facts, PageHeader } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { bytes, relativeTime } from '../../lib/format';
import { Flow, type Run, Runs, Summary } from '../../components/Viz';
import { BACKUP_APP_ID, backupsOn, launchTarget } from '../../lib/services';
import { useDashboard } from '../../state/dashboard';
import { useApi } from '../../lib/useApi';
import { BackupCopySection, useBackupCopy } from './BackupCopy';
import { BackupLocationSection, useBackupLocation } from './BackupLocation';
import { BackupScheduleSection, describe, formatWhen, SCHEDULE_PATH } from './BackupSchedule';
import { RecoverySheetSection } from './RecoverySheet';

function protection(value: BackupProtection | null | undefined) {
  if (!value) return <Badge>Not backed up yet</Badge>;
  const when = value.completed_at ? ` · ${relativeTime(value.completed_at)}` : '';
  if (value.state === 'checked') return <Badge tone="green">{`Checked${when}`}</Badge>;
  if (value.state === 'missing') return <Badge tone="amber">No backup yet</Badge>;
  return <Badge tone="amber">{`${value.state === 'stale' ? 'Out of date' : 'Not checked yet'}${when}`}</Badge>;
}

type Panel = 'schedule' | 'drive' | 'copy';

/** The admin view: the sentence, the runs, where backups live (each step with its Change), then the rest. */
function BackupsAdmin() {
  const { data } = useDashboard();
  const backup = data.system.backup;
  const core = useApi<PlatformBackupStatus>('/api/v1/system/backups/platform');
  const schedule = useApi<BackupSchedule>(SCHEDULE_PATH);
  const location = useBackupLocation();
  const copy = useBackupCopy();
  const [panel, setPanel] = useState<Panel | null>(null);
  const browser = data.services.services.find((service) => service.id === BACKUP_APP_ID);
  const browserUrl = (browser && launchTarget(browser)?.url) || '';
  const sched = schedule.data;
  const place = location.data;
  const where = place?.drives.find((drive) => drive.current);
  const other = copy.data;
  const copyOn = Boolean(other?.machine_id);
  // The newest backup of Mu3Lab's core is the last run we can date; the check time stands in before one exists.
  const last = core.data?.platform?.completed_at || backup.last_verified_at || '';
  const scheduled = Boolean(sched && sched.frequency !== 'off');
  const verified = backup.state === 'verified';
  const problems = sched?.problems ?? [];

  const run = (key: string, state: Run['state'], when: string, what: string): Run => ({
    key,
    state,
    label: when ? `${formatWhen(when)} · ${what}` : what,
  });
  const backupRuns: Run[] = [
    ...(last ? [run('last', 'ok', last, 'backed up')] : []),
    ...(problems.length ? [run('failed', 'failed', '', `did not finish: ${problems.join('; ')}`)] : []),
    ...(scheduled && sched?.next_run_at ? [run('next', 'next', sched.next_run_at, 'next backup')] : []),
  ];
  if (!backupRuns.length) backupRuns.push(run('none', 'none', '', 'no backup yet'));
  const copyRuns: Run[] = copyOn
    ? [
        run(
          'copied',
          other?.copied_at ? (other.last_ok ? 'ok' : 'failed') : 'none',
          other?.copied_at ?? '',
          other?.copied_at ? (other.last_ok ? 'copied' : 'copy did not finish') : 'not copied yet',
        ),
        ...(scheduled && sched?.next_run_at
          ? [run('next', 'next', sched.next_run_at, 'next copy, after the backup')]
          : []),
      ]
    : [run('off', 'none', '', 'no copy on another machine')];

  const sentence = !verified
    ? 'Backups are not verified yet. Mu3Lab won’t call your data protected until a backup and its check succeed.'
    : `${last ? `Last backed up ${formatWhen(last)}` : 'Backed up'}${sched ? `, ${scheduled ? `then ${describe(sched).replace(/^Every /, 'every ')}` : 'but scheduled backups are off'}` : ''}. ${copyOn ? `A copy is kept on ${other?.machine}.` : 'No copy is kept on another machine.'}`;
  const tone = !verified || !scheduled || sched?.service_running === false || problems.length ? 'amber' : 'green';
  const toggle = (name: Panel) => (
    <Button size="sm" aria-expanded={panel === name} onClick={() => setPanel(panel === name ? null : name)}>
      {panel === name ? 'Done' : 'Change'}
    </Button>
  );
  return (
    <>
      <Summary
        tone={tone}
        picture={
          <div className="backup-runs">
            <Runs label="Backups on this machine" runs={backupRuns} />
            <Runs label={copyOn ? `Copy on ${other?.machine}` : 'Copy on another machine'} runs={copyRuns} />
          </div>
        }
      >
        {sentence}
      </Summary>
      <Flow
        label="Where backups live"
        steps={[
          {
            key: 'apps',
            title: 'Apps on this machine',
            detail: sched ? describe(sched) : '…',
            tone: scheduled ? 'green' : 'amber',
            control: toggle('schedule'),
          },
          {
            key: 'drive',
            title: where ? <span title={where.detail}>{where.name}</span> : 'Backup drive',
            detail: place && where ? `${bytes(place.used_bytes)} of backups · ${bytes(where.free_bytes)} free` : '…',
            tone: place?.problem ? 'red' : where?.same_drive_as_data ? 'amber' : 'green',
            tag: where?.same_drive_as_data ? 'Same drive as your apps’ data' : undefined,
            control: toggle('drive'),
          },
          {
            key: 'copy',
            title: copyOn ? `Copy on ${other?.machine}` : 'Copy on another machine',
            detail: copyOn ? (other?.behind ? 'Behind' : 'On') : 'Off',
            tone: copyOn ? (other?.behind || other?.last_ok === false ? 'amber' : 'green') : 'gray',
            control: toggle('copy'),
          },
        ]}
      />
      {panel && (
        <div className="backup-panel">
          {panel === 'schedule' && <BackupScheduleSection source={schedule} />}
          {panel === 'drive' && <BackupLocationSection source={location} />}
          {panel === 'copy' && <BackupCopySection source={copy} />}
        </div>
      )}
      <Facts
        items={[
          { label: 'Mu3Lab core', value: core.data ? protection(core.data.platform) : '—' },
          { label: 'Integrity check', value: backup.integrity_verified ? 'Passed' : 'Not verified' },
        ]}
      />
      {browserUrl && (
        <div className="button-row">
          <ExternalButton size="sm" icon={FolderSearch} href={browserUrl}>
            Open backups
          </ExternalButton>
          <span className="muted">
            Look inside any backup and restore single files into{' '}
            {(backup.repository_path ?? '/srv/mu3lab/backups/kopia').replace(/\/kopia$/, '/restores')}. To roll back a
            whole app, use that app’s Backups card.
          </span>
        </div>
      )}
      <RecoverySheetSection status={core.data?.recovery_sheet} onOpened={() => void core.reload()} />
    </>
  );
}

/** Settings > Backups: whether Mu3Lab and its apps are backed up, when, where, and the recovery sheet. */
export function BackupsSettings() {
  const { data } = useDashboard();
  const admin = data.identity.is_admin;
  const backup = data.system.backup;
  const on = backupsOn(data.services.services);
  const install = admin && (
    <LinkButton size="sm" to={`/apps/${BACKUP_APP_ID}`}>
      Install Kopia backups
    </LinkButton>
  );
  return (
    <>
      <PageHeader title="Backups" />
      {!on ? (
        <Card
          title="Backups"
          description="Backups are off: Kopia backups isn’t installed."
          actions={install}
          collapsible
          defaultOpen={false}
        >
          <p className="muted">
            Kopia backups keeps encrypted copies of Mu3Lab and every app on a schedule you choose. Until it is
            installed, only app updates save a backup first.
          </p>
          {admin && <BackupScheduleSection disabled />}
        </Card>
      ) : admin ? (
        <BackupsAdmin />
      ) : (
        <Summary tone={backup.state === 'verified' ? 'green' : 'gray'}>
          {backup.last_verified_at
            ? `Your files were last backed up ${formatWhen(backup.last_verified_at)}.`
            : 'Your files are backed up on a schedule an administrator sets.'}
        </Summary>
      )}
    </>
  );
}
