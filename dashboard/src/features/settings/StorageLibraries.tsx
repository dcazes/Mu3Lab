import { HardDriveDownload, Trash2 } from 'lucide-react';
import { useState } from 'react';
import type { JobResponse, StorageLibraries, StorageLibrary } from '../../api';
import { postJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Callout, Card } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { bytes } from '../../lib/format';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';
import { useAction } from '../../lib/useAction';
import { type ApiState, useApi } from '../../lib/useApi';
import { machineQuery, useMachine } from '../../state/dashboard';

const GB = 1000 ** 3;

/** One name per drive on every page: the system drive is "Main drive", a drive called "Storage" is "Storage drive". */
export const driveLabel = (id: string, name = '') =>
  id === 'main' || id === 'default' ? 'Main drive' : name.trim() === 'Storage' ? 'Storage drive' : name || id;

/** Where a library is now, in words. */
const whereIs = (library: StorageLibrary) => driveLabel(library.drive, library.drive_name);

function MoveDialog({
  library,
  data,
  onClose,
  started,
}: {
  library: StorageLibrary;
  data: StorageLibraries;
  onClose: () => void;
  started: () => void;
}) {
  const choices = data.drives.filter((drive) => drive.id !== library.drive);
  const [chosen, setChosen] = useState(choices[0]?.id ?? '');
  const { pending, run } = useAction();
  const target = choices.find((drive) => drive.id === chosen);
  const fits = !library.bytes || !target || target.free_bytes > library.bytes * 1.05 + 2 * GB;
  const start = async () => {
    const result = await run(
      'move',
      () =>
        postJsonApi<JobResponse>(`/api/v1/system/storage/libraries/${encodeURIComponent(library.id)}/move`, {
          drive: chosen,
        }),
      `Moving ${library.title}. This page shows how it goes.`,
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
      title={`Move ${library.title}`}
      description={`Now on ${whereIs(library)}${library.bytes ? `, ${bytes(library.bytes)}` : ''}.`}
      footer={
        <Button variant="primary" disabled={!chosen || !fits} loading={pending === 'move'} onClick={() => void start()}>
          Move
        </Button>
      }
    >
      {!choices.length ? (
        <p className="muted">There is no other drive to move it to. Connect one first.</p>
      ) : (
        <div className="stack">
          <fieldset className="field">
            <legend>To</legend>
            {choices.map((drive) => (
              <label className="radio-row" key={drive.id}>
                <input type="radio" name="drive" checked={chosen === drive.id} onChange={() => setChosen(drive.id)} />
                <span>
                  <b>{driveLabel(drive.id, drive.name)}</b>
                  <small>
                    {bytes(drive.free_bytes)} free of {bytes(drive.size_bytes)}
                  </small>
                </span>
              </label>
            ))}
          </fieldset>
          {!fits && <p className="warning-text">Not enough free space there for this library.</p>}
          <ol className="guide-steps">
            <li>Mu3Lab copies it while {library.apps.join(', ')} keep working. Large libraries take hours.</li>
            <li>Those apps stop for a few minutes while the last changes are copied.</li>
            <li>Every file is compared with the original, then the apps start again from the new drive.</li>
            <li>
              The old copy is kept for two weeks and until the library is backed up again, so nothing is lost if
              something looks wrong.
            </li>
          </ol>
        </div>
      )}
    </Dialog>
  );
}

/**
 * Settings > Storage: the big libraries (photos, media, people's files), the drive each is on and
 * moving one to another drive (ctl/drives/libraries.py). Old copies go by themselves after two weeks (ctl/machines/old_copies.py), or here.
 */
export function useLibraries() {
  const machine = machineQuery(useMachine().current);
  return useApi<StorageLibraries>(
    `/api/v1/system/storage/libraries${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`,
    {
      interval: (latest) => (latest?.job && jobActive(latest.job.state) ? JOB_POLL_MS : latest?.measuring ? 15000 : 0),
    },
  );
}

export function LibrariesCard() {
  return <LibrariesRows status={useLibraries()} />;
}

/** The library list with its Move controls; the Storage page passes the answer it also draws its bars from. */
export function LibrariesRows({ status }: { status: ApiState<StorageLibraries> }) {
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const [moving, setMoving] = useState<StorageLibrary | null>(null);
  const data = status.data;
  if (!data) return null;
  const job = data.job;
  const working = Boolean(job && jobActive(job.state));
  const deleteOld = async (library: StorageLibrary, path: string, driveName: string) => {
    if (
      !(await confirm({
        title: `Delete the old copy of ${library.title}?`,
        description: `The copy on ${driveName ? driveLabel('', driveName) : 'the Main drive'} (${path}) is deleted for good. ${library.title} itself stays on ${whereIs(library)}.`,
        confirmLabel: 'Delete old copy',
        tone: 'danger',
      }))
    )
      return;
    if (
      await run(`delete-${path}`, () =>
        postJsonApi<JobResponse>(`/api/v1/system/storage/libraries/${encodeURIComponent(library.id)}/delete-old`, {
          path,
        }),
      )
    )
      void status.reload();
  };
  const settleLost = async (library: StorageLibrary, how: 'restore-lost' | 'start-empty') => {
    const started = await run(`${how}-${library.id}`, () =>
      postJsonApi<JobResponse>(`/api/v1/system/storage/libraries/${encodeURIComponent(library.id)}/${how}`, {}),
    );
    if (started) void status.reload();
  };
  return (
    <Card title="Move a library" description="Moving copies and checks it first; its apps follow by themselves." flush>
      {working && job && (
        <Callout tone="info" title="Working on a library">
          {job.detail}
        </Callout>
      )}
      {job?.state === 'failed' && !working && (
        <Callout tone="warning" title="The last move didn't finish">
          {job.detail} Nothing was switched; the library is where it was.
        </Callout>
      )}
      <div className="rows">
        {data.libraries.map((library) => (
          <div className="row library-row" key={library.id} id={`library-${library.id}`} tabIndex={-1}>
            <span className="row-text">
              <b>
                {library.title}
                {library.missing && <Badge tone="amber">Drive not connected</Badge>}
              </b>
              <small>
                {whereIs(library)}
                {library.bytes ? ` · ${bytes(library.bytes)}` : data.measuring ? ' · measuring…' : ''}
                {library.apps.length ? ` · ${library.apps.join(', ')}` : ''}
              </small>
              {library.attention && (
                <small className="warning-text library-old">
                  {library.attention}
                  <Button
                    size="sm"
                    disabled={working}
                    loading={pending === `restore-lost-${library.id}`}
                    onClick={() => void settleLost(library, 'restore-lost')}
                  >
                    Restore from backup
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={working}
                    loading={pending === `start-empty-${library.id}`}
                    onClick={() => void settleLost(library, 'start-empty')}
                  >
                    Start empty
                  </Button>
                </small>
              )}
              {library.old.map((old) => (
                <small className="library-old" key={old.path}>
                  Old copy on {driveLabel(old.drive_name ? '' : 'main', old.drive_name)}, kept since{' '}
                  {new Date(old.moved_at).toLocaleDateString([], { dateStyle: 'medium' })}
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={Trash2}
                    disabled={working}
                    loading={pending === `delete-${old.path}`}
                    onClick={() => void deleteOld(library, old.path, old.drive_name)}
                  >
                    Delete old copy
                  </Button>
                </small>
              ))}
            </span>
            <Button
              icon={HardDriveDownload}
              disabled={working || library.missing || data.drives.length < 2}
              onClick={() => setMoving(library)}
            >
              Move
            </Button>
          </div>
        ))}
      </div>
      {moving && (
        <MoveDialog library={moving} data={data} onClose={() => setMoving(null)} started={() => void status.reload()} />
      )}
    </Card>
  );
}
