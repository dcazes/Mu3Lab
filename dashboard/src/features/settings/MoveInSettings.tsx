import { Download, FolderInput, PackageOpen, Cog } from 'lucide-react';
import { useState } from 'react';
import type { ImportKind, ImportsResponse, JobResponse } from '../../api';
import { postJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { Flow, Summary } from '../../components/Viz';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { FilePicker, type Picked } from '../sharing/FilePicker';

const SITES = /(takeout\.google\.com|dropbox\.com)/;

/** The two sites the steps send you to become links. */
export function linkSites(step: string) {
  return step.split(SITES).map((part, index) =>
    SITES.test(part) ? (
      <a key={index} href={`https://${part}`} target="_blank" rel="noopener noreferrer">
        {part}
      </a>
    ) : (
      part
    ),
  );
}

const STATE: Record<string, { tone: 'green' | 'amber' | 'blue' | 'gray'; label: string }> = {
  queued: { tone: 'gray', label: 'Waiting' },
  running: { tone: 'blue', label: 'Importing' },
  succeeded: { tone: 'green', label: 'Done' },
  failed: { tone: 'amber', label: 'Stopped' },
  cancelled: { tone: 'gray', label: 'Cancelled' },
};

function ChooseExport({ kind, onClose, started }: { kind: ImportKind; onClose: () => void; started: () => void }) {
  const [picked, setPicked] = useState<Picked[]>([]);
  const { pending, run } = useAction();
  const zips = picked.filter((item) => item.kind === 'file' && item.name.toLowerCase().endsWith('.zip'));
  const others = picked.length - zips.length;
  const start = async () => {
    const result = await run(
      'start',
      () =>
        postJsonApi<JobResponse>('/api/v1/imports', {
          app: kind.app,
          importer: kind.id,
          files: zips.map((item) => item.path),
        }),
      'Import started. Mu3Lab tells you when it is done.',
    );
    if (result) {
      started();
      onClose();
    }
  };
  return (
    <Dialog
      open
      onClose={onClose}
      size="lg"
      title={`Import from ${kind.title}`}
      description="Tick every zip file of the export (or upload them here first)."
      footer={
        <Button variant="primary" disabled={!zips.length} loading={pending === 'start'} onClick={() => void start()}>
          {zips.length ? `Import ${zips.length} zip file${zips.length === 1 ? '' : 's'}` : 'Import'}
        </Button>
      }
    >
      <FilePicker picked={picked} onChange={setPicked} verb="import" />
      {others > 0 && <p className="warning-text">Only .zip files are imported; the other ticked items are left out.</p>}
    </Dialog>
  );
}

/**
 * Settings > Move in: bring your photos and files from Google or Dropbox, from an export you make
 * there (ctl/imports). Each import runs for you alone, into your own Immich and Nextcloud.
 */
export function MoveInSettings() {
  const status = useApi<ImportsResponse>('/api/v1/imports', {
    interval: (latest) => (latest?.recent.some((item) => jobActive(item.state)) ? JOB_POLL_MS * 3 : 0),
  });
  const [choosing, setChoosing] = useState<ImportKind | null>(null);
  const data = status.data;
  const latest = data?.recent.reduce<(typeof data.recent)[number] | undefined>(
    (best, item) => (!best || item.created_at > best.created_at ? item : best),
    undefined,
  );
  const names = new Map((data?.imports ?? []).map((kind) => [`${kind.app}/${kind.id}`, kind.title]));
  return (
    <>
      <PageHeader
        title="Move in"
        description="Bring your photos and files from Google or Dropbox. You make an export there; Mu3Lab brings it into your own apps here. Nothing here signs in to Google or Dropbox."
        help={
          <>
            <p>
              You make an export at Google or Dropbox and put its zip files in your Nextcloud. Choosing them here starts
              the import.
            </p>
            <p>Photos arrive in your own Immich and files in your own Nextcloud; other people never see them.</p>
            <p>Nothing here signs in to Google or Dropbox, and your original files are not changed.</p>
          </>
        }
      />
      {data && (
        <Summary
          tone={!data.files_app || latest?.state === 'failed' ? 'amber' : 'gray'}
          picture={
            <Flow
              label="How moving in works"
              steps={[
                {
                  key: 'export',
                  icon: <Download aria-hidden="true" />,
                  title: 'Export from Google or Dropbox',
                  detail: (
                    <>
                      Make the export at{' '}
                      <a href="https://takeout.google.com" target="_blank" rel="noopener noreferrer">
                        takeout.google.com
                      </a>{' '}
                      or{' '}
                      <a href="https://www.dropbox.com" target="_blank" rel="noopener noreferrer">
                        dropbox.com
                      </a>
                      .
                    </>
                  ),
                },
                {
                  key: 'nextcloud',
                  icon: <FolderInput aria-hidden="true" />,
                  title: 'Put the files in Nextcloud',
                  detail: 'Or upload the zip files when you choose the export.',
                },
                {
                  key: 'import',
                  icon: <Cog aria-hidden="true" />,
                  title: 'Mu3Lab imports them',
                  detail: 'Photos go to Immich, files to Nextcloud. You get a note when it is done.',
                },
              ]}
            />
          }
        >
          {!data.files_app
            ? 'Moving in needs Nextcloud first, so there is nothing to import yet.'
            : data.recent.some((item) => jobActive(item.state))
              ? 'An import is running now. Mu3Lab tells you when it is done.'
              : latest?.state === 'failed'
                ? 'Your last import stopped before it finished. You can choose the export again.'
                : data.recent.length
                  ? `You have moved in ${data.recent.length} ${data.recent.length === 1 ? 'export' : 'exports'} so far.`
                  : 'Bring your photos and files over in three steps. Nothing has been imported yet.'}
        </Summary>
      )}
      {status.error && !data && <p className="error-text">Could not load this: {status.error}</p>}
      {data && !data.files_app && (
        <Callout tone="info" title="Nextcloud is needed first">
          Imports read the export from your Nextcloud files. Ask an administrator to install Nextcloud from Apps.
        </Callout>
      )}
      {data && !data.imports.length && (
        <EmptyState icon={PackageOpen} title="Nothing to import into yet">
          Imports arrive in Immich (photos) and Nextcloud (files) once they are installed.
        </EmptyState>
      )}
      {data?.imports.map((kind) => (
        <Card
          key={`${kind.app}/${kind.id}`}
          title={kind.title}
          description={kind.summary}
          actions={
            <Button icon={PackageOpen} disabled={!data.files_app} onClick={() => setChoosing(kind)}>
              Choose the export
            </Button>
          }
        >
          <ol className="guide-steps">
            {kind.how.map((step) => (
              <li key={step}>{linkSites(step)}</li>
            ))}
          </ol>
        </Card>
      ))}
      {data && data.recent.length > 0 && (
        <Card title="Your imports" flush>
          <div className="rows">
            {data.recent.map((item) => {
              const state = STATE[item.state] ?? STATE.queued;
              return (
                <div className="row" key={item.id}>
                  <span className="row-text">
                    <b>{names.get(`${item.app}/${item.importer}`) ?? item.importer}</b>
                    <small>
                      {new Date(item.created_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}{' '}
                      · {item.files.length} file
                      {item.files.length === 1 ? '' : 's'}
                    </small>
                    {item.detail && (
                      <small className={item.state === 'failed' ? 'warning-text' : 'muted'}>{item.detail}</small>
                    )}
                  </span>
                  <Badge tone={state.tone}>{state.label}</Badge>
                </div>
              );
            })}
          </div>
        </Card>
      )}
      {choosing && (
        <ChooseExport kind={choosing} onClose={() => setChoosing(null)} started={() => void status.reload()} />
      )}
    </>
  );
}
