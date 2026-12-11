import {
  Bell,
  Workflow,
  Bot,
  Cloud,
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
import type { Tone } from '../../lib/services';
import type { DashboardData } from '../../state/dashboard';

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
  { id: 'automations', label: 'Automations', icon: Workflow, group: 'You' },
  { id: 'move-in', label: 'Move in', icon: PackageOpen, group: 'You' },
  { id: 'home-devices', label: 'Home devices', icon: House, adminOnly: true, group: 'Household' },
  { id: 'ai', label: 'Chat and models', icon: Bot, group: 'AI' },
  { id: 'ai-providers', label: 'AI providers', icon: Cloud, adminOnly: true, group: 'AI' },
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

/**
 * A short state beside a menu row, from what the dashboard already knows: only where there is
 * something to know at a glance (the Tone Rule: amber needs you, grey is information).
 */
export function menuState(id: string, data: DashboardData): { tone: Tone; text: string } | null {
  const machines = data.machines ?? [];
  const service = (name: string) => data.services.services.find((item) => item.id === name);
  const unavailable = data.services.services.filter((item) => item.identity?.state === 'degraded').length;
  if (id === 'backups' && data.backup_attention?.length) return { tone: 'amber', text: 'Needs you' };
  if (id === 'storage' && data.storage_attention?.length) return { tone: 'amber', text: 'Needs you' };
  if (id === 'machines' && machines.length > 1) {
    const on = machines.filter((machine) => machine.state === 'on').length;
    return { tone: on < machines.length ? 'gray' : 'green', text: `${on} of ${machines.length} on` };
  }
  if (id === 'sign-in' && unavailable) return { tone: 'amber', text: `${unavailable} unavailable` };
  if (id === 'voice' && service('livekit')?.display_state === 'stopped') return { tone: 'gray', text: 'Stopped' };
  return null;
}
