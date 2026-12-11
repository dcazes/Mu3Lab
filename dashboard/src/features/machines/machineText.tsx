import { Box, Cpu, Gamepad2, HardDrive, Laptop, type LucideIcon, Monitor, Server, Zap } from 'lucide-react';
import type { MachineView } from '../../api';
import { bytes } from '../../lib/format';
import type { Tone } from '../../lib/services';
import { driveFree } from '../../components/Viz';
import { SETTINGS_SECTIONS } from '../settings/sections';

/** The icons a machine can have: the eight the server accepts (`MachineIcon`). */
export const MACHINE_ICONS: { id: MachineView['icon']; label: string; icon: LucideIcon }[] = [
  { id: 'server', label: 'Server', icon: Server },
  { id: 'desktop', label: 'Desktop', icon: Monitor },
  { id: 'laptop', label: 'Laptop', icon: Laptop },
  { id: 'box', label: 'Box', icon: Box },
  { id: 'cpu', label: 'Processor', icon: Cpu },
  { id: 'drive', label: 'Drive', icon: HardDrive },
  { id: 'games', label: 'Games', icon: Gamepad2 },
  { id: 'power', label: 'Power', icon: Zap },
];

const ICON: Record<MachineView['icon'], LucideIcon> = {
  server: Server,
  desktop: Monitor,
  laptop: Laptop,
  box: Box,
  cpu: Cpu,
  drive: HardDrive,
  games: Gamepad2,
  power: Zap,
};

export function MachineGlyph({ icon }: { icon: MachineView['icon'] }) {
  const Glyph = ICON[icon] ?? Server;
  return <Glyph aria-hidden="true" />;
}

export const STATE: Record<MachineView['state'], { label: string; tone: Tone }> = {
  on: { label: 'On', tone: 'green' },
  asleep: { label: 'Asleep', tone: 'gray' },
  waking: { label: 'Waking up', tone: 'blue' },
  going_to_sleep: { label: 'Going to sleep', tone: 'gray' },
  offline: { label: 'Not answering', tone: 'amber' },
  joining: { label: 'Joining', tone: 'blue' },
  updating: { label: 'Updating', tone: 'blue' },
  leaving: { label: 'Leaving', tone: 'blue' },
};

const MIN_DRIVE = 2 * 1024 ** 3;

export interface MachineDrive {
  mount: string;
  name: string;
  total: number;
  used: number;
  /** What people can still use, as the machine measured it. */
  free: number;
}

/** A machine that should be answering and isn't (asleep and joining are expected, so they don't count). */
export const notAnswering = (machine: { state: string }) => machine.state === 'offline';

/** "14:05", or "9 Dec 2026, 14:05" when it was not today. */
export function whenText(at: Date) {
  const today = at.toDateString() === new Date().toDateString();
  return `${today ? '' : `${at.toLocaleDateString([], { dateStyle: 'medium' })}, `}${at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
}

/** "Last seen 14:05": when a machine that isn't on last reported. */
export function lastSeenText(machine: { last_seen?: string | null; state_since?: string }) {
  const at = new Date(machine.last_seen || machine.state_since || '');
  if (Number.isNaN(at.getTime())) return 'Last seen a while ago';
  return `Last seen ${whenText(at)}`;
}

/** A drive the person named "Storage" is not the Storage page: any name that is a Settings section gets "drive" added. */
const driveName = (name: string) =>
  SETTINGS_SECTIONS.some((section) => section.label.toLowerCase() === name.toLowerCase()) ? `${name} drive` : name;

/** "Dak ROG Strix G10DK G10DK" shows as "Dak ROG Strix G10DK": a name's repeated last word is dropped (display only). */
export function displayName(name: string) {
  const words = name.trim().split(/\s+/);
  return words.length > 1 && words[words.length - 1] === words[words.length - 2] ? words.slice(0, -1).join(' ') : name;
}

/** "Intel(R) Core(TM) i5-8400 CPU @ 2.80GHz" shows as "Intel Core i5-8400 · 6 cores". */
export function cpuName(model: string, cores = 0) {
  const name = model
    .replace(/\((R|TM)\)/gi, '')
    .replace(/@\s*[\d.]+\s*GHz/i, '')
    .replace(/\b(\d+-Core )?Processor\b/gi, '')
    .replace(/\bCPU\b/g, '')
    .replace(/\s+/g, ' ')
    .trim();
  return name && cores ? `${name} · ${cores} cores` : name;
}

/** The machine's real drives as it reported them: the small system partitions (/boot/efi) are left out. */
export function drivesOf(machine: { facts?: MachineView['facts'] }): MachineDrive[] {
  return (machine.facts?.drives ?? [])
    .map((drive) => {
      const mount = String(drive.mount ?? '');
      const folder = (mount.split('/').filter(Boolean).pop() ?? '').replace(/[_-]+/g, ' ');
      const total = Number(drive.total ?? 0);
      const used = Number(drive.used ?? 0);
      return {
        mount,
        name: drive.main
          ? 'Main drive'
          : driveName(String(drive.name ?? '') || folder.charAt(0).toUpperCase() + folder.slice(1) || 'Drive'),
        total,
        used,
        free: driveFree({
          total,
          used,
          free: drive.free as number | undefined,
          free_bytes: drive.free_bytes as number | undefined,
        }),
      };
    })
    .filter((drive) => drive.total >= MIN_DRIVE);
}

/** Space left on the machine's drives, summed: only for choosing where something fits, never shown as one figure. */
export const freeBytes = (machine: MachineView) => drivesOf(machine).reduce((sum, drive) => sum + drive.free, 0);

/** "Ryzen 9 · 64 GB · RTX 4090 24 GB · 110 GB free of 500 GB · 235 GB free of 566 GB": what the machine reported, left out when it didn't. */
export function factsLine(machine: MachineView, { noGpuText = '', withDrives = true } = {}) {
  const { facts } = machine;
  const gpu =
    facts.gpu_kind !== 'cpu' && facts.gpu_name
      ? `${facts.gpu_name}${facts.gpu_memory_bytes ? ` ${bytes(facts.gpu_memory_bytes)}` : ''}`
      : noGpuText;
  const drives = (withDrives ? drivesOf(machine) : []).map(
    (drive) => `${bytes(drive.free)} free of ${bytes(drive.total)}`,
  );
  return [
    facts.cpu_model && cpuName(facts.cpu_model),
    facts.memory_bytes ? bytes(facts.memory_bytes) : '',
    gpu,
    ...drives,
  ]
    .filter(Boolean)
    .join(' · ');
}

/** Why a machine can't be set to sleep, as a sentence, or '' when it can. Mirrors the server's refusal. */
export function sleepReason(machine: MachineView, home: MachineView | undefined) {
  if (machine.facts.wol !== 'enabled')
    return `${displayName(machine.name)} can't be woken over the network, so it can only be always on.`;
  if (!machine.lan_cidr || machine.lan_cidr !== home?.lan_cidr)
    return `${displayName(machine.name)} isn't on the same home network as the home machine, so it can only be always on.`;
  return '';
}

// Step-by-step help in the user guide (docs/user-guide.md, section 9).
const GUIDE = 'https://github.com/dcazes/Mu3Lab/blob/main/docs/user-guide.md';
export const WAKE_GUIDE = `${GUIDE}#let-mu3lab-wake-a-computer`;
export const ADD_MACHINE_GUIDE = `${GUIDE}#add-a-second-computer-to-run-apps`;
