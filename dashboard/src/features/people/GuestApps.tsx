import { Copy, Send } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import type { GuestAppsResponse, GuestAppsSaved, GuestInvite, SharingPerson } from '../../api';
import { postJsonApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { Dialog } from '../../components/Dialog';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';

type GuestApp = GuestAppsResponse['apps'][number];

/** What to send a guest: the one-time link to choose a password, then each app's address. */
function guestMessage(name: string, invite: GuestInvite, apps: GuestApp[]) {
  return [
    `Hi ${name}, you can now use ${apps.map((app) => app.name).join(', ')} on our Mu3Lab.`,
    '',
    `First open this link (with Tailscale on) to choose your password. It works once, for ${invite.valid_hours} hours:`,
    invite.url,
    '',
    'Then sign in with your email and that password:',
    ...apps.map((app) => `${app.name}: ${app.url}`),
  ].join('\n');
}

function GuestMessage({ name, invite, apps }: { name: string; invite: GuestInvite; apps: GuestApp[] }) {
  const text = guestMessage(name, invite, apps);
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function';
  return (
    <div className="stack">
      <p>Send this to {name}. Mu3Lab doesn’t keep the link, so send it now.</p>
      <textarea
        className="share-message"
        readOnly
        value={text}
        rows={text.split('\n').length + 1}
        aria-label="Message"
      />
      <div className="inline wrap">
        {canShare && (
          <Button variant="primary" icon={Send} onClick={() => void navigator.share({ text }).catch(() => undefined)}>
            Send…
          </Button>
        )}
        <Button variant={canShare ? 'secondary' : 'primary'} icon={Copy} onClick={() => void copyText(text, 'Copied')}>
          Copy message
        </Button>
      </div>
    </div>
  );
}

/**
 * Which apps someone outside the household may sign in to, as a guest. They never reach the
 * dashboard, chat or the password vault; their access ends with their sharing time.
 */
export function GuestAppsDialog({
  person,
  onClose,
  saved,
}: {
  person: SharingPerson | null;
  onClose: () => void;
  saved: () => void;
}) {
  const offered = useApi<GuestAppsResponse>(person ? '/api/v1/sharing/guest-apps' : null);
  const { pending, run } = useAction();
  const [email, setEmail] = useState('');
  const [chosen, setChosen] = useState<Set<string> | null>(null);
  const [sent, setSent] = useState<GuestInvite | null>(null);
  const close = () => {
    setEmail('');
    setChosen(null);
    setSent(null);
    onClose();
  };
  if (!person) return <Dialog open={false} onClose={close} title="" />;
  const apps = offered.data?.apps ?? [];
  const picked = chosen ?? new Set(person.apps ?? []);
  const needsEmail = !person.email;
  const path = `/api/v1/sharing/people/${encodeURIComponent(person.id)}/apps`;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const result = await run('save', () =>
      putJsonApi<GuestAppsSaved>(path, { email: needsEmail ? email : '', apps: [...picked] }),
    );
    if (!result) return;
    saved();
    if (result.invite) setSent(result.invite);
    else close();
  };
  const newLink = async () => {
    const result = await run('link', () => postJsonApi<GuestAppsSaved>(`${path}/invite`, {}));
    if (result?.invite) setSent(result.invite);
  };
  const given = apps.filter((app) => picked.has(app.id));
  return (
    <Dialog
      open
      onClose={close}
      title={`Apps ${person.name} can sign in to`}
      description="As a guest they get their own account in each app you tick, and nothing else here: no dashboard, chat or password vault. It ends with their sharing time."
      footer={
        !sent &&
        apps.length > 0 && (
          <>
            {!needsEmail && (person.apps ?? []).length > 0 && (
              <Button className="share-footer-note" loading={pending === 'link'} onClick={() => void newLink()}>
                New password link
              </Button>
            )}
            <Button onClick={close}>Cancel</Button>
            <Button variant="primary" type="submit" form="guest-apps-form" loading={pending === 'save'}>
              Save
            </Button>
          </>
        )
      }
    >
      {sent ? (
        <GuestMessage name={person.name} invite={sent} apps={given} />
      ) : offered.error ? (
        <p className="error-text">Could not load the apps: {offered.error}</p>
      ) : !offered.data ? (
        <p className="muted">Loading…</p>
      ) : !apps.length ? (
        <p className="muted">
          No installed app can be given to guests yet. Immich, Navidrome and Audiobookshelf can, once installed.
        </p>
      ) : (
        <form className="form" id="guest-apps-form" onSubmit={(event) => void submit(event)}>
          {needsEmail && (
            <label className="field">
              <span>Their email</span>
              <input
                type="email"
                aria-label="Their email"
                required={picked.size > 0}
                autoComplete="off"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
              />
              <small className="muted">They sign in with it. Mu3Lab sends nothing to it.</small>
            </label>
          )}
          {apps.map((app) => (
            <label key={app.id} className="switch-field">
              <span className="switch-label">
                {app.name}
                <small>{app.sees}</small>
              </span>
              <input
                type="checkbox"
                role="switch"
                aria-label={`Let ${person.name} sign in to ${app.name}`}
                checked={picked.has(app.id)}
                onChange={(event) => {
                  const next = new Set(picked);
                  if (event.target.checked) next.add(app.id);
                  else next.delete(app.id);
                  setChosen(next);
                }}
              />
            </label>
          ))}
          <p className="muted">
            Their Tailscale access also has to reach these apps: if it doesn’t, People shows Fix with the rule to paste.
          </p>
        </form>
      )}
    </Dialog>
  );
}
