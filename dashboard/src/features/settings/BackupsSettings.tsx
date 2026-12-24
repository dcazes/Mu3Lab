import { FolderSearch } from 'lucide-react';
import { useState } from 'react';
import type { BackupProtection, BackupSchedule, PlatformBackupStatus } from '../../api';
import { ExternalButton, LinkButton } from '../../components/Button';
import { Card, PageHeader } from '../../components/Layout';
import { RowGroup, SettingRow } from '../../components/SettingRow';
import { Badge } from '../../components/Status';
import { bytes, relativeTime } from '../../lib/format';
import { type Run, Summary } from '../../components/Viz';
import { BACKUP_APP_ID, backupsOn, launchTarget } from '../../lib/services';
import { useDashboard } from '../../state/dashboard';
import { useApi } from '../../lib/useApi';
import { displayName } from '../machines/machineText';
import { BackupCopySection, useBackupCopy } from './BackupCopy';
import { BackupLibrariesSection, librariesText, useBackupLibraries } from './BackupLibraries';
import { BackupLocationSection, useBackupLocation } from './BackupLocation';
import { BackupScheduleSection, describe, formatWhen, SCHEDULE_PATH } from './BackupSchedule';
import { RecoverySheetRow } from './RecoverySheet';
import { driveLabel } from './StorageLibraries';

function protection(value: BackupProtection | null | undefined) {
  if (!value) return <Badge>Not backed up yet</Badge>;
  const when = value.completed_at ? ` ${relativeTime(value.completed_at)}` : '';
  if (value.state === 'checked') return <Badge tone="green">{`Checked${when}`}</Badge>;
  if (value.state === 'missing') return <Badge tone="amber">No backup yet</Badge>;
  return (
    <Badge tone="amber">{`${value.state === 'stale' ? 'Out of date' : 'Not checked yet'}${when && ` · ${when.trim()}`}`}</Badge>
  );
}

type Panel = 'schedule' | 'drive' | 'copy' | 'libraries';

/** "Mon 7 Dec": short enough to sit under a dot. */
const shortDay = (value: string) =>
  new Date(value).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });

const HOURS = { weekly: 168, daily: 24, '12h': 12, '6h': 6 } as const;
const SLOTS = 6;

/**
 * The last scheduled runs before the next one, oldest first: done when a backup of Mu3Lab finished in
 * that slot, missed when none did (failed for the latest, when the schedule reports a failure). Slots
 * before the first recorded backup are left out, as nothing is known about them.
 * shortcut: slots follow the current schedule, so after a change of frequency older ones may read as missed; upgrade by storing each run's outcome.
 */
export function pastRuns(
  schedule: Pick<BackupSchedule, 'frequency' | 'next_run_at'> | null | undefined,
  recent: string[],
  failed: boolean,
  now = Date.now(),
) {
  if (!schedule?.next_run_at || schedule.frequency === 'off' || !recent.length) return [];
  const period = HOURS[schedule.frequency] * 3600_000;
  const next = Date.parse(schedule.next_run_at);
  const done = recent.map(Date.parse);
  const first = Math.min(...done);
  const short = (at: number) =>
    period < 86400_000
      ? new Date(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      : shortDay(new Date(at).toISOString());
  const runs = [];
  for (let back = SLOTS; back >= 1; back -= 1) {
    const start = next - back * period;
    const end = start + period;
    if (end <= first) continue;
    const ok = done.some((at) => at >= start && at < end);
    // The latest slot may still be running: not called missed for its first two hours.
    const state = ok
      ? 'ok'
      : back === 1 && failed
        ? 'failed'
        : back === 1 && now - start < 7200_000
          ? 'none'
          : 'skipped';
    const word = { ok: 'backed up', failed: 'did not finish', none: 'running or about to', skipped: 'missed' }[state];
    runs.push({
      key: `slot-${start}`,
      state,
      when: '',
      text: short(start),
      label: `${formatWhen(new Date(start).toISOString())} · ${word}`,
    } as const);
  }
  return runs;
}

/** Past runs as dots with the date of the last and the next one written under them. */
function DatedRuns({ label, runs }: { label: string; runs: (Run & { when?: string; text?: string })[] }) {
  return (
    <div className="dated-runs">
      <span className="dated-runs-label">{label}</span>
      <ol>
        {runs.map((run) => (
          <li key={run.key} className={`is-${run.state}`} title={run.label}>
            <i aria-hidden="true" />
            <small>
              <span className="sr-only">{run.label}</span>
              <span aria-hidden="true">{run.when ? `${run.text} ${shortDay(run.when)}` : run.text}</span>
            </small>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The admin view: the sentence and the runs, how backups are set up (each row opens its form), then the way back. */
function BackupsAdmin() {
  const { data } = useDashboard();
  const backup = data.system.backup;
  const core = useApi<PlatformBackupStatus>('/api/v1/system/backups/platform');
  const schedule = useApi<BackupSchedule>(SCHEDULE_PATH);
  const location = useBackupLocation();
  const copy = useBackupCopy();
  const media = useBackupLibraries();
  const [panel, setPanel] = useState<Panel | null>(null);
  const browser = data.services.services.find((service) => service.id === BACKUP_APP_ID);
  const browserUrl = (browser && launchTarget(browser)?.url) || '';
  const sched = schedule.data;
  const place = location.data;
  const where = place?.drives.find((drive) => drive.current);
  const other = copy.data;
  const copyOn = Boolean(other?.machine_id);
  // The one source for "newest": Mu3Lab's own backup record. The repository's check time is not a backup.
  const last = core.data?.platform?.completed_at || '';
  // Only a verified sentence carries a time, so only it waits.
  const loading = core.loading || schedule.loading;
  const scheduled = Boolean(sched && sched.frequency !== 'off');
  const verified = backup.state === 'verified';
  const problems = sched?.problems ?? [];

  const run = (key: string, state: Run['state'], when: string, what: string, text = '') => ({
    key,
    state,
    when,
    text,
    label: when ? `${formatWhen(when)} · ${what}` : what,
  });
  const slots = pastRuns(sched, backup.recent_backups ?? [], problems.length > 0);
  const backupRuns = [
    ...(slots.length
      ? slots
      : [
          ...(last ? [run('last', 'ok', last, 'backed up', 'Last')] : []),
          ...(problems.length ? [run('failed', 'failed', '', `did not finish: ${problems.join('; ')}`, 'Failed')] : []),
        ]),
    ...(scheduled && sched?.next_run_at ? [run('next', 'next', sched.next_run_at, 'next backup', 'Next')] : []),
  ];
  if (!backupRuns.length)
    backupRuns.push(
      core.data
        ? run('none', 'none', '', 'no backup yet', 'None yet')
        : run('none', 'none', '', 'could not check', 'Unknown'),
    );
  const copyName = displayName(other?.machine ?? '');
  const copyRuns = copyOn
    ? [
        run(
          'copied',
          other?.copied_at ? (other.last_ok ? 'ok' : 'failed') : 'none',
          other?.copied_at ?? '',
          other?.copied_at ? (other.last_ok ? 'copied' : 'copy did not finish') : 'not copied yet',
          other?.copied_at ? 'Copied' : 'Not yet',
        ),
        ...(scheduled && sched?.next_run_at
          ? [run('next', 'next', sched.next_run_at, 'next copy, after the backup', 'Next')]
          : []),
      ]
    : [run('off', 'none', '', 'no copy on another machine', 'Off')];

  const sentence = !verified
    ? 'Backups are not verified yet. Mu3Lab won’t call your data protected until a backup and its check succeed.'
    : `${last ? `Last backed up ${formatWhen(last)}` : 'Backed up'}${sched ? `, ${scheduled ? `then ${describe(sched).replace(/^Every /, 'every ')}` : 'but scheduled backups are off'}` : ''}. ${copyOn ? `2 copies: here and on ${copyName}.` : '1 copy, on this machine.'}`;
  const copyTrouble = copyOn && (other?.behind || other?.last_ok === false);
  const tone =
    !verified || !scheduled || sched?.service_running === false || problems.length || copyTrouble ? 'amber' : 'green';
  const fold = (name: Panel) => ({
    open: panel === name,
    onToggle: () => setPanel(panel === name ? null : name),
  });
  const driveText = where ? `${driveLabel(where.id, where.name)}, ${bytes(where.free_bytes)} free` : '…';
  return (
    <>
      <Summary
        tone={loading && verified ? 'gray' : tone}
        picture={
          !loading && (
            <div className="backup-runs">
              <DatedRuns label="Backups on this machine" runs={backupRuns} />
              {copyOn && <DatedRuns label={`Copy on ${copyName}`} runs={copyRuns} />}
            </div>
          )
        }
      >
        {loading && verified ? 'Looking up the last backup…' : sentence}
      </Summary>
      <RowGroup title="How it’s set up">
        <SettingRow
          label="When"
          value={sched ? describe(sched) : '…'}
          tone={sched && !scheduled ? 'amber' : undefined}
          {...fold('schedule')}
        >
          <BackupScheduleSection source={schedule} />
        </SettingRow>
        <SettingRow
          label="Kept on"
          hint={
            place?.problem
              ? 'The backup drive is missing.'
              : where?.same_drive_as_data
                ? 'The same drive as your apps’ data, so one failing drive takes both.'
                : place && `${bytes(place.used_bytes)} of backups`
          }
          value={driveText}
          tone={place?.problem ? 'red' : where?.same_drive_as_data ? 'amber' : undefined}
          {...fold('drive')}
        >
          <BackupLocationSection source={location} />
        </SettingRow>
        <SettingRow
          label="Second copy"
          hint="On another machine, in case this one breaks."
          value={copyOn ? (other?.behind ? `On ${copyName}, behind` : `On ${copyName}`) : 'Off'}
          tone={copyTrouble ? 'amber' : undefined}
          {...fold('copy')}
        >
          <BackupCopySection source={copy} />
        </SettingRow>
        {Boolean(media.data?.libraries.length) && (
          <SettingRow
            label="Media libraries"
            hint="Leave out what you can download again."
            value={librariesText(media.data?.libraries ?? [])}
            {...fold('libraries')}
          >
            <BackupLibrariesSection source={media} />
          </SettingRow>
        )}
      </RowGroup>
      <RowGroup title="Checks">
        <SettingRow label="Settings & passwords" value={core.data ? protection(core.data.platform) : '—'} />
        <SettingRow
          label="Integrity check"
          hint="The backup app’s own check that its copies can be read."
          value={backup.integrity_verified ? 'Passed' : 'Not verified'}
          tone={backup.integrity_verified ? 'green' : 'amber'}
        />
      </RowGroup>
      <RowGroup title="If something goes wrong">
        {browserUrl && (
          <SettingRow
            label="Get files back"
            hint={
              <>
                Look inside any backup and restore single files into the{' '}
                <span title={(backup.repository_path ?? '/srv/mu3lab/backups/kopia').replace(/\/kopia$/, '/restores')}>
                  Restores folder
                </span>{' '}
                on the backup drive. To roll back a whole app, use Restore on that app’s page.
              </>
            }
            action={
              <ExternalButton size="sm" icon={FolderSearch} href={browserUrl}>
                Open backups
              </ExternalButton>
            }
          />
        )}
        <RecoverySheetRow status={core.data?.recovery_sheet} onOpened={() => void core.reload()} />
      </RowGroup>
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
      <PageHeader
        title="Backups"
        help={
          <>
            <p>Mu3Lab backs up its settings and every app on the schedule you choose, to the backup drive.</p>
            <p>A copy on another machine is made after each backup, so losing one computer never loses the backups.</p>
            <p>Click a row to change it: the sentence at the top follows once you save.</p>
          </>
        }
      />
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
          {backup.newest_backup_at
            ? `Your files were last backed up ${formatWhen(backup.newest_backup_at)}.`
            : 'Your files are backed up on a schedule an administrator sets.'}
        </Summary>
      )}
    </>
  );
}
