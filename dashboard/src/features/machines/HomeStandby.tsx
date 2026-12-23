import { Activity, ChevronRight, Home, KeyRound, Power, RefreshCw } from 'lucide-react';
import { type ReactNode, useState } from 'react';
import {
  type HomeStatus,
  type JobResponse,
  type MachineDetail,
  type MachineView,
  type MakeHomeRenameResult,
  type StandInMachine,
  patchJsonApi,
  postApi,
  postJsonApi,
} from '../../api';
import { Button } from '../../components/Button';
import { Callout, Card } from '../../components/Layout';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Picker } from '../../components/Picker';
import { Segmented } from '../../components/Segmented';
import { toastUndo } from '../../lib/undo';
import { errorText, relativeTime } from '../../lib/format';
import { jobActive } from '../../lib/jobs';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { rememberAddresses } from '../../shell/StatusScreens';
import { showMoving } from '../../shell/MakeHomeOverlay';
import { JobDialog } from '../activity/JobDialog';
import { displayName, WAKE_GUIDE } from './machineText';

// Home follows the power (docs/multi-machine-plan.md 16.10): which machine serves Mu3Lab, which one
// stands in for it, how often the copy follows, and the wake switches.

const COPY_EVERY = [
  ['15m', 'Every 15 minutes'],
  ['hourly', 'Every hour'],
  ['6h', 'Every 6 hours'],
  ['daily', 'Once a day'],
  ['weekly', 'Once a week'],
  ['move_only', 'Only when moving home'],
] as const;

const HOME_PATH = '/api/v1/machines/home';

/** Which machine serves Mu3Lab now, for everyone; it also keeps every address the dashboard may be at. */
export function useHomeStatus(interval = 0) {
  const status = useApi<HomeStatus>(HOME_PATH, { interval });
  if (status.data) rememberAddresses(status.data.addresses);
  return status;
}

function useAttempt(onDone: () => void) {
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const attempt = async (key: string, work: () => Promise<unknown>) => {
    setBusy(key);
    setError('');
    try {
      await work();
      onDone();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setBusy('');
    }
  };
  return { busy, error, attempt };
}

/** Where the stand-in page is: the agent on the machine's own tailnet address (plan 16.7). */
const standInPage = (machine: MachineDetail) =>
  `http://${machine.tailnet_ip || `${displayName(machine.name)}’s tailnet address`}:7731/stand-in`;

const nameOf = (machines: { id: string; name: string }[], id: string) =>
  displayName(machines.find((m) => m.id === id)?.name ?? id);

/** Settings > Machines > Home and standby: shown once there is more than one machine. */
export function HomeStandbyPanel({ machines }: { machines: MachineView[] }) {
  const home = useHomeStatus();
  const { busy, error, attempt } = useAttempt(() => void home.reload());
  const [rename, setRename] = useState<MakeHomeRenameResult | null>(null);
  const status = home.data;
  if (!status || machines.length < 2) return null;
  const settings = status.settings;
  const save = (changes: Record<string, unknown>) => patchJsonApi(`${HOME_PATH}-settings`, changes);
  // Each choice saves at once; Undo puts back what it was.
  const change = (key: string, value: unknown, before: unknown) =>
    attempt('settings', async () => {
      await save({ [key]: value });
      // Taking over by itself also makes a slow copy run more often.
      const undo = { [key]: before, ...(key === 'stand_in_start' && { copy_every: settings?.copy_every }) };
      toastUndo('Saved', () => void attempt('settings', () => save(undo)), `home-${key}`);
    });
  const shown = (id: string) => nameOf(machines, id);
  const away = status.preferred_home !== status.home ? status.preferred_home : '';
  const summary = [
    `Home: ${shown(status.home)}${away ? ` while ${shown(away)}, the usual home, is away` : ''}`,
    settings && `copies ${COPY_EVERY.find(([value]) => value === settings.copy_every)?.[1].toLowerCase()}`,
    settings && (settings.hand_back === 'auto' ? 'moves back by itself' : 'asks before moving back'),
  ]
    .filter(Boolean)
    .join(' · ');
  const standIns = status.stand_ins;
  const automatic = settings?.stand_in_start === 'auto';
  const silenceLabel = automatic
    ? 'Take over once the home has been off for'
    : 'Offer to stand in once the home has been silent for';
  return (
    <Card
      title="Home and standby"
      description={summary}
      collapsible
      // Folded under the map; open when it has a warning to show.
      defaultOpen={
        status.address_mode !== 'swap' ||
        status.stand_ins.some((item) => ['needs_answer', 'failed'].includes(item.sync_state ?? ''))
      }
    >
      <div className="form">
        <Picker
          label="Usual home"
          value={status.preferred_home ?? status.home}
          options={machines.map((machine) => ({ value: machine.id, label: displayName(machine.name) }))}
          onChange={(id) => void change('preferred_home', id, status.preferred_home)}
          disabled={busy === 'settings'}
        />
        {settings && (
          <>
            <div className="field">
              <Picker
                label="Copy sign-in, passwords and settings to the machine that stands in"
                value={settings.copy_every}
                options={COPY_EVERY.map(([value, label]) => ({ value, label }))}
                onChange={(value) => void change('copy_every', value, settings.copy_every)}
              />
              <small className="muted">
                Only when something changed, and only while that machine is on: it is never woken for this.
              </small>
            </div>
            <div className="field">
              <span>When the usual home is back</span>
              <Segmented
                label="When the usual home is back"
                value={settings.hand_back}
                options={[
                  { value: 'ask', label: 'Ask before moving home back' },
                  { value: 'auto', label: 'Move home back by itself' },
                ]}
                onChange={(value) => void change('hand_back', value, settings.hand_back)}
              />
            </div>
            <div className="field">
              <span>If the home goes off without warning</span>
              <Segmented
                label="If the home goes off without warning"
                value={settings.stand_in_start}
                options={[
                  { value: 'ask', label: 'Wait for an administrator' },
                  { value: 'auto', label: 'Take over by itself' },
                ]}
                onChange={(value) => void change('stand_in_start', value, settings.stand_in_start)}
              />
              <small className={automatic && status.address_mode !== 'swap' ? 'error-text' : 'muted'}>
                {!automatic
                  ? 'An administrator starts it from the page of the machine that stands in, with the takeover passphrase.'
                  : status.address_mode !== 'swap'
                    ? 'This can’t happen until Mu3Lab may rename machines in Tailscale (see Address below).'
                    : 'Mu3Lab’s usual address then opens from the machine that stands in. It only happens when Mu3Lab was turned off on the home, or when Tailscale also says that computer is offline. What changed on each while they were apart is combined once both are on.'}
              </small>
            </div>
            <div className="field">
              <span>{silenceLabel}</span>
              <Segmented
                label={silenceLabel}
                value={String(settings.stand_in_after_minutes)}
                options={[5, 15, 30, 60].map((minutes) => ({ value: String(minutes), label: `${minutes} min` }))}
                onChange={(value) =>
                  void change('stand_in_after_minutes', Number(value), settings.stand_in_after_minutes)
                }
              />
            </div>
            <div className="field">
              <span>Before turning off the home</span>
              <Segmented
                label="Before turning off the home"
                value={settings.move_before_turn_off}
                options={[
                  { value: 'always', label: 'Move home to a machine that stays on' },
                  { value: 'ask', label: 'Ask' },
                  { value: 'never', label: 'Don’t move home' },
                ]}
                onChange={(value) => void change('move_before_turn_off', value, settings.move_before_turn_off)}
              />
            </div>
          </>
        )}
        <h3>Address</h3>
        <p className="muted">
          Mu3Lab is at <strong>{status.addresses[0] ?? 'its private address'}</strong>.
        </p>
        {status.address_mode === 'swap' ? (
          <p className="muted">
            When home moves, Mu3Lab renames the machines in Tailscale, so this address follows it and nobody changes
            anything.
          </p>
        ) : (
          <Callout
            tone="warning"
            title="The address changes when home moves"
            action={
              <Button
                loading={busy === 'rename'}
                onClick={() =>
                  void attempt('rename', async () =>
                    setRename(await postApi<MakeHomeRenameResult>('/api/v1/machines/make-home/allow-rename')),
                  )
                }
              >
                Check rename permission
              </Button>
            }
          >
            Mu3Lab may not rename machines in Tailscale, so another machine serves at its own address. People then open
            that address and sign in there once; Bitwarden and other phone apps keep the usual address until home is
            back. Give the Tailscale key “Devices: write” in Settings › Sharing, then check again.
          </Callout>
        )}
        {rename?.message && <p className={rename.allowed ? 'muted' : 'error-text'}>{rename.message}</p>}
        {standIns.length > 0 && (
          <>
            <h3>Standing in</h3>
            {standIns.map((item) => (
              <div key={item.machine}>
                <p className="muted">
                  {shown(item.machine)}: in step {item.copy_at ? relativeTime(item.copy_at) : 'not yet'}
                  {item.waiting ? ' · changes wait for it to be on' : ''}
                </p>
                <Combined
                  item={item}
                  here={shown(status.home)}
                  there={shown(item.machine)}
                  onChange={() => void home.reload()}
                />
              </div>
            ))}
          </>
        )}
        {status.backups_on && (
          <p className="muted">
            Backups wait until {nameOf(machines, status.backups_on)} serves Mu3Lab again: they stay with its drive.
          </p>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
      </div>
    </Card>
  );
}

/** Both machines served Mu3Lab while apart: what combining them came to, or what only a person can decide (16.16). */
function Combined({
  item,
  here,
  there,
  onChange,
}: {
  item: StandInMachine;
  here: string;
  there: string;
  onChange: () => void;
}) {
  const { busy, error, attempt } = useAttempt(onChange);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [jobId, setJobId] = useState<string | null>(null);
  const people = item.sync_people ?? [];
  const told = item.sync_told ?? [];
  const send = () =>
    attempt('answer', async () => {
      const path = `/api/v1/machines/${encodeURIComponent(item.machine)}/sync-answers`;
      setJobId((await postJsonApi<JobResponse>(path, { answers })).job.id);
    });
  return (
    <>
      {item.sync_state === 'done' && item.sync_at && (
        <>
          <p className="muted">
            {here} and {there} each served Mu3Lab for a while; their changes were combined {relativeTime(item.sync_at)}.
          </p>
          {told.length > 0 && (
            <ul className="muted">
              {told.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          )}
        </>
      )}
      {item.sync_state === 'failed' && (
        <Callout tone="warning" title={`The changes on ${there} aren’t combined yet`}>
          Nothing was lost: {there} keeps its own version, and Mu3Lab tries again. {item.sync_error}
        </Callout>
      )}
      {item.sync_state === 'needs_answer' && (
        <Callout
          tone="warning"
          title="Which vault password should stay?"
          action={
            <Button
              variant="primary"
              loading={busy === 'answer'}
              disabled={people.some((person) => !answers[person.email])}
              onClick={() => void send()}
            >
              Combine them
            </Button>
          }
        >
          <p>
            Nothing was changed yet. Vault items from both are kept, except items that only the other password opens:
            those stay in the version Mu3Lab saves before combining.
          </p>
          {people.map((person) => (
            <div key={person.email} className="field">
              <span>
                {person.email}{' '}
                {person.reason === 'accounts'
                  ? 'made a vault account on each computer'
                  : 'has a different vault password on each computer'}
              </span>
              <Segmented
                label={`Vault password to keep for ${person.email}`}
                value={answers[person.email] ?? ''}
                options={[
                  { value: 'ours', label: `The one on ${here}` },
                  { value: 'theirs', label: `The one on ${there}` },
                ]}
                onChange={(value) => setAnswers((now) => ({ ...now, [person.email]: value }))}
              />
            </div>
          ))}
          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
        </Callout>
      )}
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          onChange();
        }}
      />
    </>
  );
}

/** For administrators, on every page with machine banners: the usual home is back; move home back to it? */
export function HandBackBanner() {
  const admin = useIsAdmin();
  const home = useHomeStatus(admin ? 60_000 : 0);
  const { machines } = useDashboard().data;
  const { busy, error, attempt } = useAttempt(() => void home.reload());
  const confirm = useConfirm();
  const offer = home.data?.hand_back_offer;
  if (!admin || !offer) return null;
  const name = nameOf(machines ?? [], offer);
  const moveBack = async () => {
    const ok = await confirm({
      title: `Move home back to ${name}?`,
      description:
        'Sign-in, the vault and this dashboard pause for about a minute, for everyone, while what changed goes back.',
      confirmLabel: 'Move home back',
    });
    if (ok)
      await attempt('move', async () => {
        await postJsonApi(`/api/v1/machines/${encodeURIComponent(offer)}/make-home`, {});
        showMoving();
      });
  };
  return (
    <Callout
      tone="info"
      icon={Home}
      title={`${name} is back. Move home back to it?`}
      action={
        <>
          <Button variant="primary" loading={busy === 'move'} onClick={() => void moveBack()}>
            Move home back
          </Button>
          <Button
            loading={busy === 'snooze'}
            onClick={() => void attempt('snooze', () => postApi('/api/v1/machines/hand-back/snooze'))}
          >
            Not now
          </Button>
        </>
      }
    >
      What changed meanwhile goes back with it. Mu3Lab pauses for about a minute.
      {error && <span className="error-text"> {error}</span>}
    </Callout>
  );
}

/** A machine's page: set it up to stand in for the home machine while that is off (16.5). */
export function StandInCard({ machine, onChange }: { machine: MachineDetail; onChange: () => void }) {
  const admin = useIsAdmin();
  const [open, setOpen] = useState(false);
  const [first, setFirst] = useState('');
  const [second, setSecond] = useState('');
  const [jobId, setJobId] = useState<string | null>(null);
  const { busy, error, attempt } = useAttempt(onChange);
  const automatic = useHomeStatus().data?.settings?.stand_in_start === 'auto';
  if (!admin || machine.is_home || machine.state === 'joining') return null;
  const path = `/api/v1/machines/${encodeURIComponent(machine.id)}/stand-in`;
  const mismatch = second.length > 0 && first !== second;
  const job = machine.stand_in_job;
  const working = job ? jobActive(job.state) : false;
  // Each of these is a job: its window opens, with how far it is and why it stopped if it does.
  const follow = async (started: Promise<JobResponse>) => setJobId((await started).job.id);
  const start = () =>
    attempt('setup', async () => {
      await follow(postJsonApi<JobResponse>(path, { enabled: true, passphrase: first }));
      setOpen(false);
      setFirst('');
      setSecond('');
    });
  return (
    <>
      <Card
        title="Stand in for the home machine"
        description={
          machine.can_stand_in
            ? `${displayName(machine.name)} keeps a copy of sign-in, passwords and settings (copy from ${
                machine.standby_copy_at ? relativeTime(machine.standby_copy_at) : 'not yet'
              }). ${
                automatic
                  ? `If the home machine goes off, it takes over by itself. If it ever doesn’t, open`
                  : `If the home machine is off, open`
              } ${standInPage(machine)} and type the takeover passphrase.`
            : `While the home machine is off, ${displayName(machine.name)} can serve the dashboard, sign-in and the vault from a copy it keeps. An administrator starts it from ${displayName(machine.name)}’s own page, or it takes over by itself if you choose that under Home and standby.`
        }
        actions={
          job && working ? (
            <Button icon={Activity} onClick={() => setJobId(job.job_id)}>
              See progress
            </Button>
          ) : machine.can_stand_in ? (
            <>
              <Button
                icon={RefreshCw}
                loading={busy === 'refresh'}
                disabled={machine.state !== 'on'}
                onClick={() => void attempt('refresh', () => follow(postApi<JobResponse>(`${path}/refresh`)))}
              >
                Refresh the copy now
              </Button>
              <Button
                loading={busy === 'off'}
                onClick={() => void attempt('off', () => follow(postJsonApi<JobResponse>(path, { enabled: false })))}
              >
                Stop standing in
              </Button>
            </>
          ) : (
            <Button icon={KeyRound} disabled={machine.state !== 'on'} onClick={() => setOpen(true)}>
              Set up standing in
            </Button>
          )
        }
      />
      {error && !open && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {job?.state === 'failed' && (
        <p className="error-text" role="alert">
          The last try didn’t finish: {job.detail}
        </p>
      )}
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          onChange();
        }}
      />
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title={`Let ${displayName(machine.name)} stand in`}
        description="A takeover passphrase guards the page that starts it. It is saved in every administrator’s vault, which your phone keeps even while the vault is down."
        footer={
          <>
            <Button onClick={() => setOpen(false)}>Cancel</Button>
            <Button
              variant="primary"
              loading={busy === 'setup'}
              disabled={first.length < 10 || first !== second}
              onClick={() => void start()}
            >
              Set up
            </Button>
          </>
        }
      >
        <div className="form">
          <label className="field">
            <span>Takeover passphrase (at least 10 characters)</span>
            <input
              type="password"
              autoComplete="new-password"
              value={first}
              onChange={(e) => setFirst(e.target.value)}
              data-autofocus
            />
          </label>
          <label className="field">
            <span>Type it again</span>
            <input
              type="password"
              autoComplete="new-password"
              value={second}
              onChange={(e) => setSecond(e.target.value)}
            />
          </label>
          {mismatch && <p className="error-text">The two don’t match.</p>}
          <p className="muted">
            {displayName(machine.name)} gets the dashboard’s services (switched off) and the core’s downloads, then its
            first copy. This takes a few minutes. So the two can swap places, this computer gets a secure connection
            (OpenSSH) if it has none.
          </p>
          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
        </div>
      </Dialog>
    </>
  );
}

const WAKE_HELP = {
  lan: 'Turn it on in the computer’s startup settings (the screen before it starts, often opened with Del or F2), and keep it on a network cable.',
  wifi: 'This Wi-Fi card can’t wake the computer. A network cable can, if the computer has a socket for one.',
} as const;

/** The technical words, folded: what the startup settings call these switches, or the command to run. */
function TechFold({ summary, children }: { summary: string; children: ReactNode }) {
  return (
    <details className="machine-advanced">
      <summary>
        <ChevronRight aria-hidden="true" />
        {summary}
      </summary>
      <small className="muted">{children}</small>
    </details>
  );
}

/** A machine's page: waking it over the network by cable or Wi-Fi, and waking it for backups (16.9). */
export function WakeCard({ machine, onChange }: { machine: MachineDetail; onChange: () => void }) {
  const admin = useIsAdmin();
  const { busy, error, attempt } = useAttempt(onChange);
  if (!admin || machine.state === 'joining') return null;
  const facts = machine.facts;
  const ways = [
    ['lan', 'Wake by network cable (Wake-on-LAN)', facts.wol],
    ['wifi', 'Wake by Wi-Fi', facts.wowlan],
  ] as const;
  return (
    <Card title="Waking over the network">
      <div className="form">
        {machine.state !== 'on' && (
          <p className="muted">These switches change only while {displayName(machine.name)} is on.</p>
        )}
        {!facts.wake_switch && (
          <>
            <p className="muted">
              These switches need a one-time permission on {displayName(machine.name)}: run Mu3Lab’s installer on it
              again, from its Mu3Lab folder.
            </p>
            <TechFold summary="Show command">
              <code>./install.sh</code>
            </TechFold>
          </>
        )}
        {ways.map(([kind, label, state]) => (
          <div key={kind}>
            <label className="switch-field">
              <span className="switch-label">{label}</span>
              <input
                type="checkbox"
                role="switch"
                aria-label={label}
                checked={state === 'enabled'}
                disabled={state === 'none' || !facts.wake_switch || busy === kind || machine.state !== 'on'}
                onChange={(event) =>
                  void attempt(kind, () =>
                    postJsonApi(`/api/v1/machines/${encodeURIComponent(machine.id)}/wake-switch`, {
                      kind,
                      on: event.target.checked,
                    }),
                  )
                }
              />
            </label>
            {state === 'none' && <small className="muted">{WAKE_HELP[kind]}</small>}
            {state === 'none' && kind === 'lan' && (
              <TechFold summary="What the settings call it">
                Turn on “Wake on LAN” (or “Power On by PCI-E”, “Resume by LAN”) and turn off “ErP”.
              </TechFold>
            )}
          </div>
        ))}
        {(!facts.wake_switch || (facts.wol !== 'enabled' && facts.wowlan !== 'enabled')) && (
          <a className="link-button" href={WAKE_GUIDE} target="_blank" rel="noreferrer">
            Step-by-step guide to waking a computer
          </a>
        )}
        {facts.wowlan !== 'none' && facts.wol === 'none' && (
          <p className="muted">
            Woken only by Wi-Fi, {displayName(machine.name)} is put to sleep, never shut down: Wi-Fi can’t wake a
            computer that is off.
          </p>
        )}
        {machine.is_home && (
          <label className="switch-field">
            <span className="switch-label">Wake it for the weekly backup when it isn’t home</span>
            <input
              type="checkbox"
              role="switch"
              aria-label="Wake it for the weekly backup"
              checked={machine.wake_for_backups}
              onChange={(event) =>
                void attempt('backups', () =>
                  patchJsonApi(`/api/v1/machines/${encodeURIComponent(machine.id)}`, {
                    wake_for_backups: event.target.checked,
                  }),
                )
              }
            />
          </label>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
      </div>
    </Card>
  );
}

/** A machine Turn off stopped Mu3Lab on (the computer stayed on): start it again. */
export function Mu3LabStopped({ machine, onChange }: { machine: MachineDetail; onChange: () => void }) {
  const admin = useIsAdmin();
  const { busy, error, attempt } = useAttempt(onChange);
  if (!admin || !machine.mu3lab_stopped || machine.is_home) return null;
  return (
    <Callout
      tone="info"
      icon={Power}
      title={`Mu3Lab is stopped on ${displayName(machine.name)}`}
      action={
        <Button
          variant="primary"
          loading={busy === 'start'}
          disabled={machine.state !== 'on'}
          onClick={() =>
            void attempt('start', () =>
              postJsonApi(`/api/v1/machines/${encodeURIComponent(machine.id)}/mu3lab`, { running: true }),
            )
          }
        >
          Start Mu3Lab
        </Button>
      }
    >
      The computer is on for other programs; its apps are stopped.
      {error && <span className="error-text"> {error}</span>}
    </Callout>
  );
}
