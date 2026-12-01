import { Eye, EyeOff, ShieldCheck, Unplug } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import {
  deleteApi,
  putJsonApi,
  type SharingTailscale,
  type SharingTailscaleResponse,
  type TailscalePolicy,
} from '../../api';
import { Button, ExternalButton } from '../../components/Button';
import { CopyField } from '../../components/CopyField';
import { useConfirm } from '../../components/Dialog';
import { Callout, Collapsible } from '../../components/Layout';
import { useAction } from '../../lib/useAction';
import './sharing.css';

export const POLICY_TEXT: Record<TailscalePolicy['state'], { tone: 'success' | 'warning' | 'info'; title: string }> = {
  limited: { tone: 'success', title: 'People you share with reach only Nextcloud on this server.' },
  open: { tone: 'warning', title: 'People you share with can reach every port on this server.' },
  missing: { tone: 'warning', title: 'People you share with can’t reach Nextcloud yet.' },
  unknown: { tone: 'info', title: 'Mu3Lab couldn’t tell what people you share with can reach.' },
};

export function PolicyCheck({ policy }: { policy: TailscalePolicy }) {
  const text = POLICY_TEXT[policy.state];
  return (
    <div className="stack">
      <Callout tone={text.tone} icon={ShieldCheck} title={text.title}>
        {policy.state === 'open' &&
          'Every other app still asks them to sign in, but limit them anyway. In Tailscale’s Access controls, add the rule below under "grants", and change any rule whose "src" is "*" to "autogroup:member" so it covers your own devices only.'}
        {policy.state === 'missing' &&
          `They can’t reach ${policy.missing.join(', ')}. In Tailscale’s Access controls, add the rule below under "grants".`}
        {policy.state === 'unknown' &&
          'Your access rules name tags or groups. Check that shared users reach this server only through the rule below.'}
      </Callout>
      {policy.state !== 'limited' && (
        <>
          <CopyField value={policy.rule} label="Tailscale rule" />
          <div>
            <ExternalButton href="https://login.tailscale.com/admin/acls/file" size="sm">
              Open Tailscale’s access controls
            </ExternalButton>
          </div>
        </>
      )}
    </div>
  );
}

/**
 * Connected: what people you share with can reach, and Disconnect. Shown from the People page's
 * File sharing section.
 */
export function TailscaleConnected({ tailscale, changed }: { tailscale: SharingTailscale; changed: () => void }) {
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const disconnect = async () => {
    if (
      !(await confirm({
        title: 'Disconnect Tailscale from file sharing?',
        description:
          'People already added keep their access, but Mu3Lab can’t add anyone new or withdraw access on its end date until you connect again. Withdraw it in Tailscale yourself meanwhile.',
        confirmLabel: 'Disconnect',
        tone: 'danger',
      }))
    )
      return;
    if (await run('disconnect', () => deleteApi('/api/v1/sharing/tailscale'), 'Tailscale disconnected')) changed();
  };
  return (
    <div className="stack">
      {tailscale.error && <p className="warning-text">{tailscale.error}</p>}
      {tailscale.policy && <PolicyCheck policy={tailscale.policy} />}
      <div>
        <Button icon={Unplug} loading={pending === 'disconnect'} onClick={() => void disconnect()}>
          Disconnect Tailscale
        </Button>
      </div>
    </div>
  );
}

/**
 * Set up file sharing once: connect a limited Tailscale key, so Mu3Lab can find each person's share
 * link, see when they accept it, withdraw it on time, and check what shared users can reach.
 */
export function TailscaleConnect({ tailscale, connected }: { tailscale: SharingTailscale; connected: () => void }) {
  const { pending, run } = useAction();
  const [clientId, setClientId] = useState('');
  const [secret, setSecret] = useState('');
  const [showSecret, setShowSecret] = useState(false);
  const connect = async (event: FormEvent) => {
    event.preventDefault();
    const result = await run(
      'connect',
      () =>
        putJsonApi<SharingTailscaleResponse>('/api/v1/sharing/tailscale', {
          client_id: clientId,
          client_secret: secret,
        }),
      'Tailscale connected',
    );
    if (result) {
      setClientId('');
      setSecret('');
      connected();
    }
  };
  return (
    <form className="form" onSubmit={connect}>
      <p>
        Once, give Mu3Lab a limited Tailscale key. With it Mu3Lab finds each person’s share link, sees when they accept
        it, withdraws it when their time is up, and checks they reach only Nextcloud. It can’t change anything else in
        your tailnet.
      </p>
      <ol className="steps-list">
        <li>
          <ExternalButton href={tailscale.clients_page} size="sm">
            Open Tailscale’s trust credentials
          </ExternalButton>
        </li>
        <li>
          Click <b>+ Credential</b>, keep <b>OAuth</b>, describe it as “Mu3Lab sharing” and <b>Continue</b>. Under
          Custom scopes, tick only these (ticking Policy File Read ticks the two Devices ones by itself):
          <ul className="scope-list">
            {tailscale.scopes.map((scope) => (
              <li key={scope}>
                <b>{scope}</b>
              </li>
            ))}
          </ul>
        </li>
        <li>
          Click <b>Generate credential</b>. On the <b>Credential created</b> page, copy the client ID and the client
          secret (it starts with tskey-api- and is shown only once) and paste them here.
        </li>
      </ol>
      <label className="field">
        <span>Client ID</span>
        <input
          value={clientId}
          onChange={(event) => setClientId(event.target.value)}
          autoComplete="off"
          data-bwignore="true"
          data-1p-ignore="true"
          data-lpignore="true"
          spellCheck={false}
          required
        />
      </label>
      <label className="field">
        <span>Client secret</span>
        <span className="secret-input">
          <input
            type={showSecret ? 'text' : 'password'}
            value={secret}
            onChange={(event) => setSecret(event.target.value)}
            // A password manager must not fill this with a saved password.
            autoComplete="new-password"
            data-bwignore="true"
            data-1p-ignore="true"
            data-lpignore="true"
            spellCheck={false}
            placeholder="tskey-api-…"
            required
          />
          <Button
            size="sm"
            variant="ghost"
            icon={showSecret ? EyeOff : Eye}
            aria-label={showSecret ? 'Hide the secret' : 'Show the secret'}
            onClick={() => setShowSecret(!showSecret)}
          />
        </span>
        <small>
          Tailscale shows it once, on the Credential created page. It starts with tskey-api- followed by the client ID.
        </small>
      </label>
      <div>
        <Button type="submit" variant="primary" loading={pending === 'connect'}>
          Connect Tailscale
        </Button>
      </div>
      <Collapsible title="Why can’t Mu3Lab make the share link itself?">
        Tailscale lets only a person’s own all-powerful key create share links, and those keys expire within 90 days. A
        limited key is safer and never expires, so you click Share once per person in Tailscale and Mu3Lab does the
        rest.
      </Collapsible>
    </form>
  );
}
