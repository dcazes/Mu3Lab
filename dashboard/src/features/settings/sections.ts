import {
  Bell,
  Bot,
  HardDrive,
  History,
  House,
  KeyRound,
  type LucideIcon,
  Mic,
  Network,
  PackageOpen,
  Palette,
  Plug,
  Rocket,
  Server,
  ServerCog,
  ShieldCheck,
  Sparkles,
} from 'lucide-react';

export interface SettingsSection {
  id: string;
  label: string;
  icon: LucideIcon;
  /** Only administrators see it. */
  adminOnly?: boolean;
  /** Not in the Settings menu: reached from this section's page (and search), which stays highlighted. */
  within?: string;
  /** The heading it sits under in the Settings menu. */
  group: SettingsGroup;
}

export type SettingsGroup = 'You' | 'Household' | 'AI' | 'Server' | 'Help';

/**
 * The menu by who it is for: your own settings first, then the household's, what AI does, and the
 * server itself. Pages only an administrator uses are left out for everyone else.
 */
export const SETTINGS_SECTIONS: SettingsSection[] = [
  { id: 'appearance', label: 'Appearance', icon: Palette, group: 'You' },
  { id: 'sign-in', label: 'Sign-in & passwords', icon: KeyRound, group: 'You' },
  { id: 'notifications', label: 'Notifications', icon: Bell, group: 'You' },
  { id: 'move-in', label: 'Move in', icon: PackageOpen, group: 'You' },
  { id: 'home-devices', label: 'Home devices', icon: House, adminOnly: true, group: 'Household' },
  { id: 'ai', label: 'AI', icon: Bot, group: 'AI' },
  { id: 'ai-providers', label: 'AI providers', icon: KeyRound, adminOnly: true, group: 'AI' },
  { id: 'integrations', label: 'Chat integrations', icon: Plug, group: 'AI' },
  { id: 'voice', label: 'Voice assistant', icon: Mic, group: 'AI' },
  { id: 'system', label: 'System', icon: ServerCog, adminOnly: true, group: 'Server' },
  { id: 'machines', label: 'Machines', icon: Server, adminOnly: true, group: 'Server' },
  { id: 'storage', label: 'Storage', icon: HardDrive, adminOnly: true, group: 'Server' },
  { id: 'backups', label: 'Backups', icon: ShieldCheck, group: 'Server' },
  { id: 'activity', label: 'Activity', icon: History, adminOnly: true, group: 'Server' },
  // One computer, from Machines (/settings/machine/<id>).
  { id: 'machine', label: 'Machine', icon: Server, adminOnly: true, within: 'machines', group: 'Server' },
  // System's Advanced part: every port each app uses.
  { id: 'ports', label: 'Ports', icon: Network, adminOnly: true, within: 'system', group: 'Server' },
  // Linked from System's Mu3Lab updates card and the user menu.
  { id: 'whats-new', label: "What's new", icon: Sparkles, adminOnly: true, within: 'system', group: 'Server' },
  // First-run help: in the menu until it is done, then from the user menu and search.
  { id: 'get-started', label: 'Get started', icon: Rocket, group: 'Help' },
];

export const settingsSectionsFor = (isAdmin: boolean) =>
  SETTINGS_SECTIONS.filter((section) => isAdmin || !section.adminOnly);
