import { Copy, File, Folder, FolderInput, Settings2, Share2, ShieldCheck, UserPlus, Users } from 'lucide-react';
import { useState } from 'react';
import {
  deleteApi,
  postJsonApi,
  putJsonApi,
  type SharingLink,
  type SharingOverview,
  type SharingPerson,
  type SharingPersonResponse,
} from '../../api';
import { Button, LinkButton } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Menu, type MenuItem } from '../../components/Menu';
import { Badge } from '../../components/Status';
import { navigate, usePath } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { useIsAdmin } from '../../state/dashboard';
import { AddPerson, DaysChoice, TailscaleLinkStep } from './AddPerson';
import { endsText, lastDay, shortDate } from './message';
import { MessagePanel, personStatus, ShareDialog } from './ShareDialog';
import './sharing.css';

const STATE_BADGE: Record<SharingPerson['state'], { tone: 'green' | 'amber' | 'gray'; label: string }> = {
  connected: { tone: 'green', label: 'Connected' },
  waiting: { tone: 'amber', label: 'Invite sent' },
  needs_invite: { tone: 'gray', label: 'Needs invite' },
};

type Panel =
  | { kind: 'share'; personId?: string }
  | { kind: 'add' }
  | { kind: 'message'; person: SharingPerson; links: SharingLink[] }
  | { kind: 'invite'; person: SharingPerson }
  | { kind: 'days'; person: SharingPerson }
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

/** Sharing: send files from Nextcloud to people outside the household, and see what you sent. */
export function SharingPage() {
  const admin = useIsAdmin();
  const confirm = useConfirm();
  const { run } = useAction();
  const path = usePath();
  const overview = useApi<SharingOverview>('/api/v1/sharing');
  // /sharing/send (Nextcloud's shortcuts) opens straight on Share files.
  const [panel, setPanel] = useState<Panel>(() => (path === '/sharing/send' ? { kind: 'share' } : null));
  const close = () => {
    setPanel(null);
    if (path !== '/sharing') navigate('/sharing', { replace: true });
  };
  const data = overview.data;
  const reload = () => overview.reload();

  const removePerson = async (person: SharingPerson) => {
    if (
      !(await confirm({
        title: `Remove ${person.name}?`,
        description:
          'Mu3Lab withdraws their Tailscale access to this server and stops every link anyone in the household sent them. Your files stay where they are.',
        confirmLabel: 'Remove',
        tone: 'danger',
      }))
    )
      return;
    if (
      await run(
        `remove-${person.id}`,
        () => deleteApi(`/api/v1/sharing/people/${encodeURIComponent(person.id)}`),
        `${person.name} removed`,
      )
    )
      void reload();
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
      void reload();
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
      void reload();
  };

  const header = (
    <PageHeader
      title="Sharing"
      description="Send files from your Nextcloud to people outside your household. They open them over Tailscale, with no account here."
      actions={
        data?.files_app && (
          <>
            {admin && data.tailscale_connected && (
              <Button icon={UserPlus} onClick={() => setPanel({ kind: 'add' })}>
                Add person
              </Button>
            )}
            <Button variant="primary" icon={Share2} onClick={() => setPanel({ kind: 'share' })}>
              Share files
            </Button>
          </>
        )
      }
    />
  );
  if (overview.error && !data)
    return (
      <>
        {header}
        <p className="error-text">Could not load sharing: {overview.error}</p>
      </>
    );
  if (!data)
    return (
      <>
        {header}
        <p className="muted">Loading…</p>
      </>
    );
  if (!data.files_app)
    return (
      <>
        {header}
        <EmptyState
          icon={Share2}
          title="Install Nextcloud first"
          action={<LinkButton to="/apps/nextcloud">Open Nextcloud</LinkButton>}
        >
          Sharing sends files from Nextcloud.
        </EmptyState>
      </>
    );

  const people = data.people;
  const links = data.links;
  const personItems = (person: SharingPerson): MenuItem[] => [
    ...(person.state !== 'needs_invite'
      ? [
          { label: 'Send files', icon: Share2, onSelect: () => setPanel({ kind: 'share', personId: person.id }) },
          ...(person.state === 'waiting'
            ? [{ label: 'Send the invite only', onSelect: () => setPanel({ kind: 'message', person, links: [] }) }]
            : []),
        ]
      : []),
    ...(admin
      ? [
          { label: 'Change how long', onSelect: () => setPanel({ kind: 'days', person }) },
          {
            label: person.state === 'needs_invite' ? 'Finish the Tailscale invite' : 'Make a new Tailscale invite',
            onSelect: () => void newInvite(person),
          },
          { label: 'Remove', danger: true, onSelect: () => void removePerson(person) },
        ]
      : []),
  ];

  return (
    <>
      {header}
      {!data.tailscale_connected &&
        (admin ? (
          <Callout
            tone="warning"
            icon={Settings2}
            title="Set up sharing once"
            action={<LinkButton to="/settings/people">Set up</LinkButton>}
          >
            Connect Tailscale in Settings, People, so Mu3Lab can invite people and end their access on time.
          </Callout>
        ) : (
          people.length === 0 && (
            <Callout title="Sharing isn’t set up yet">
              Ask an administrator to set up sharing outside the household.
            </Callout>
          )
        ))}

      <Card
        title="People outside the household"
        description="Who you can send files to. Each person can reach Nextcloud on this server, and nothing else."
        flush
      >
        {people.length === 0 ? (
          <EmptyState
            icon={Users}
            title="Nobody yet"
            action={
              admin && data.tailscale_connected ? (
                <Button icon={UserPlus} onClick={() => setPanel({ kind: 'add' })}>
                  Add person
                </Button>
              ) : undefined
            }
          >
            {admin
              ? 'Add the people you want to send files to.'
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
                      {counts.length
                        ? ` · ${counts.join(', ')} link${(person.links_total ?? person.links_from_you) === 1 ? '' : 's'}`
                        : ''}
                    </small>
                  </span>
                  <Badge tone={badge.tone}>{badge.label}</Badge>
                  {person.state !== 'needs_invite' && (
                    <Button size="sm" icon={Share2} onClick={() => setPanel({ kind: 'share', personId: person.id })}>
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
        title="Links you’ve sent"
        description="Only you see these. Each stops by itself when that person’s access ends."
        flush
      >
        {links.length === 0 ? (
          <EmptyState
            icon={Share2}
            title="Nothing shared yet"
            action={
              people.length > 0 ? (
                <Button icon={Share2} onClick={() => setPanel({ kind: 'share' })}>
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
        </span>
      </p>

      <ShareDialog
        open={panel?.kind === 'share'}
        onClose={close}
        overview={data}
        personId={panel?.kind === 'share' ? panel.personId : undefined}
        reload={reload}
      />
      <Dialog open={panel?.kind === 'add'} onClose={close} title="Add someone from outside the household">
        <AddPerson
          days={data.days}
          defaultDays={data.default_days}
          machinePage={data.machine_page}
          onDone={(person) => {
            void reload();
            setPanel({ kind: 'share', personId: person.id });
          }}
        />
      </Dialog>
      {panel?.kind === 'invite' && (
        <Dialog open onClose={close} title={`Tailscale invite for ${panel.person.name}`}>
          <TailscaleLinkStep
            person={panel.person}
            machinePage={data.machine_page}
            onFound={(person) => {
              void reload();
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
          days={data.days}
          onClose={close}
          saved={() => {
            close();
            void reload();
          }}
        />
      )}
    </>
  );
}
