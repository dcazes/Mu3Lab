import {
  Bell,
  Workflow,
  Bot,
  Cloud,
  HardDrive,
  History,
  KeyRound,
  type LucideIcon,
  Mic,
  Network,
  PackageOpen,
  Palette,
  Plug,
  Rocket,
  RefreshCw,
  Server,
  ShieldCheck,
  Sparkles,
  Thermometer,
} from 'lucide-react';

export interface SettingsSection {
  id: string;
  label: string;
  icon: LucideIcon;
  /** Its icon tile's colour on the front page; each is dark enough for a white symbol. */
  tile?: string;
  /** Other words people look for it by. */
  words?: string;
  /** Only administrators see it. */
  adminOnly?: boolean;
  /** Not on the front page: reached from this section's page, the bell or search. */
  within?: string;
  /** The heading it sits under on the front page. */
  group: SettingsGroup;
}

export type SettingsGroup = 'You' | 'Household' | 'Chat & voice' | 'This server' | 'Help';

/**
 * Settings by who it is for: your own first, then the household's, chat and voice, and the server.
 * Pages only an administrator uses are left out for everyone else.
 */
export const SETTINGS_SECTIONS: SettingsSection[] = [
  {
    id: 'appearance',
    label: 'Appearance',
    icon: Palette,
    tile: '#7c4fd6',
    words: 'theme dark light colour accent text size icons',
    group: 'You',
  },
  {
    id: 'sign-in',
    label: 'Sign-in & passwords',
    icon: KeyRound,
    tile: '#0b7f7a',
    words: 'login vault bitwarden account',
    group: 'You',
  },
  {
    id: 'notifications',
    label: 'Notifications',
    icon: Bell,
    tile: '#c23a63',
    words: 'alerts phone push bell',
    group: 'You',
  },
  {
    id: 'home-devices',
    label: 'Home devices',
    icon: Thermometer,
    tile: '#b9501f',
    words: 'thermostat camera',
    adminOnly: true,
    group: 'Household',
  },
  {
    id: 'automations',
    label: 'Automations',
    icon: Workflow,
    tile: '#1a6cb0',
    words: 'n8n flows bills reminders',
    group: 'Household',
  },
  {
    id: 'move-in',
    label: 'Bring in photos & files',
    icon: PackageOpen,
    tile: '#7a5a3a',
    words: 'move in import google takeout dropbox',
    group: 'Household',
  },
  {
    id: 'ai',
    label: 'Chat & AI',
    icon: Bot,
    tile: '#4f5bc4',
    words: 'models where answers come from local',
    group: 'Chat & voice',
  },
  // Chat & AI's other two tabs.
  {
    id: 'ai-providers',
    label: 'AI providers',
    icon: Cloud,
    words: 'api key outside',
    adminOnly: true,
    within: 'ai',
    group: 'Chat & voice',
  },
  {
    id: 'integrations',
    label: 'Apps in chat',
    icon: Plug,
    words: 'integrations assistants tools connect mcp',
    within: 'ai',
    group: 'Chat & voice',
  },
  {
    id: 'voice',
    label: 'Voice assistant',
    icon: Mic,
    tile: '#b03a72',
    words: 'talk speech livekit',
    group: 'Chat & voice',
  },
  {
    id: 'system',
    label: 'Updates & power',
    icon: RefreshCw,
    tile: '#1a7d48',
    words: 'system restart turn off tailscale private network version',
    adminOnly: true,
    group: 'This server',
  },
  {
    id: 'machines',
    label: 'Machines',
    icon: Server,
    tile: '#475069',
    words: 'computers sleep wake',
    adminOnly: true,
    group: 'This server',
  },
  {
    id: 'storage',
    label: 'Storage',
    icon: HardDrive,
    tile: '#96600a',
    words: 'drives disk space shared folders',
    adminOnly: true,
    group: 'This server',
  },
  {
    id: 'backups',
    label: 'Backups',
    icon: ShieldCheck,
    tile: '#1a7d48',
    words: 'kopia recovery sheet restore schedule',
    group: 'This server',
  },
  // From the bell.
  {
    id: 'activity',
    label: 'Activity',
    icon: History,
    words: 'history log what happened errors',
    adminOnly: true,
    within: 'system',
    group: 'This server',
  },
  // One computer, from Machines (/settings/machine/<id>).
  { id: 'machine', label: 'Machine', icon: Server, adminOnly: true, within: 'machines', group: 'This server' },
  // Updates & power's Advanced part: every port each app uses.
  { id: 'ports', label: 'Ports', icon: Network, adminOnly: true, within: 'system', group: 'This server' },
  // Linked from the Mu3Lab updates card and the user menu.
  { id: 'whats-new', label: "What's new", icon: Sparkles, adminOnly: true, within: 'system', group: 'This server' },
  // First-run help: on the front page until it is done, then from the user menu and search.
  { id: 'get-started', label: 'Get started', icon: Rocket, tile: '#4f5bc4', group: 'Help' },
];

export const settingsSectionsFor = (isAdmin: boolean) =>
  SETTINGS_SECTIONS.filter((section) => isAdmin || !section.adminOnly);

/** Whether a section answers what was typed in Settings' search. */
export const matches = (section: SettingsSection, search: string) =>
  search
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => `${section.label} ${section.words ?? ''}`.toLowerCase().includes(word));
