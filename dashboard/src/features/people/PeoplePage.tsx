import { ArrowLeft, Home, Share2, UserPlus } from 'lucide-react';
import { useState } from 'react';
import type { SharingOverview, SharingTailscaleResponse } from '../../api';
import { Button, LinkButton } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { EmptyState, PageHeader } from '../../components/Layout';
import { navigate, usePath } from '../../lib/router';
import { useApi } from '../../lib/useApi';
import { useIsAdmin } from '../../state/dashboard';
import { AddPerson } from '../sharing/AddPerson';
import { ShareDialog } from '../sharing/ShareDialog';
import { TailscaleConnect, TailscaleConnected } from '../sharing/TailscaleSetup';
import { FileSharingSection } from './FileSharing';
import { AddHouseholdPerson, HouseholdSection, useHousehold } from './Household';
import './people.css';

type Adding = 'choose' | 'household' | 'outside';
type Panel = { kind: 'share'; personId?: string } | { kind: 'add'; step: Adding } | { kind: 'tailscale' } | null;

const ADD_TITLE: Record<Adding, string> = {
  choose: 'Add a person',
  household: 'Add someone to the household',
  outside: 'Add someone outside the household',
};

/**
 * People: the household (accounts, for administrators) and file sharing (people outside the
 * household you send Nextcloud files to). One Add person asks which of the two first.
 */
export function PeoplePage() {
  const admin = useIsAdmin();
  const path = usePath();
  const household = useHousehold(admin);
  const sharing = useApi<SharingOverview>('/api/v1/sharing');
  const tailscale = useApi<SharingTailscaleResponse>(admin ? '/api/v1/sharing/tailscale' : null);
  // /people/send (Nextcloud's shortcuts, Share outside…) opens straight on Share files.
  const [panel, setPanel] = useState<Panel>(() => (path === '/people/send' ? { kind: 'share' } : null));
  const close = () => {
    setPanel(null);
    if (path !== '/people') navigate('/people', { replace: true });
  };
  const overview = sharing.data;
  const filesApp = Boolean(overview?.files_app);
  const reloadSharing = () => {
    void sharing.reload();
    void tailscale.reload();
  };
  const add = (step: Adding = 'choose') => setPanel({ kind: 'add', step });
  const adding = panel?.kind === 'add' ? panel.step : null;
  const tailscaleState = tailscale.data?.tailscale ?? null;

  return (
    <>
      <PageHeader
        title="People"
        description={
          admin
            ? 'Your household, who signs in to every app, and the people outside it you send files to.'
            : 'The people outside the household you send files to.'
        }
        actions={
          <>
            {admin && (
              <Button icon={UserPlus} onClick={() => add()}>
                Add person
              </Button>
            )}
            {filesApp && (
              <Button variant="primary" icon={Share2} onClick={() => setPanel({ kind: 'share' })}>
                Share files
              </Button>
            )}
          </>
        }
      />

      <div className="people-sections">
        {admin && <HouseholdSection household={household} add={() => add('household')} />}

        <section className="people-section" aria-labelledby="sharing-title">
          <div className="section-title">
            <h2 id="sharing-title">
              <Share2 /> File sharing
            </h2>
          </div>
          <p className="muted people-section-note">
            Send files from your Nextcloud to people outside the household. They open them over Tailscale, for as long
            as you choose, with no account here.
          </p>
          {sharing.error && !overview ? (
            <p className="error-text">Could not load file sharing: {sharing.error}</p>
          ) : !overview ? (
            <p className="muted">Loading…</p>
          ) : !overview.files_app ? (
            <EmptyState
              icon={Share2}
              title="Install Nextcloud first"
              action={<LinkButton to="/apps/nextcloud">Open Nextcloud</LinkButton>}
            >
              File sharing sends files from Nextcloud.
            </EmptyState>
          ) : (
            <FileSharingSection
              overview={overview}
              reload={reloadSharing}
              share={(personId) => setPanel({ kind: 'share', personId })}
              add={() => add('outside')}
              tailscale={tailscaleState}
              openTailscale={() => setPanel({ kind: 'tailscale' })}
            />
          )}
        </section>
      </div>

      {overview && (
        <ShareDialog
          open={panel?.kind === 'share'}
          onClose={close}
          overview={overview}
          personId={panel?.kind === 'share' ? panel.personId : undefined}
          reload={sharing.reload}
        />
      )}

      <Dialog open={adding !== null} onClose={close} title={ADD_TITLE[adding || 'choose']}>
        {adding === 'choose' && (
          <div className="choice-list people-add-choice">
            <button type="button" className="choice" onClick={() => add('household')} data-autofocus>
              <Home />
              <span>
                <b>Someone in the household</b>
                <small>Gets their own account and signs in to every app, chat and the dashboard.</small>
              </span>
            </button>
            <button type="button" className="choice" disabled={!filesApp} onClick={() => add('outside')}>
              <Share2 />
              <span>
                <b>Someone outside, just for files</b>
                <small>
                  {filesApp
                    ? 'No account. Opens only the files you send them, until the end date you choose.'
                    : 'Install Nextcloud first: file sharing sends files from it.'}
                </small>
              </span>
            </button>
          </div>
        )}
        {adding === 'household' && <AddHouseholdPerson added={() => void household.reload()} />}
        {adding === 'outside' &&
          overview &&
          (!overview.tailscale_connected ? (
            <div className="stack">
              <p>
                First, once: connect Tailscale, so Mu3Lab can invite people from outside and end their access on time.
              </p>
              {tailscaleState ? (
                <TailscaleConnect tailscale={tailscaleState} connected={reloadSharing} />
              ) : (
                <p className="muted">Loading…</p>
              )}
            </div>
          ) : (
            <AddPerson
              days={overview.days}
              defaultDays={overview.default_days}
              machinePage={overview.machine_page}
              onDone={(person) => {
                reloadSharing();
                setPanel({ kind: 'share', personId: person.id });
              }}
            />
          ))}
        {adding && adding !== 'choose' && (
          <div className="people-add-back">
            <Button size="sm" variant="ghost" icon={ArrowLeft} onClick={() => add()}>
              Back
            </Button>
          </div>
        )}
      </Dialog>

      <Dialog open={panel?.kind === 'tailscale'} onClose={close} title="File sharing over Tailscale">
        {!tailscaleState ? (
          <p className="muted">{tailscale.error || 'Loading…'}</p>
        ) : tailscaleState.connected ? (
          <TailscaleConnected tailscale={tailscaleState} changed={reloadSharing} />
        ) : (
          <TailscaleConnect
            tailscale={tailscaleState}
            connected={() => {
              reloadSharing();
              close();
            }}
          />
        )}
      </Dialog>
    </>
  );
}
