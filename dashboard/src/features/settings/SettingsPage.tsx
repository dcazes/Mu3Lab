import { Fragment, useEffect, useRef } from 'react';
import { EmptyState } from '../../components/Layout';
import { GetStartedSettings, useGetStarted } from '../home/GetStarted';
import { Link } from '../../lib/router';
import { ActivitySettings } from './ActivitySettings';
import { AiProvidersSettings } from './AiProvidersSettings';
import { AiSettings } from './AiSettings';
import { AppearanceSettings } from './AppearanceSettings';
import { IntegrationsSettings } from './IntegrationsSettings';
import { useIsAdmin } from '../../state/dashboard';
import { MachinePage } from '../machines/MachinePage';
import { MachinesSettings } from '../machines/MachinesSettings';
import { HomeDevicesSettings } from './HomeDevicesSettings';
import { MoveInSettings } from './MoveInSettings';
import { NotificationsSettings } from './NotificationsSettings';
import { PortsSettings } from './PortsSettings';
import { settingsSectionsFor } from './sections';
import { BackupsSettings } from './BackupsSettings';
import { SignInSettings } from './SignInSettings';
import { StorageSettings } from './StorageSettings';
import { SystemSettings } from './SystemSettings';
import { VoiceSettings } from './VoiceSettings';
import { WhatsNew } from './WhatsNew';

const PAGES: Record<string, (props: { id?: string }) => JSX.Element> = {
  'get-started': GetStartedSettings,
  ai: AiSettings,
  'ai-providers': AiProvidersSettings,
  integrations: IntegrationsSettings,
  'sign-in': SignInSettings,
  notifications: NotificationsSettings,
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
  const current = sections.find((item) => item.id === section);
  const Page = current ? PAGES[section] : undefined;
  const highlighted = current?.within || section;
  // Get started leaves the menu once every step is done; it is still one click away in the user menu.
  const finished = useGetStarted()?.complete === true;
  // On a phone the menu is a scrolling strip: bring the current page's link into view.
  const nav = useRef<HTMLElement>(null);
  useEffect(() => {
    nav.current?.querySelector('a.active')?.scrollIntoView?.({ inline: 'center', block: 'nearest' });
  }, [highlighted]);
  return (
    <div className="settings">
      <nav className="settings-nav" aria-label="Settings" ref={nav}>
        <h1 className="settings-nav-title">Settings</h1>
        {sections
          .filter((item) => !item.within && !(item.id === 'get-started' && finished && section !== item.id))
          .map(({ id, label, icon: Icon, group }, index, shown) => (
            <Fragment key={id}>
              {group !== shown[index - 1]?.group && <h2 className="settings-nav-group">{group}</h2>}
              <Link
                to={`/settings/${id}`}
                className={id === highlighted ? 'active' : ''}
                aria-current={id === section ? 'page' : undefined}
              >
                <Icon />
                {label}
              </Link>
            </Fragment>
          ))}
      </nav>
      <div className="settings-content page">
        {Page ? <Page id={id} /> : <EmptyState title="Settings page not found" />}
      </div>
    </div>
  );
}
