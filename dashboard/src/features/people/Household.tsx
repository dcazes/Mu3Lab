import { ArrowLeft, Copy, ExternalLink, EyeOff, Send, UserPlus, Users } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import { postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { CopyField, copyText } from '../../components/CopyField';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Card, Collapsible, EmptyState } from '../../components/Layout';
import { Menu } from '../../components/Menu';
import { ShowMore } from '../../components/ShowMore';
import { QrCode } from '../../components/QrCode';
import { Badge } from '../../components/Status';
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

/** People page, Household: everyone with an account here, and what they can do. */
export function HouseholdSection({ household, add }: { household: Household; add: () => void }) {
  const confirm = useConfirm();
  const { data } = useDashboard();
  const { run } = useAction();
  const [invite, setInvite] = useState<{ invite: Invite; name: string } | null>(null);
  const [folders, setFolders] = useState<{ username: string; name: string } | null>(null);
  const [chat, setChat] = useState<{ username: string; name: string } | null>(null);
  // Leaving for good: whose deletion is being confirmed, and the exports it needs.
  const [leaving, setLeaving] = useState<{ username: string; uid: string; name: string } | null>(null);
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

  const row = (person: Person) => {
    const self = person.username === data.identity.username;
    const name = person.name || person.username;
    return (
      <div className={`row${person.active ? '' : ' row-faded'}`} key={person.username}>
        <span className="share-avatar" aria-hidden="true">
          {name.slice(0, 1).toUpperCase()}
        </span>
        <span className="row-text">
          <b>
            {name}
            {self && <Badge>You</Badge>}
            {/* Beside the name, so a phone row keeps its width for the details. Members are the usual
                case, so only the exceptions get a badge. */}
            {!person.active ? (
              <Badge tone="gray">Removed</Badge>
            ) : (
              person.role === 'admin' && <Badge tone="blue">{ROLE_TEXT.admin.label}</Badge>
            )}
          </b>
          <small>
            {person.email}
            {person.active &&
              (person.last_login ? ` · last signed in ${relativeTime(person.last_login)}` : ' · hasn’t signed in yet')}
            {person.active && person.devices !== undefined
              ? person.devices
                ? ` · ${person.devices} device${person.devices === 1 ? '' : 's'} on the private network`
                : ' · not on the private network yet'
              : ''}
          </small>
          {person.access?.state === 'pending' && (
            <small className="warning-text" role="status" title={person.access.detail}>
              {person.access.kind === 'deactivated'
                ? 'Still removing their access to some apps. Mu3Lab keeps trying.'
                : 'Still taking back their administrator access. Mu3Lab keeps trying.'}
            </small>
          )}
        </span>
        <Menu
          label={`${name} actions`}
          items={
            person.active
              ? [
                  {
                    label: person.role === 'admin' ? 'Make household member' : 'Make administrator',
                    onSelect: () => void change(person, 'role', person.role === 'admin' ? 'member' : 'admin'),
                    disabled: self,
                  },
                  { label: 'Make a new invite', onSelect: () => void change(person, 'invite') },
                  {
                    label: 'Shared folders',
                    onSelect: () => setFolders({ username: person.username, name }),
                  },
                  {
                    label: 'What chat may change',
                    onSelect: () => setChat({ username: person.username, name }),
                  },
                  { label: 'Export their data', onSelect: () => void startExport(person.username, name) },
                  {
                    label: 'Remove',
                    danger: true,
                    disabled: self,
                    onSelect: () => void change(person, 'deactivate'),
                  },
                ]
              : [
                  { label: 'Bring back', onSelect: () => void change(person, 'reactivate') },
                  { label: 'Export their data', onSelect: () => void startExport(person.username, name) },
                  {
                    label: 'Delete for good…',
                    danger: true,
                    divider: true,
                    onSelect: () => setLeaving({ username: person.username, uid: person.uid, name }),
                  },
                ]
          }
        />
      </div>
    );
  };

  return (
    <section className="people-section" aria-labelledby="household-title">
      <div className="section-title">
        <h2 id="household-title">
          <Users /> Household
        </h2>
      </div>
      <Card flush>
        {household.error && !household.data ? (
          <p className="error-text card-pad">Could not load the household: {household.error}</p>
        ) : !household.data ? (
          <p className="muted card-pad">Loading…</p>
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
          <div className="rows">
            {shown.map(row)}
            <ShowMore count={removed.length} label={`${removed.length} removed`}>
              {removed.map(row)}
            </ShowMore>
          </div>
        )}
      </Card>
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
