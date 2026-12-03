import { Box, Cpu, Gamepad2, HardDrive, Laptop, type LucideIcon, Monitor, Server, Zap } from 'lucide-react';
import type { MachineView } from '../../api';
import { bytes } from '../../lib/format';
import type { Tone } from '../../lib/services';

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

/** Space left on the machine's drives, as it last reported them. */
export const freeBytes = (machine: MachineView) =>
  (machine.facts.drives ?? []).reduce(
    (sum, drive) => sum + Math.max(0, Number(drive.total ?? 0) - Number(drive.used ?? 0)),
    0,
  );

/** "Ryzen 9 · 64 GB · RTX 4090 24 GB · 1.2 TB free": what the machine reported, left out when it didn't. */
export function factsLine(machine: MachineView, { noGpuText = '' } = {}) {
  const { facts } = machine;
  const gpu =
    facts.gpu_kind !== 'cpu' && facts.gpu_name
      ? `${facts.gpu_name}${facts.gpu_memory_bytes ? ` ${bytes(facts.gpu_memory_bytes)}` : ''}`
      : noGpuText;
  const free = freeBytes(machine);
  return [facts.cpu_model, facts.memory_bytes ? bytes(facts.memory_bytes) : '', gpu, free ? `${bytes(free)} free` : '']
    .filter(Boolean)
    .join(' · ');
}

/** Why a machine can't be set to sleep, as a sentence, or '' when it can. Mirrors the server's refusal. */
export function sleepReason(machine: MachineView, home: MachineView | undefined) {
  if (machine.facts.wol !== 'enabled')
    return `${machine.name} can't be woken over the network, so it can only be always on.`;
  if (!machine.lan_cidr || machine.lan_cidr !== home?.lan_cidr)
    return `${machine.name} isn't on the same home network as the home machine, so it can only be always on.`;
  return '';
}
