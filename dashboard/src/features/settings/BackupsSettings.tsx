import { FolderSearch, ShieldAlert, ShieldCheck } from 'lucide-react';
import type { BackupProtection, PlatformBackupStatus } from '../../api';
import { ExternalButton, LinkButton } from '../../components/Button';
import { Callout, Card, Facts, PageHeader } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { relativeTime } from '../../lib/format';
import { BACKUP_APP_ID, backupsOn, launchTarget } from '../../lib/services';
import { useDashboard } from '../../state/dashboard';
import { useApi } from '../../lib/useApi';
import { BackupCopySection } from './BackupCopy';
import { BackupLocationSection } from './BackupLocation';
import { BackupScheduleSection } from './BackupSchedule';
import { RecoverySheetSection } from './RecoverySheet';

function protection(value: BackupProtection | null | undefined) {
  if (!value) return <Badge>Not backed up yet</Badge>;
  const when = value.completed_at ? ` · ${relativeTime(value.completed_at)}` : '';
  if (value.state === 'checked') return <Badge tone="green">{`Checked${when}`}</Badge>;
  if (value.state === 'missing') return <Badge tone="amber">No backup yet</Badge>;
  return <Badge tone="amber">{`${value.state === 'stale' ? 'Out of date' : 'Not checked yet'}${when}`}</Badge>;
}

/**
 * Backups in one card: whether they're verified, the schedule, Mu3Lab's own core, and the recovery sheet.
 * Without Kopia backups it folds to one line with the way to install it.
 */
function BackupsCard() {
  const { data } = useDashboard();
  const { identity } = data;
  const admin = identity.is_admin;
  const backup = data.system.backup;
  const on = backupsOn(data.services.services);
  // Mu3Lab's own settings, secrets and core apps are a source in every scheduled backup.
  const core = useApi<PlatformBackupStatus>(on && admin ? '/api/v1/system/backups/platform' : null);
  const browser = data.services.services.find((service) => service.id === BACKUP_APP_ID);
  const browserUrl = (browser && launchTarget(browser)?.url) || '';
  const install = admin && (
    <LinkButton size="sm" to={`/apps/${BACKUP_APP_ID}`}>
      Install Kopia backups
    </LinkButton>
  );
  if (!on)
    return (
      <Card
        title="Backups"
        description="Backups are off: Kopia backups isn’t installed."
        actions={install}
        collapsible
        defaultOpen={false}
      >
        <p className="muted">
          Kopia backups keeps encrypted copies of Mu3Lab and every app on a schedule you choose. Until it is installed,
          only app updates save a backup first.
        </p>
        {admin && <BackupScheduleSection disabled />}
      </Card>
    );
  return (
    <Card title="Backups">
      {backup.state === 'verified' ? (
        <Callout tone="success" icon={ShieldCheck} title="Local backup verified">
          A snapshot and integrity check succeeded on this machine. This doesn’t protect against losing the machine
          itself.
        </Callout>
      ) : (
        <Callout tone="warning" icon={ShieldAlert} title="Backup protection is not verified">
          Mu3Lab won’t report your data as protected until a snapshot and integrity check succeed. Scheduled backups
          save everything on their own; you can also back up an app from its Advanced tab, and Mu3Lab saves one before
          every app update.
        </Callout>
      )}
      {admin && <BackupScheduleSection />}
      {admin && <BackupLocationSection />}
      {admin && <BackupCopySection />}
      <Facts
        items={[
          ...(admin ? [{ label: 'Mu3Lab core', value: core.data ? protection(core.data.platform) : '—' }] : []),
          { label: 'Repository', value: backup.repository_present ? 'Initialized' : 'Not initialized' },
          { label: 'Integrity check', value: backup.integrity_verified ? 'Passed' : 'Not verified' },
          { label: 'Copy on another machine', value: backup.off_device ? 'Up to date' : 'None up to date' },
        ]}
      />
      {admin && browserUrl && (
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
      {admin && <RecoverySheetSection status={core.data?.recovery_sheet} onOpened={() => void core.reload()} />}
    </Card>
  );
}

/** Settings > Backups: whether Mu3Lab and its apps are backed up, when, where, and the recovery sheet. */
export function BackupsSettings() {
  return (
    <>
      <PageHeader title="Backups" description="How Mu3Lab and your apps are backed up, and how to get them back." />
      <BackupsCard />
    </>
  );
}
