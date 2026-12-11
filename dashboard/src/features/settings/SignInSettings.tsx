import { KeyRound, ShieldAlert } from 'lucide-react';
import type { Service, VaultStatus } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { ExternalButton } from '../../components/Button';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Summary } from '../../components/Viz';
import { Badge, Dot } from '../../components/Status';
import { humanize } from '../../lib/format';
import { Link } from '../../lib/router';
import { isInstalled, launchTarget, signInSummary } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';
import { VaultSetupCard } from './VaultSetup';

/** Working, or turned off on purpose: nothing to look at. */
const settled = (service: Service) => ['ready', 'off', 'unsupported'].includes(service.identity!.state);

export type SignInKind = 'mu3lab' | 'own' | 'unavailable';

/** How an app signs people in: your Mu3Lab login, its own login saved to your vault, or not working now. */
export function signInKind(service: Service): SignInKind {
  const { mode, state } = service.identity!;
  if (state === 'degraded') return 'unavailable';
  return ['native_oidc', 'trusted_header'].includes(mode) ? 'mu3lab' : 'own';
}

/** The same three groups in the picture and the lists below it, so the numbers match. */
const KINDS: { kind: SignInKind; label: string }[] = [
  { kind: 'mu3lab', label: 'Mu3Lab sign-in' },
  { kind: 'own', label: 'Own login' },
  { kind: 'unavailable', label: 'Unavailable' },
];

const STATE_WORD: Record<string, string> = {
  ready: 'Working',
  off: 'Stopped',
  unsupported: 'Own login',
  degraded: 'App unavailable',
};

/** The sentence at the top of the page and how worried it sounds. */
export function signInSentence(count: Record<SignInKind, number>, vaultTrouble = false) {
  const own = count.own;
  const saved = vaultTrouble ? 'saved to your vault as Mu3Lab gets to them' : 'all saved to your vault';
  const parts = [
    `Your Mu3Lab login opens ${count.mu3lab} ${count.mu3lab === 1 ? 'app' : 'apps'}; ${own} keep${own === 1 ? 's' : ''} ${own === 1 ? 'its' : 'their'} own, ${saved}.`,
  ];
  if (count.unavailable)
    parts.push(`${count.unavailable} ${count.unavailable === 1 ? 'is' : 'are'} unavailable right now.`);
  return parts.join(' ');
}

function SignInBar({ count }: { count: Record<SignInKind, number> }) {
  const total = KINDS.reduce((sum, { kind }) => sum + count[kind], 0) || 1;
  const text = KINDS.map(({ kind, label }) => `${count[kind]} ${label}`).join(', ');
  return (
    <div className="you-stack">
      <div className="you-stack-bar" role="img" aria-label={`How apps sign you in: ${text}`}>
        {KINDS.filter(({ kind }) => count[kind] > 0).map(({ kind }) => (
          <i key={kind} className={`is-${kind}`} style={{ flexGrow: count[kind] / total }} />
        ))}
      </div>
      <ul className="you-legend">
        {KINDS.map(({ kind, label }) => (
          <li key={kind}>
            <i className={`is-${kind}`} aria-hidden="true" />
            {label} <b>{count[kind]}</b>
          </li>
        ))}
      </ul>
    </div>
  );
}

function SignInRow({ service }: { service: Service }) {
  const summary = signInSummary(service);
  const identity = service.identity!;
  const kind = signInKind(service);
  return (
    <div className="row">
      <Link to={`/apps/${service.id}`} className="row-main">
        <AppIcon id={service.id} />
        <span className="row-text">
          <b>{service.name}</b>
          <small>
            {kind === 'unavailable' && identity.detail
              ? identity.detail
              : kind === 'own'
                ? 'Own login, saved to your vault'
                : 'Mu3Lab sign-in'}
          </small>
        </span>
      </Link>
      <Badge tone={summary.tone}>
        <Dot tone={summary.tone} />
        {STATE_WORD[identity.state] ?? humanize(identity.state)}
      </Badge>
    </div>
  );
}

export function SignInSettings() {
  const { data } = useDashboard();
  const vault = useApi<VaultStatus>('/api/v1/vault/status');
  const admin = data.identity.is_admin;
  const services = data.services.services.filter(
    (service) => isInstalled(service) && service.identity && service.identity.mode !== 'none',
  );
  const authentik = data.services.services.find((service) => service.id === 'authentik');
  const authentikTarget = authentik && launchTarget(authentik);
  const group = (kind: SignInKind) => services.filter((service) => signInKind(service) === kind);
  const sso = group('mu3lab');
  const own = group('own');
  const unavailable = group('unavailable');
  const working = sso.filter((service) => service.identity!.state === 'ready').length;
  const off = sso.filter((service) => service.identity!.state === 'off').length;
  const count = { mu3lab: sso.length, own: own.length, unavailable: unavailable.length };
  const vaultTrouble =
    Boolean(vault.data?.automatic?.error) ||
    (vault.data?.automatic?.people ?? []).some((p) => p.state !== 'up_to_date');
  // Apps on a machine that is off are something to look at, not a failure (the Tone Rule).
  const tone =
    count.unavailable || !data.identity.writes_enabled || vaultTrouble || services.some((service) => !settled(service))
      ? 'amber'
      : 'green';
  const rows = (list: Service[]) => (
    <div className="rows">
      {list.map((service) => (
        <SignInRow key={service.id} service={service} />
      ))}
    </div>
  );
  return (
    <>
      <PageHeader
        title="Sign-in & passwords"
        description="How you sign in to your apps. Most use your Mu3Lab login; the rest keep their own, saved to your vault so Bitwarden fills it in."
        help={
          <>
            <p>Apps that support it open with your Mu3Lab login, so there is nothing extra to remember.</p>
            <p>
              The others keep their own login. Mu3Lab saves it into your private vault, and the Bitwarden extension
              fills it in when you open the app.
            </p>
            <p>An app that is stopped shows as Stopped here; its sign-in works again when it starts.</p>
          </>
        }
        actions={
          admin &&
          authentikTarget && <ExternalButton href={authentikTarget.url}>Manage users in Authentik</ExternalButton>
        }
      />
      {services.length > 0 && (
        <Summary tone={tone} picture={<SignInBar count={count} />}>
          {signInSentence(count, Boolean(vaultTrouble))}
        </Summary>
      )}
      {/* Only when Mu3Lab cannot confirm who is signed in: then nothing can be changed. */}
      {!data.identity.writes_enabled && (
        <Callout tone="warning" icon={ShieldAlert} title="Sign-in protection is not verified">
          {data.identity.detail}
        </Callout>
      )}
      <VaultSetupCard />
      {!services.length ? (
        <EmptyState icon={KeyRound} title="No apps with sign-in yet" />
      ) : (
        <>
          {unavailable.length > 0 && (
            <Card
              title={`Unavailable (${unavailable.length})`}
              description="These apps can’t sign anyone in right now. Each line says why."
              flush
              collapsible
            >
              {rows(unavailable)}
            </Card>
          )}
          {sso.length > 0 && (
            <Card
              title={`Mu3Lab sign-in (${sso.length})`}
              description={`They open with your Mu3Lab login: ${working} working now${
                off ? `, ${off} stopped until ${off === 1 ? 'it starts' : 'they start'}` : ''
              }.`}
              flush
              collapsible
              defaultOpen={!sso.every(settled)}
            >
              {rows(sso)}
            </Card>
          )}
          {own.length > 0 && (
            <Card
              title={`Own login (${own.length})`}
              description="Mu3Lab saves each login to your vault, so Bitwarden fills it in when you open the app."
              flush
              collapsible
              defaultOpen={!own.every(settled)}
            >
              {rows(own)}
            </Card>
          )}
        </>
      )}
    </>
  );
}
