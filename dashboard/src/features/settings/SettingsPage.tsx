import { ChevronLeft, Search } from 'lucide-react';
import { type CSSProperties, useState } from 'react';
import { EmptyState, PageHeader } from '../../components/Layout';
import { RowGroup, SettingRow } from '../../components/SettingRow';
import { GetStartedSettings, useGetStarted } from '../home/GetStarted';
import { NeedsYou } from '../home/NeedsYou';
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
import { AutomationsSettings } from './AutomationsSettings';
import { PortsSettings } from './PortsSettings';
import { matches, type SettingsSection, settingsSectionsFor } from './sections';
import { BackupsSettings } from './BackupsSettings';
import { SignInSettings } from './SignInSettings';
import { StorageSettings } from './StorageSettings';
import { SystemSettings } from './SystemSettings';
import { useSettingValues } from './settingValues';
import { VoiceSettings } from './VoiceSettings';
import { WhatsNew } from './WhatsNew';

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

/**
 * Settings' front page: a search box, what needs the person, then every setting in its group with how
 * it is now, so most questions are answered without opening anything.
 */
function SettingsHome() {
  const sections = settingsSectionsFor(useIsAdmin());
  const values = useSettingValues();
  const [search, setSearch] = useState('');
  // Get started leaves the front page once every step is done; it is still in the user menu.
  const finished = useGetStarted()?.complete === true;
  const typed = search.trim();
  const shown = typed
    ? sections.filter((section) => section.id !== 'machine' && matches(section, typed))
    : sections.filter((section) => !section.within && !(section.id === 'get-started' && finished));
  const row = (section: SettingsSection) => {
    const { id, label, icon: Icon, tile } = section;
    return (
      <SettingRow
        key={id}
        to={`/settings/${id}`}
        label={label}
        icon={
          <span className="setting-icon" style={{ '--tile': tile } as CSSProperties} aria-hidden="true">
            <Icon />
          </span>
        }
        value={values[id]?.text}
        tone={values[id]?.tone}
      />
    );
  };
  const groups = [...new Set(shown.map((section) => section.group))];
  return (
    <div className="page settings-home">
      <PageHeader title="Settings" />
      <label className="search-input settings-search">
        <Search aria-hidden="true" />
        <input
          type="search"
          placeholder="Search settings"
          aria-label="Search settings"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </label>
      {!typed && <NeedsYou settings />}
      {typed ? (
        shown.length ? (
          <RowGroup title={`${shown.length} found`}>{shown.map(row)}</RowGroup>
        ) : (
          <EmptyState icon={Search} title="No setting found">
            Try another word, such as “dark”, “password” or “backup”.
          </EmptyState>
        )
      ) : (
        <div className="settings-groups">
          {groups.map((group) => (
            <RowGroup key={group} title={group}>
              {shown.filter((section) => section.group === group).map(row)}
            </RowGroup>
          ))}
        </div>
      )}
    </div>
  );
}

/** `id` is the second part of /settings/machine/<id>; no section is the front page. */
export function SettingsPage({ section, id }: { section?: string; id?: string }) {
  const sections = settingsSectionsFor(useIsAdmin());
  if (!section) return <SettingsHome />;
  const current = sections.find((item) => item.id === section);
  const Page = current ? PAGES[section] : undefined;
  return (
    <div className="settings">
      {/* These have their own link back to the page they belong to. */}
      {!['machine', 'ports', 'whats-new'].includes(section) && (
        <Link to="/settings" className="settings-back">
          <ChevronLeft aria-hidden="true" />
          Settings
        </Link>
      )}
      <div className="settings-content page">
        {Page ? <Page id={id} /> : <EmptyState title="Settings page not found" />}
      </div>
    </div>
  );
}
