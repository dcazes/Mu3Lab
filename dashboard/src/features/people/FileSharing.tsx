import { Copy, File, Folder, FolderInput, Settings2, Share2, ShieldCheck, UserPlus } from 'lucide-react';
import { useState } from 'react';
import {
  deleteApi,
  postJsonApi,
  putJsonApi,
  type SharingLink,
  type SharingOverview,
  type SharingPerson,
  type SharingPersonResponse,
  type SharingTailscale,
} from '../../api';
import { Button } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Callout, Card, EmptyState } from '../../components/Layout';
import { Menu, type MenuItem } from '../../components/Menu';
import { Badge } from '../../components/Status';
import { useAction } from '../../lib/useAction';
import { useIsAdmin } from '../../state/dashboard';
import { DaysChoice, TailscaleLinkStep } from '../sharing/AddPerson';
import { endsText, lastDay, shortDate } from '../sharing/message';
import { MessagePanel, personStatus } from '../sharing/ShareDialog';
import { POLICY_TEXT } from '../sharing/TailscaleSetup';
import '../sharing/sharing.css';
import { GuestAppsDialog } from './GuestApps';

// Connected is the usual case, so only the states that need something get a badge.
const STATE_BADGE: Partial<Record<SharingPerson['state'], { tone: 'amber' | 'gray'; label: string }>> = {
  waiting: { tone: 'amber', label: 'Invite sent' },
  needs_invite: { tone: 'gray', label: 'Needs invite' },
};

type Panel =
  | { kind: 'message'; person: SharingPerson; links: SharingLink[] }
  | { kind: 'invite'; person: SharingPerson }
  | { kind: 'days'; person: SharingPerson }
  | { kind: 'apps'; person: SharingPerson }
  | null;

function DaysDialog({
  person,
  days,
  onClose,
  saved,
}: {
  person: SharingPerson;
  days: number[];
  onClose: () => void;
  saved: () => void;
}) {
  const { pending, run } = useAction();
  const [value, setValue] = useState(person.days);
  const save = async () => {
    const result = await run(
      'days',
      () =>
        putJsonApi<SharingPersonResponse>(`/api/v1/sharing/people/${encodeURIComponent(person.id)}`, { days: value }),
      `${person.name} can open files ${value ? `for ${value} day${value === 1 ? '' : 's'}` : 'with no end date'}`,
    );
    if (result) saved();
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={`How long ${person.name} can open files`}
      footer={
        <Button variant="primary" loading={pending === 'days'} onClick={() => void save()}>
          Save
        </Button>
      }
    >
      <div className="stack">
        <p>Counted from today. Every link already sent to them moves to the new end date too.</p>
        <DaysChoice days={days} value={value} onChange={setValue} />
        <p className="muted">Now: {endsText(person)}.</p>
      </div>
    </Dialog>
  );
}

/**
 * People page, File sharing: the people outside the household you send Nextcloud files to, the
 * links you sent them, and (for administrators) the one-time Tailscale setup.
 */
export function FileSharingSection({
  overview,
  reload,
  share,
  add,
  tailscale,
  openTailscale,
}: {
  overview: SharingOverview;
  reload: () => void;
  /** Open Share files, for this person when given. */
  share: (personId?: string) => void;
  /** Add someone outside the household. */
  add: () => void;
  /** Administrators: the Tailscale connection, once loaded. */
  tailscale: SharingTailscale | null;
  openTailscale: () => void;
}) {
  const admin = useIsAdmin();
  const confirm = useConfirm();
  const { run } = useAction();
  const [panel, setPanel] = useState<Panel>(null);
  const close = () => setPanel(null);
  const { people, links } = overview;
  const ready = overview.tailscale_connected;

  const endAccess = async (person: SharingPerson) => {
    if (
      !(await confirm({
        title: `End ${person.name}’s access now?`,
        description:
          'Mu3Lab withdraws their Tailscale access to this server, stops every link anyone in the household sent them, and takes them off this list. Your files stay where they are.',
        confirmLabel: 'End access',
        tone: 'danger',
      }))
    )
      return;
    if (
      await run(
        `remove-${person.id}`,
        () => deleteApi(`/api/v1/sharing/people/${encodeURIComponent(person.id)}`),
        `${person.name}’s access ended`,
      )
    )
      reload();
  };
  const newInvite = async (person: SharingPerson) => {
    if (
      person.state !== 'needs_invite' &&
      !(await confirm({
        title: `Make a new invite for ${person.name}?`,
        description:
          person.state === 'connected'
            ? 'Their current Tailscale access stops until they accept the new invite.'
            : 'The invite you sent before stops working.',
        confirmLabel: 'Make a new invite',
      }))
    )
      return;
    const result =
      person.state === 'needs_invite'
        ? { person }
        : await run('invite', () =>
            postJsonApi<SharingPersonResponse>(
              `/api/v1/sharing/people/${encodeURIComponent(person.id)}/new-invite`,
              {},
            ),
          );
    if (result) {
      setPanel({ kind: 'invite', person: result.person });
      reload();
    }
  };
  const stopLink = async (link: SharingLink) => {
    if (
      !(await confirm({
        title: `Stop sharing ${link.name}?`,
        description: `${link.person_name} can’t open this link any more. The file stays in your Nextcloud.`,
        confirmLabel: 'Stop sharing',
        tone: 'danger',
      }))
    )
      return;
    if (
      await run(
        `stop-${link.id}`,
        () => deleteApi(`/api/v1/sharing/links/${encodeURIComponent(link.id)}`),
        'Link stopped',
      )
    )
      reload();
  };

  const personItems = (person: SharingPerson): MenuItem[] => [
    ...(person.state !== 'needs_invite'
      ? [
          { label: 'Send files', icon: Share2, onSelect: () => share(person.id) },
          ...(person.state === 'waiting'
            ? [{ label: 'Send the invite only', onSelect: () => setPanel({ kind: 'message', person, links: [] }) }]
            : []),
        ]
      : []),
    ...(admin
      ? [
          { label: 'Change how long', onSelect: () => setPanel({ kind: 'days', person }) },
          { label: 'Apps they can sign in to', onSelect: () => setPanel({ kind: 'apps', person }) },
          {
            label: person.state === 'needs_invite' ? 'Finish the Tailscale invite' : 'Make a new Tailscale invite',
            onSelect: () => void newInvite(person),
          },
          { label: 'End access now', danger: true, onSelect: () => void endAccess(person) },
        ]
      : []),
  ];

  const policy = tailscale?.connected ? tailscale.policy : undefined;
  return (
    <>
      {!ready &&
        (admin ? (
          <Callout
            tone="warning"
            icon={Settings2}
            title="Set up file sharing once"
            action={<Button onClick={openTailscale}>Set up</Button>}
          >
            Connect Tailscale so Mu3Lab can invite people outside the household and end their access on time.
          </Callout>
        ) : (
          people.length === 0 && (
            <Callout title="File sharing isn’t set up yet">
              Ask an administrator to set up sharing outside the household.
            </Callout>
          )
        ))}
      {admin && policy && policy.state !== 'limited' && (
        <Callout
          tone={POLICY_TEXT[policy.state].tone}
          icon={ShieldCheck}
          title={POLICY_TEXT[policy.state].title}
          action={<Button onClick={openTailscale}>Fix</Button>}
        />
      )}

      <Card
        title="People you send files to"
        description="Each can reach Nextcloud links on this server, and only the apps an administrator gives them."
        flush
      >
        {people.length === 0 ? (
          <EmptyState
            icon={UserPlus}
            title="Nobody yet"
            action={
              admin && ready ? (
                <Button icon={UserPlus} onClick={add}>
                  Add someone outside
                </Button>
              ) : undefined
            }
          >
            {admin
              ? 'Add the people outside the household you want to send files to.'
              : 'An administrator adds the people you can send files to.'}
          </EmptyState>
        ) : (
          <div className="rows">
            {people.map((person) => {
              const badge = STATE_BADGE[person.state];
              const counts = [
                person.links_from_you ? `${person.links_from_you} from you` : '',
                admin && person.links_total ? `${person.links_total} from the household` : '',
              ].filter(Boolean);
              return (
                <div className="row" key={person.id}>
                  <span className="share-avatar" aria-hidden="true">
                    {person.name.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="row-text">
                    <b>{person.name}</b>
                    <small>
                      {personStatus(person)} · {endsText(person)}
                      {person.apps?.length
                        ? ` · signs in to ${person.apps.length} app${person.apps.length === 1 ? '' : 's'}`
                        : ''}
                      {counts.length
                        ? ` · ${counts.join(', ')} link${(person.links_total ?? person.links_from_you) === 1 ? '' : 's'}`
                        : ''}
                    </small>
                  </span>
                  {badge && <Badge tone={badge.tone}>{badge.label}</Badge>}
                  {person.state !== 'needs_invite' && (
                    <Button size="sm" icon={Share2} onClick={() => share(person.id)}>
                      Send files
                    </Button>
                  )}
                  <Menu label={`${person.name} actions`} items={personItems(person)} />
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <Card
        title="Files you’ve sent"
        description="Only you see these. Each link stops by itself when that person’s access ends."
        flush
      >
        {links.length === 0 ? (
          <EmptyState
            icon={Share2}
            title="Nothing sent yet"
            action={
              people.length > 0 ? (
                <Button icon={Share2} onClick={() => share()}>
                  Share files
                </Button>
              ) : undefined
            }
          >
            Files and folders you send appear here, so you can send them again or stop them.
          </EmptyState>
        ) : (
          <div className="rows">
            {links.map((link) => {
              const person = people.find((item) => item.id === link.person_id);
              const Icon = link.mode === 'collect' ? FolderInput : link.kind === 'folder' ? Folder : File;
              return (
                <div className="row" key={link.id}>
                  <Icon className="share-link-icon" aria-hidden="true" />
                  <span className="row-text">
                    <b title={link.path}>{link.name}</b>
                    <small>
                      to {link.person_name}
                      {link.mode === 'collect' ? ' · they add files' : ''}
                      {link.expires ? ` · works until ${lastDay(link)}` : ''}
                      {' · '}sent {shortDate(link.created)}
                    </small>
                  </span>
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={Copy}
                    aria-label={`Copy the link to ${link.name}`}
                    onClick={() => void copyText(link.url, 'Link copied')}
                  />
                  <Menu
                    label={`${link.name} actions`}
                    items={[
                      ...(person
                        ? [
                            {
                              label: 'Send the message again',
                              onSelect: () => setPanel({ kind: 'message', person, links: [link] }),
                            },
                          ]
                        : []),
                      { label: 'Stop sharing', danger: true, onSelect: () => void stopLink(link) },
                    ]}
                  />
                </div>
              );
            })}
          </div>
        )}
      </Card>

      <p className="hint">
        <ShieldCheck />
        <span>
          Links open only on devices of the people you’ve added, over Tailscale. A forwarded link doesn’t let anyone
          else in.
          {admin && ready && (
            <>
              {' '}
              <button type="button" className="link-button" onClick={openTailscale}>
                Tailscale connection
              </button>
            </>
          )}
        </span>
      </p>

      {panel?.kind === 'invite' && (
        <Dialog open onClose={close} title={`Tailscale invite for ${panel.person.name}`}>
          <TailscaleLinkStep
            person={panel.person}
            machinePage={overview.machine_page}
            onFound={(person) => {
              reload();
              setPanel({ kind: 'message', person, links: [] });
            }}
          />
        </Dialog>
      )}
      {panel?.kind === 'message' && (
        <Dialog open onClose={close} title={`Message for ${panel.person.name}`} size="lg">
          <MessagePanel person={panel.person} links={panel.links} />
        </Dialog>
      )}
      {panel?.kind === 'days' && (
        <DaysDialog
          person={panel.person}
          days={overview.days}
          onClose={close}
          saved={() => {
            close();
            reload();
          }}
        />
      )}
      <GuestAppsDialog person={panel?.kind === 'apps' ? panel.person : null} onClose={close} saved={reload} />
    </>
  );
}
