import { Check, Download, Trash2, Undo2, X } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import {
  deleteApi,
  type DepartureExport,
  type DeparturesResponse,
  type JobResponse,
  type PersonResponse,
  postJsonApi,
} from '../../api';
import { Button } from '../../components/Button';
import { CopyField } from '../../components/CopyField';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Card, EmptyState } from '../../components/Layout';
import { Menu } from '../../components/Menu';
import { Badge } from '../../components/Status';
import { bytes, errorText, relativeTime } from '../../lib/format';
import { type ApiState, useApi } from '../../lib/useApi';

/**
 * Leaving for good (ctl/household/departures.py): exports of what people keep, deleting someone
 * once an export holds it, and bringing them back from one. Administrators only.
 */
export function useDepartures(admin: boolean): ApiState<DeparturesResponse> {
  return useApi<DeparturesResponse>(admin ? '/api/v1/departures' : null, {
    interval: (data) => (data?.exports.some((item) => item.state === 'running') ? 5000 : 0),
  });
}

export async function startExport(username: string, name: string) {
  try {
    await postJsonApi<JobResponse>('/api/v1/departures/export', { username });
    toast.success(`Exporting ${name}’s data`, {
      description: 'Photos can take a while. You’ll get a notice when it’s done; it’s listed in Settings, Storage.',
    });
  } catch (error) {
    toast.error(errorText(error));
  }
}

/** The newest export of this person that still matters (not of an earlier, deleted account). */
export function latestExport(departures: DeparturesResponse | null, uid: string) {
  return departures?.exports.find((item) => item.person.uid === uid && !item.deleted_at) ?? null;
}

function Part({ done, children }: { done: boolean; children: React.ReactNode }) {
  return (
    <li className={`departure-part${done ? '' : ' is-missing'}`}>
      {done ? <Check aria-label="In the export" /> : <X aria-label="Not in the export" />}
      <span>{children}</span>
    </li>
  );
}

/**
 * Delete someone for good: what their export holds (and what it is missing), what stays with the
 * household, and their passwords; then their name, typed, to confirm.
 */
export function DeleteForGood({
  person,
  departures,
  onClose,
}: {
  person: { username: string; uid: string; name: string };
  departures: ApiState<DeparturesResponse>;
  onClose: () => void;
}) {
  const [typed, setTyped] = useState('');
  const [anyway, setAnyway] = useState(false);
  const [busy, setBusy] = useState(false);
  const data = departures.data;
  const latest = latestExport(data, person.uid);
  const parts = latest?.apps ?? [];
  const missing = parts.filter((part) => part.state !== 'done');
  const ready = latest && latest.state !== 'running' && (latest.state === 'complete' || anyway);
  const matches = typed.trim().toLowerCase() === person.name.trim().toLowerCase();

  const remove = async () => {
    if (!latest) return;
    setBusy(true);
    try {
      await postJsonApi<JobResponse>('/api/v1/departures/delete', {
        username: person.username,
        export: latest.id,
        accept_missing: anyway,
      });
      toast.success(`Deleting ${person.name}`, { description: 'Their export stays, so they can be brought back.' });
      onClose();
    } catch (error) {
      toast.error(errorText(error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={`Delete ${person.name} for good?`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          {latest ? (
            <Button variant="danger" icon={Trash2} disabled={!ready || !matches} loading={busy} onClick={remove}>
              Delete for good
            </Button>
          ) : (
            <Button variant="primary" icon={Download} onClick={() => void startExport(person.username, person.name)}>
              Export their data first
            </Button>
          )}
        </>
      }
    >
      <div className="departure">
        <p>
          This deletes {person.name}’s sign-in and everything they keep in Mu3Lab’s apps. It can’t be undone, except by
          bringing them back from their export.
        </p>
        {!latest ? (
          <p className="muted">
            Nothing is deleted without an export. Export their data first; it takes a while with many photos.
          </p>
        ) : latest.state === 'running' ? (
          <p className="muted" role="status">
            Their export is being made. This stays open; it updates on its own.
          </p>
        ) : (
          <>
            <h4>In their export ({relativeTime(latest.created_at)})</h4>
            <ul className="departure-parts">
              {parts.map((part) => (
                <Part key={part.app} done={part.state === 'done'}>
                  <b>{part.name}</b> {part.detail}
                </Part>
              ))}
            </ul>
          </>
        )}
        {Boolean(data?.shared.length) && (
          <>
            <h4>Stays with the household</h4>
            <ul className="departure-parts">
              {data?.shared.map((item) => (
                <Part key={item.app} done>
                  <b>{item.name}</b> {item.what}
                </Part>
              ))}
            </ul>
          </>
        )}
        {Boolean(data?.uncovered?.length) && (
          <>
            <h4>Not covered yet</h4>
            <ul className="departure-parts">
              {data?.uncovered?.map((item) => (
                <Part key={item.app} done={false}>
                  <b>{item.name}</b> Their account stays there with what is in it; they can no longer sign in to it.
                </Part>
              ))}
            </ul>
          </>
        )}
        {(latest?.passwords || data?.passwords) && (
          <p className="departure-note">{latest?.passwords || data?.passwords}</p>
        )}
        {missing.length > 0 && latest?.state === 'partial' && (
          <label className="checkbox">
            <input type="checkbox" checked={anyway} onChange={(event) => setAnyway(event.target.checked)} />
            <span>
              Delete anyway. {missing.map((part) => part.name).join(', ')} {missing.length === 1 ? 'is' : 'are'} not in
              the export and will be lost.
            </span>
          </label>
        )}
        {latest && latest.state !== 'running' && (
          <label className="field">
            <span>Type {person.name} to confirm</span>
            <input value={typed} onChange={(event) => setTyped(event.target.value)} autoComplete="off" />
          </label>
        )}
      </div>
    </Dialog>
  );
}

const STATE: Record<DepartureExport['state'], { label: string; tone: 'green' | 'amber' | 'gray' }> = {
  complete: { label: 'Complete', tone: 'green' },
  partial: { label: 'Part missing', tone: 'amber' },
  running: { label: 'Being made', tone: 'gray' },
};

/** Settings > Storage: every export, to download, bring someone back from, or delete. */
export function ExportsCard() {
  const departures = useDepartures(true);
  const confirm = useConfirm();
  const [invite, setInvite] = useState<{ name: string; url: string } | null>(null);
  const list = departures.data?.exports ?? [];

  const bringBack = async (item: DepartureExport) => {
    try {
      const added = await postJsonApi<PersonResponse>(
        `/api/v1/departures/${encodeURIComponent(item.id)}/bring-back`,
        {},
      );
      if (added.invite) setInvite({ name: item.person.name ?? '', url: added.invite.url });
      toast.success(`${item.person.name} is back`, {
        description: 'Their photos, files and the rest go back into each app once they sign in and open it.',
      });
      void departures.reload();
    } catch (error) {
      toast.error(errorText(error));
    }
  };
  const remove = async (item: DepartureExport) => {
    if (
      !(await confirm({
        title: `Delete ${item.person.name}’s export?`,
        description: item.deleted_at
          ? 'They were deleted, so this export is the only copy of their photos and files. Deleting it can’t be undone.'
          : 'This copy goes; what they keep in the apps stays.',
        confirmLabel: 'Delete export',
        tone: 'danger',
      }))
    )
      return;
    try {
      await deleteApi(`/api/v1/departures/${encodeURIComponent(item.id)}`);
      void departures.reload();
    } catch (error) {
      toast.error(errorText(error));
    }
  };

  return (
    <Card title="People’s exports" flush>
      {!list.length ? (
        <EmptyState icon={Download} title="No exports">
          Export someone from People, in their menu. Exports are kept on the backups’ drive.
        </EmptyState>
      ) : (
        <div className="rows">
          {list.map((item) => (
            <div key={item.id} className="row">
              <span className="row-text">
                <b>
                  {item.person.name || item.person.username}{' '}
                  <Badge tone={STATE[item.state].tone}>{STATE[item.state].label}</Badge>
                </b>
                <small>
                  {relativeTime(item.created_at)}
                  {item.size ? ` · ${bytes(item.size)}` : ''}
                  {item.deleted_at && !item.restored_at ? ' · deleted, can be brought back' : ''}
                  {item.restored_at ? ` · brought back ${relativeTime(item.restored_at)}` : ''}
                </small>
              </span>
              <Menu
                label={`${item.person.name}’s export`}
                items={[
                  ...(item.state !== 'running'
                    ? [
                        {
                          label: 'Download as a zip',
                          icon: Download,
                          onSelect: () => {
                            window.location.href = `/api/v1/departures/${encodeURIComponent(item.id)}/download`;
                          },
                        },
                      ]
                    : []),
                  ...(item.deleted_at && !item.restored_at
                    ? [{ label: 'Bring them back', icon: Undo2, onSelect: () => void bringBack(item) }]
                    : []),
                  { label: 'Delete export', icon: Trash2, danger: true, onSelect: () => void remove(item) },
                ]}
              />
            </div>
          ))}
        </div>
      )}
      <Dialog open={Boolean(invite)} onClose={() => setInvite(null)} title={`Invite ${invite?.name ?? ''}`}>
        <p>Send them this link to set a password and sign in. Their things go back as they open each app.</p>
        {invite && <CopyField value={invite.url} label="Invitation link" />}
      </Dialog>
    </Card>
  );
}
