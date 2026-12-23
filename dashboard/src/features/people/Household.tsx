import { ArrowLeft, ChevronRight, Copy, ExternalLink, EyeOff, Send, UserPlus, Users } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import { postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { CopyField, copyText } from '../../components/CopyField';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Card, Collapsible, EmptyState } from '../../components/Layout';
import { ShowMore } from '../../components/ShowMore';
import { QrCode } from '../../components/QrCode';
import { RowGroup, SettingRow } from '../../components/SettingRow';
import { relativeTime } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { type ApiState, useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { PersonFoldersDialog } from '../settings/StorageSettings';
import { PersonChatDialog } from './ChatRights';
import { DeleteForGood, startExport, useDepartures } from './Departures';

type Role = 'admin' | 'member';

export interface Person {
  username: string;
  uid: string;
  name: string;
  email: string;
  role: Role;
  active: boolean;
  last_login: string;
  /** Mu3Lab's own record of a removal or demotion while it revokes access. */
  access?: { kind: 'deactivated' | 'demoted'; state: 'pending' | 'complete'; pending: number; detail: string };
  /** Their devices on the private network, when Tailscale is connected under People. */
  devices?: number;
}

interface Invite {
  url: string;
  valid_hours: number;
}

export type Household = ApiState<{ people: Person[] }>;

const ROLE_TEXT: Record<Role, { label: string; detail: string }> = {
  member: {
    label: 'Household member',
    detail: 'Uses the dashboard, chat and every app, and can install apps. Cannot change system settings.',
  },
  admin: {
    label: 'Administrator',
    detail: 'Everything a member can do, plus system settings, AI providers, removing apps and managing people.',
  },
};

/**
 * The household's accounts, for administrators only (``null`` asks for nothing). Polls quickly
 * while a removal is still being carried out, so its progress shows.
 */
export function useHousehold(admin: boolean): Household {
  return useApi<{ people: Person[] }>(admin ? '/api/v1/people' : null, {
    interval: (data) => (data?.people.some((person) => person.access?.state === 'pending') ? 5000 : 0),
  });
}

function inviteMessage(invite: Invite, name: string) {
  return [
    `Hi ${name}, here’s your invite to our Mu3Lab:`,
    invite.url,
    '',
    `It signs you in once and works for ${invite.valid_hours} hours. Then choose your own password under Settings → Change password.`,
  ].join('\n');
}

const TAILSCALE_USERS = 'https://login.tailscale.com/admin/users';
const TAILSCALE_DOWNLOAD = 'https://tailscale.com/download';

/**
 * Everything a new household member needs, in order: onto the private network (an administrator
 * invites them in Tailscale; they install it), then their Mu3Lab invite. Mu3Lab's Get started takes
 * them from there (passwords in Bitwarden, the apps on their phone).
 */
function WelcomeKit({ invite, name }: { invite: Invite; name: string }) {
  return (
    <ol className="welcome-kit">
      <li>
        <b>Invite them to your private network</b>
        <p>
          In Tailscale’s Users page choose <b>Invite users</b> and enter {name}’s email. Tailscale emails them an
          invitation. Their devices show here under People once they join.
        </p>
        <a className="btn btn-secondary btn-sm" href={TAILSCALE_USERS} target="_blank" rel="noreferrer">
          <ExternalLink />
          Open Tailscale’s Users page
        </a>
      </li>
      <li>
        <b>They install Tailscale and accept</b>
        <p>On their phone and computer: install Tailscale, sign in with the account the invitation went to.</p>
        <QrCode value={TAILSCALE_DOWNLOAD} label="Tailscale download page" />
      </li>
      <li>
        <b>They open their Mu3Lab invite</b>
        <InviteLink invite={invite} name={name} />
      </li>
      <li>
        <b>Get started does the rest</b>
        <p>
          Once signed in, Mu3Lab’s Get started walks them through their password manager (Bitwarden) and the apps on
          their phone.
        </p>
      </li>
    </ol>
  );
}

function InviteLink({ invite, name }: { invite: Invite; name: string }) {
  const text = inviteMessage(invite, name);
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function';
  return (
    <div className="stack">
      <p>
        Send this to {name} by text, email or chat. The link signs them in once, then they choose their own password. It
        expires in {invite.valid_hours} hours.
      </p>
      <textarea
        className="share-message"
        readOnly
        value={text}
        rows={text.split('\n').length + 1}
        aria-label="Message to send"
      />
      <div className="inline wrap">
        {canShare && (
          <Button variant="primary" icon={Send} onClick={() => void navigator.share({ text }).catch(() => undefined)}>
            Send…
          </Button>
        )}
        <Button
          variant={canShare ? 'secondary' : 'primary'}
          icon={Copy}
          onClick={() => void copyText(text, 'Message copied')}
        >
          Copy message
        </Button>
      </div>
      <Collapsible title="Just the link, or a QR code">
        <div className="stack">
          <CopyField value={invite.url} label="invite link" />
          <p className="muted">Next to them? Let them scan it with their phone (on your private network):</p>
          <QrCode value={invite.url} label={`Invite link for ${name}`} />
        </div>
      </Collapsible>
    </div>
  );
}

/** Add someone to the household: name, email and role, then the invite to send them. */
export function AddHouseholdPerson({ added, back }: { added: () => void; back?: () => void }) {
  const { pending, run } = useAction();
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<Role>('member');
  const [invite, setInvite] = useState<Invite | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const result = await run(
      'add',
      () => postJsonApi<{ invite: Invite }>('/api/v1/people', { name, email, role }),
      `${name || email} added`,
    );
    if (result) {
      setInvite(result.invite);
      added();
    }
  };
  if (invite) return <WelcomeKit invite={invite} name={name || email} />;
  return (
    <form className="form" onSubmit={submit}>
      <label className="field">
        <span>Name</span>
        <input value={name} onChange={(event) => setName(event.target.value)} autoComplete="off" data-autofocus />
      </label>
      <label className="field">
        <span>
          Email <em>required</em>
        </span>
        <input
          type="email"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          autoComplete="off"
        />
      </label>
      <fieldset className="field">
        <legend>What they can do</legend>
        {(Object.keys(ROLE_TEXT) as Role[]).map((value) => (
          <label className="radio-row" key={value}>
            <input type="radio" name="role" value={value} checked={role === value} onChange={() => setRole(value)} />
            <span>
              <b>{ROLE_TEXT[value].label}</b>
              <small>{ROLE_TEXT[value].detail}</small>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="step-actions">
        {back && (
          <Button icon={ArrowLeft} onClick={back}>
            Back
          </Button>
        )}
        <Button type="submit" variant="primary" icon={UserPlus} loading={pending === 'add'}>
          Add and make their invite
        </Button>
      </div>
    </form>
  );
}

/** "2 devices · signed in 7 hours ago": how someone last used Mu3Lab. */
function seen(person: Person) {
  const devices =
    person.devices === undefined
      ? ''
      : person.devices
        ? `${person.devices} device${person.devices === 1 ? '' : 's'}`
        : 'No device yet';
  return [devices, person.last_login ? `signed in ${relativeTime(person.last_login)}` : 'hasn’t signed in yet']
    .filter(Boolean)
    .join(' · ');
}

// Each person keeps one colour, told apart at a glance; all are dark enough for a white letter.
const AVATARS = ['#4f5bc4', '#0b7f7a', '#b03a72', '#96600a', '#1a6cb0', '#7c4fd6', '#1a7d48', '#b9501f'];
const colourOf = (name: string) => AVATARS[[...name].reduce((sum, letter) => sum + letter.charCodeAt(0), 0) % 8];

function PersonAvatar({ name, off }: { name: string; off?: boolean }) {
  return (
    <span className="person-avatar" style={off ? undefined : { background: colourOf(name) }} aria-hidden="true">
      {name.slice(0, 1).toUpperCase()}
    </span>
  );
}

/** People page, Household: a card for everyone with an account here; opening one shows what you can change. */
export function HouseholdSection({ household, add }: { household: Household; add: () => void }) {
  const confirm = useConfirm();
  const { data } = useDashboard();
  const { run } = useAction();
  const [invite, setInvite] = useState<{ invite: Invite; name: string } | null>(null);
  const [folders, setFolders] = useState<{ username: string; name: string } | null>(null);
  const [chat, setChat] = useState<{ username: string; name: string } | null>(null);
  // Leaving for good: whose deletion is being confirmed, and the exports it needs.
  const [leaving, setLeaving] = useState<{ username: string; uid: string; name: string } | null>(null);
  // Whose panel is open.
  const [open, setOpen] = useState('');
  const departures = useDepartures(Boolean(household.data));
  const list = household.data?.people || [];
  // Removed people stay listed so they can be brought back, folded under the household itself
  // (one whose access is still being taken back stays in view).
  const shown = list.filter((person) => person.active || person.access?.state === 'pending');
  const removed = list.filter((person) => !shown.includes(person));

  const change = async (person: Person, action: 'role' | 'invite' | 'deactivate' | 'reactivate', role?: Role) => {
    const who = person.name || person.username;
    if (
      action === 'deactivate' &&
      !(await confirm({
        title: `Remove ${who}?`,
        description:
          'Mu3Lab stops their access at once, then ends their sign-in and sessions and revokes their voice key and chat tools, retrying until each is done. Some apps’ own mobile logins can keep working until they expire. Their account and what they saved in apps are kept, so you can bring them back later.',
        confirmLabel: 'Remove',
        tone: 'danger',
      }))
    )
      return;
    const result = await run(
      `${person.username}-${action}`,
      () =>
        postJsonApi<{ invite?: Invite }>(`/api/v1/people/${encodeURIComponent(person.username)}/${action}`, {
          role,
        }),
      action === 'invite' ? undefined : `${who} updated`,
    );
    if (result?.invite) setInvite({ invite: result.invite, name: who });
    void household.reload();
  };

  const nameOf = (person: Person) => person.name || person.username;
  const isSelf = (person: Person) => person.username === data.identity.username;
  // Followed by name, so the panel shows a change as soon as the list does.
  const opened = list.find((person) => person.username === open);
  /** Close the panel first, so the dialog or question that follows is the only thing open. */
  const then = (next: () => void) => () => {
    setOpen('');
    next();
  };
  const card = (person: Person) => (
    <li key={person.username}>
      <button type="button" className="person-card" onClick={() => setOpen(person.username)}>
        <PersonAvatar name={nameOf(person)} off={!person.active} />
        <span className="person-card-text">
          <b>{nameOf(person)}</b>
          <span>
            {!person.active
              ? 'Removed'
              : `${isSelf(person) ? 'You · ' : ''}${person.role === 'admin' ? ROLE_TEXT.admin.label : 'Every app'}`}
          </span>
          <small>{person.active ? seen(person) : person.email}</small>
          {person.access?.state === 'pending' && (
            <small className="warning-text" role="status" title={person.access.detail}>
              {person.access.kind === 'deactivated'
                ? 'Still removing their access to some apps. Mu3Lab keeps trying.'
                : 'Still taking back their administrator access. Mu3Lab keeps trying.'}
            </small>
          )}
        </span>
        <ChevronRight aria-hidden="true" />
      </button>
    </li>
  );
  const panel = (person: Person) => {
    const name = nameOf(person);
    const self = isSelf(person);
    const about = { username: person.username, name };
    const exports = (
      <SettingRow
        label="Their data"
        hint="Everything they keep in your apps, as one file."
        action={
          <Button size="sm" onClick={then(() => void startExport(person.username, name))}>
            Export their data
          </Button>
        }
      />
    );
    return (
      <Dialog
        open
        onClose={() => setOpen('')}
        title={name}
        description={person.email}
        icon={<PersonAvatar name={name} off={!person.active} />}
      >
        <RowGroup>
          {person.active ? (
            <>
              <SettingRow
                label={ROLE_TEXT[person.role].label}
                hint={self ? 'You can’t change your own role.' : ROLE_TEXT[person.role].detail}
                action={
                  !self && (
                    <Button
                      size="sm"
                      onClick={then(() => void change(person, 'role', person.role === 'admin' ? 'member' : 'admin'))}
                    >
                      {person.role === 'admin' ? 'Make household member' : 'Make administrator'}
                    </Button>
                  )
                }
              />
              <SettingRow
                label="Sign-in"
                hint={seen(person)}
                action={
                  <Button size="sm" onClick={then(() => void change(person, 'invite'))}>
                    Make a new invite
                  </Button>
                }
              />
              <SettingRow
                label="Shared folders"
                hint="Which drives and folders they see in Nextcloud."
                action={
                  <Button size="sm" aria-label="Choose shared folders" onClick={then(() => setFolders(about))}>
                    Choose
                  </Button>
                }
              />
              <SettingRow
                label="What chat may change"
                hint="In the apps the household shares."
                action={
                  <Button size="sm" aria-label="Choose what chat may change" onClick={then(() => setChat(about))}>
                    Choose
                  </Button>
                }
              />
              {exports}
              {!self && (
                <SettingRow
                  label="Remove"
                  hint="Ends their access. You can bring them back later."
                  action={
                    <Button size="sm" className="danger-text" onClick={then(() => void change(person, 'deactivate'))}>
                      Remove
                    </Button>
                  }
                />
              )}
            </>
          ) : (
            <>
              <SettingRow
                label="Removed"
                hint="Their account and what they saved in apps are kept."
                action={
                  <Button size="sm" variant="primary" onClick={then(() => void change(person, 'reactivate'))}>
                    Bring back
                  </Button>
                }
              />
              {exports}
              <SettingRow
                label="Delete for good"
                hint="Their account and their data in every app. You see the list first."
                action={
                  <Button
                    size="sm"
                    className="danger-text"
                    onClick={then(() => setLeaving({ ...about, uid: person.uid }))}
                  >
                    Delete for good…
                  </Button>
                }
              />
            </>
          )}
        </RowGroup>
      </Dialog>
    );
  };

  return (
    <section className="people-section" aria-labelledby="household-title">
      <div className="section-title">
        <h2 id="household-title">Household</h2>
      </div>
      {household.error && !household.data ? (
        <p className="error-text">Could not load the household: {household.error}</p>
      ) : !household.data ? (
        <p className="muted">Loading…</p>
      ) : list.length === 0 ? (
        <EmptyState
          icon={Users}
          title="Nobody yet"
          action={
            <Button icon={UserPlus} onClick={add}>
              Add person
            </Button>
          }
        >
          Add the people in your household.
        </EmptyState>
      ) : (
        <>
          <ul className="person-cards">{shown.map(card)}</ul>
          {removed.length > 0 && (
            <Card flush className="person-removed">
              <div className="rows">
                <ShowMore count={removed.length} label={`${removed.length} removed`}>
                  <ul className="person-cards">{removed.map(card)}</ul>
                </ShowMore>
              </div>
            </Card>
          )}
        </>
      )}
      {opened && panel(opened)}
      {/* Good to know, not a warning: a quiet note under the list. */}
      <p className="hint">
        <EyeOff />
        <span>
          Each person's photos, files and documents stay private where the app supports it. Anything shared inside an
          app, like an album or folder, is visible to whoever it is shared with.
        </span>
      </p>
      <PersonFoldersDialog person={folders} onClose={() => setFolders(null)} />
      <PersonChatDialog person={chat} onClose={() => setChat(null)} />
      {leaving && (
        <DeleteForGood
          person={leaving}
          departures={departures}
          onClose={() => {
            setLeaving(null);
            void household.reload();
            void departures.reload();
          }}
        />
      )}
      <Dialog open={Boolean(invite)} onClose={() => setInvite(null)} title={`Invite for ${invite?.name || ''}`}>
        {invite && <InviteLink invite={invite.invite} name={invite.name} />}
      </Dialog>
    </section>
  );
}
