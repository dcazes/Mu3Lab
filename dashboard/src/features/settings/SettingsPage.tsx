import { ChevronLeft, ChevronRight } from 'lucide-react';
import { Fragment, useEffect, useSyncExternalStore } from 'react';
import { EmptyState } from '../../components/Layout';
import { GetStartedSettings, useGetStarted } from '../home/GetStarted';
import { Link, navigate } from '../../lib/router';
import { ActivitySettings } from './ActivitySettings';
import { AiProvidersSettings } from './AiProvidersSettings';
import { AiSettings } from './AiSettings';
import { AppearanceSettings } from './AppearanceSettings';
import { IntegrationsSettings } from './IntegrationsSettings';
import { Dot } from '../../components/Status';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { MachinePage } from '../machines/MachinePage';
import { MachinesSettings } from '../machines/MachinesSettings';
import { HomeDevicesSettings } from './HomeDevicesSettings';
import { MoveInSettings } from './MoveInSettings';
import { NotificationsSettings } from './NotificationsSettings';
import { AutomationsSettings } from './AutomationsSettings';
import { PortsSettings } from './PortsSettings';
import { menuState, settingsSectionsFor } from './sections';
import { BackupsSettings } from './BackupsSettings';
import { SignInSettings } from './SignInSettings';
import { StorageSettings } from './StorageSettings';
import { SystemSettings } from './SystemSettings';
import { VoiceSettings } from './VoiceSettings';
import { WhatsNew } from './WhatsNew';

// The shell's phone width: the tab bar's Settings opens the index below it.
const PHONE = '(max-width: 760px)';

/** True on a phone, where Settings is an index list and each page has a way back to it. */
function useIsPhone() {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia(PHONE);
      query.addEventListener('change', notify);
      return () => query.removeEventListener('change', notify);
    },
    () => window.matchMedia(PHONE).matches,
  );
}

/** The phone's own address for the index: /settings itself leads to Appearance for everyone else. */
export const SETTINGS_INDEX = '/settings/menu';

const PAGES: Record<string, (props: { id?: string }) => JSX.Element> = {
  'get-started': GetStartedSettings,
  ai: AiSettings,
  'ai-providers': AiProvidersSettings,
  integrations: IntegrationsSettings,
  'sign-in': SignInSettings,
  notifications: NotificationsSettings,
  automations: AutomationsSettings,
  'move-in': MoveInSettings,
  voice: VoiceSettings,
  storage: StorageSettings,
  backups: BackupsSettings,
  activity: ActivitySettings,
  system: SystemSettings,
  machines: MachinesSettings,
  machine: MachinePage,
  ports: PortsSettings,
  'home-devices': HomeDevicesSettings,
  appearance: AppearanceSettings,
  'whats-new': WhatsNew,
};

/** `id` is the second part of /settings/machine/<id>. */
export function SettingsPage({ section, id }: { section: string; id?: string }) {
  const sections = settingsSectionsFor(useIsAdmin());
  const { data } = useDashboard();
  // A row's state at a glance (Machines "1 of 2 on", Backups "Needs you"), or nothing.
  // The narrow desktop menu shows the dot and says the words to screen readers and on hover.
  const state = (id: string, dotOnly = false) => {
    const known = menuState(id, data);
    return (
      known && (
        <small className="settings-state" title={known.text}>
          <Dot tone={known.tone} />
          <span className={dotOnly ? 'sr-only' : undefined}>{known.text}</span>
        </small>
      )
    );
  };
  const current = sections.find((item) => item.id === section);
  const Page = current ? PAGES[section] : undefined;
  const highlighted = current?.within || section;
  // Get started leaves the menu once every step is done; it is still one click away in the user menu.
  const finished = useGetStarted()?.complete === true;
  const phone = useIsPhone();
  const index = section === 'menu';
  // Off a phone there is no index: the menu is always beside the page, so go to the first page.
  useEffect(() => {
    if (index && !phone) navigate('/settings/appearance', { replace: true });
  }, [index, phone]);
  const items = sections.filter(
    (item) => !item.within && !(item.id === 'get-started' && finished && section !== item.id),
  );
  if (index && !phone) return null;
  if (index)
    return (
      <div className="settings-index page">
        <h1>Settings</h1>
        {items.map(({ id, label, icon: Icon, group }, position) => (
          <Fragment key={id}>
            {group !== items[position - 1]?.group && <h2>{group}</h2>}
            <Link to={`/settings/${id}`} className="settings-index-link">
              <Icon aria-hidden="true" />
              <span>{label}</span>
              {state(id)}
              <ChevronRight aria-hidden="true" />
            </Link>
          </Fragment>
        ))}
      </div>
    );
  return (
    <div className="settings">
      {/* A page inside another (a machine, Ports) has its own link back to that page, the nearest parent. */}
      {phone ? (
        !current?.within && (
          <Link to={SETTINGS_INDEX} className="settings-back">
            <ChevronLeft aria-hidden="true" />
            Settings
          </Link>
        )
      ) : (
        <nav className="settings-nav" aria-label="Settings">
          {/* Not headings: the page's own title is its one h1. */}
          <p className="settings-nav-title">Settings</p>
          {items.map(({ id, label, icon: Icon, group }, position) => (
            <Fragment key={id}>
              {group !== items[position - 1]?.group && <p className="settings-nav-group">{group}</p>}
              <Link
                to={`/settings/${id}`}
                className={id === highlighted ? 'active' : ''}
                aria-current={id === section ? 'page' : undefined}
              >
                <Icon />
                {label}
                {state(id, true)}
              </Link>
            </Fragment>
          ))}
        </nav>
      )}
      <div className="settings-content page">
        {Page ? <Page id={id} /> : <EmptyState title="Settings page not found" />}
      </div>
    </div>
  );
}
