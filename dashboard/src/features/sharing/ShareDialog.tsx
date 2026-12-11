import { ArrowLeft, ArrowRight, Copy, Send, Settings2, UserPlus } from 'lucide-react';
import { useState } from 'react';
import {
  postJsonApi,
  type SharingLink,
  type SharingLinksResponse,
  type SharingOverview,
  type SharingPerson,
} from '../../api';
import { Button } from '../../components/Button';
import { copyText } from '../../components/CopyField';
import { Dialog } from '../../components/Dialog';
import { Callout, Collapsible } from '../../components/Layout';
import { QrCode } from '../../components/QrCode';
import { Segmented } from '../../components/Segmented';
import { useAction } from '../../lib/useAction';
import { useIsAdmin } from '../../state/dashboard';
import { AddPerson } from './AddPerson';
import { FilePicker, type Picked } from './FilePicker';
import { endsText, shareMessage } from './message';

type Step = 'files' | 'who' | 'send';
const STEPS: [Step, string][] = [
  ['files', 'Files'],
  ['who', 'Who'],
  ['send', 'Send'],
];

export function personStatus(person: SharingPerson) {
  if (person.state === 'connected') return `Connected as ${person.accepted_by}`;
  if (person.state === 'waiting') return 'Hasn’t accepted the Tailscale invite yet';
  return 'Needs a Tailscale invite from an administrator';
}

/** The finished message: share it straight to a messaging app, copy it, or show the invite as a QR code. */
export function MessagePanel({ person, links }: { person: SharingPerson; links: SharingLink[] }) {
  const text = shareMessage(person, links);
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function';
  return (
    <div className="stack">
      <p>
        Send this to {person.name} by text, email or chat.{' '}
        {person.state === 'connected'
          ? 'They already have Tailscale, so the links open straight away.'
          : 'It includes the one-time Tailscale steps.'}
      </p>
      <textarea
        className="share-message"
        readOnly
        value={text}
        rows={Math.min(16, text.split('\n').length + 1)}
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
      {person.state === 'waiting' && person.invite_url && (
        <Collapsible title="Next to them? Show the invite as a QR code">
          <QrCode value={person.invite_url} label={`Tailscale invite for ${person.name}`} />
        </Collapsible>
      )}
    </div>
  );
}

/**
 * Share files: pick them from your Nextcloud, pick who (or add someone new), then send the message.
 * Opened from the Sharing page, a person's row (``personId``), or Nextcloud's shortcuts.
 */
interface ShareDialogProps {
  open: boolean;
  onClose: () => void;
  overview: SharingOverview;
  personId?: string;
  reload: () => Promise<unknown>;
  /** Administrators: open the one-time Tailscale setup. */
  setUp?: () => void;
}

export function ShareDialog(props: ShareDialogProps) {
  // Each opening starts afresh: nothing ticked, nobody chosen unless opened from their row.
  if (!props.open) return null;
  return <ShareFlow key={props.personId || ''} {...props} />;
}

function ShareFlow({ open, onClose, overview, personId, reload, setUp }: ShareDialogProps) {
  const admin = useIsAdmin();
  const { pending, run } = useAction();
  const [step, setStep] = useState<Step>('files');
  const [picked, setPicked] = useState<Picked[]>([]);
  const [who, setWho] = useState(personId || '');
  const [adding, setAdding] = useState(false);
  const [mode, setMode] = useState<'download' | 'collect'>('download');
  const [sent, setSent] = useState<SharingLinksResponse | null>(null);

  const people = overview.people;
  const person = people.find((item) => item.id === who);
  const folders = picked.length > 0 && picked.every((item) => item.kind === 'folder');
  const send = async () => {
    const result = await run('send', () =>
      postJsonApi<SharingLinksResponse>('/api/v1/sharing/links', {
        person_id: who,
        items: picked.map((item) => ({ path: item.path, kind: item.kind })),
        mode: folders ? mode : 'download',
      }),
    );
    if (result) {
      setSent(result);
      setStep('send');
      void reload();
    }
  };

  const footer =
    step === 'files' ? (
      <>
        <span className="muted share-footer-note">
          {picked.length ? `${picked.length} chosen` : 'Tick what to send'}
        </span>
        <Button variant="primary" icon={ArrowRight} disabled={!picked.length} onClick={() => setStep('who')}>
          Next
        </Button>
      </>
    ) : step === 'who' && !adding ? (
      <>
        <Button icon={ArrowLeft} className="share-footer-note" onClick={() => setStep('files')}>
          Back
        </Button>
        <Button
          variant="primary"
          icon={Send}
          disabled={!person || person.state === 'needs_invite'}
          loading={pending === 'send'}
          onClick={() => void send()}
        >
          Make {picked.length === 1 ? 'the link' : `${picked.length} links`}
        </Button>
      </>
    ) : step === 'send' ? (
      <Button variant="primary" onClick={onClose}>
        Done
      </Button>
    ) : undefined;

  return (
    <Dialog open={open} onClose={onClose} title="Share files" size="lg" footer={footer}>
      <ol className="share-steps" aria-label="Steps">
        {STEPS.map(([id, label], index) => (
          <li key={id} aria-current={id === step ? 'step' : undefined} className={id === step ? 'active' : ''}>
            <span className="share-step-number">{index + 1}</span>
            {label}
          </li>
        ))}
      </ol>
      {step === 'files' && <FilePicker picked={picked} onChange={setPicked} />}
      {step === 'who' &&
        (adding ? (
          <AddPerson
            days={overview.days}
            defaultDays={overview.default_days}
            machinePage={overview.machine_page}
            back={() => setAdding(false)}
            onDone={(added) => {
              setWho(added.id);
              setAdding(false);
              void reload();
            }}
          />
        ) : (
          <div className="stack">
            {people.length === 0 && !admin ? (
              <Callout title="Nobody to send to yet">
                An administrator adds the people outside the household first, under People.
              </Callout>
            ) : people.length === 0 && !overview.tailscale_connected ? (
              <Callout
                tone="warning"
                icon={Settings2}
                title="Set up file sharing first"
                action={setUp && <Button onClick={setUp}>Set up</Button>}
              >
                Connect Tailscale once, so Mu3Lab can invite people outside the household and end their access on time.
              </Callout>
            ) : (
              <fieldset className="choice-list">
                <legend className="sr-only">Who to send to</legend>
                {people.map((item) => (
                  <label className="choice" key={item.id}>
                    <input
                      type="radio"
                      name="share-person"
                      checked={who === item.id}
                      disabled={item.state === 'needs_invite'}
                      onChange={() => setWho(item.id)}
                    />
                    <span>
                      <b>{item.name}</b>
                      <small>
                        {personStatus(item)} · {endsText(item)}
                      </small>
                    </span>
                  </label>
                ))}
                {admin && overview.tailscale_connected && (
                  <button type="button" className="choice choice-add" onClick={() => setAdding(true)}>
                    <UserPlus />
                    <span>
                      <b>Someone new</b>
                      <small>Add them and share this server with them in Tailscale</small>
                    </span>
                  </button>
                )}
              </fieldset>
            )}
            {folders && (
              <div className="field">
                <span>What they can do</span>
                <Segmented
                  label="What they can do"
                  value={mode}
                  options={[
                    { value: 'download', label: `Download ${picked.length === 1 ? 'it' : 'them'}` },
                    { value: 'collect', label: `Add files to ${picked.length === 1 ? 'it' : 'them'}` },
                  ]}
                  onChange={setMode}
                />
                <small>
                  {mode === 'collect'
                    ? 'They can upload into the folder but can’t see or change what’s in it.'
                    : 'They can see and download everything in the folder, as a zip if they like.'}
                </small>
              </div>
            )}
            {person && (
              <p className="muted">
                The {picked.length === 1 ? 'link stops' : 'links stop'} when {person.name}’s access ends (
                {endsText(person)}).
              </p>
            )}
          </div>
        ))}
      {step === 'send' && sent && <MessagePanel person={sent.person} links={sent.links} />}
    </Dialog>
  );
}
