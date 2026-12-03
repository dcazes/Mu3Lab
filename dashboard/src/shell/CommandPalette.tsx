import { Command } from 'cmdk';
import {
  ArrowUpRight,
  CalendarDays,
  Home,
  LayoutGrid,
  MessageSquare,
  Monitor,
  Moon,
  PackagePlus,
  Settings,
  Share2,
  Users,
  Sun,
} from 'lucide-react';
import { useEffect } from 'react';
import { AppIcon } from '../components/AppIcon';
import { navigate } from '../lib/router';
import { isAsleep, isInstalled, isListed, launchTarget } from '../lib/services';
import type { ThemePreference } from '../lib/theme';
import { useDashboard, useIsAdmin, useMachine } from '../state/dashboard';
import { MACHINE_ICONS } from '../features/machines/machineText';
import { useWakeApp } from '../features/machines/wake';
import { settingsSectionsFor } from '../features/settings/sections';

export function CommandPalette({
  open,
  setOpen,
  setTheme,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  setTheme: (theme: ThemePreference) => void;
}) {
  const isAdmin = useIsAdmin();
  const { data } = useDashboard();
  const { machines, current, select, many } = useMachine();
  const wakeApp = useWakeApp();
  useEffect(() => {
    const toggle = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() === 'k' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        setOpen(!open);
      }
      // Alt+1…9: the machines in the order the switcher lists them.
      const machine = many && event.altKey ? machines[Number(event.code.replace('Digit', '')) - 1] : undefined;
      if (machine) {
        event.preventDefault();
        void select(machine.id);
      }
    };
    window.addEventListener('keydown', toggle);
    return () => window.removeEventListener('keydown', toggle);
  }, [open, setOpen, many, machines, select]);

  const go = (path: string) => {
    setOpen(false);
    navigate(path);
  };
  const installed = data.services.services.filter((service) => isInstalled(service) && isListed(service));
  const launchable = installed
    .map((service) => ({ service, target: launchTarget(service) }))
    .filter((item) => item.target);

  return (
    <Command.Dialog
      open={open}
      onOpenChange={setOpen}
      label="Command menu"
      className="command"
      overlayClassName="command-overlay"
      contentClassName="command-content"
    >
      <Command.Input placeholder="Search apps, pages, and actions…" />
      <Command.List>
        <Command.Empty>No results.</Command.Empty>
        <Command.Group heading="Open app">
          {launchable.map(({ service, target }) => (
            <Command.Item
              key={`open-${service.id}`}
              value={`open ${service.name}`}
              onSelect={() => {
                setOpen(false);
                // Opening an app on another machine switches to it; an asleep one offers to wake it.
                if (many && service.machine && service.machine !== current.id) void select(service.machine);
                if (isAsleep(service)) void wakeApp(service);
                else window.open(target!.url, '_blank', 'noopener,noreferrer');
              }}
            >
              <AppIcon id={service.id} size="sm" />
              {service.name}
              {many && service.machine_name && <small className="command-machine">{service.machine_name}</small>}
              <ArrowUpRight className="command-trailing" />
            </Command.Item>
          ))}
        </Command.Group>
        {many && (
          <Command.Group heading="Machines">
            {machines.map((machine, index) => {
              const Icon = MACHINE_ICONS.find((item) => item.id === machine.icon)?.icon;
              return (
                <Command.Item
                  key={machine.id}
                  value={`switch to ${machine.name}`}
                  onSelect={() => {
                    setOpen(false);
                    void select(machine.id);
                  }}
                >
                  {Icon && <Icon />} Switch to {machine.name}
                  {index < 9 && <kbd className="command-trailing">Alt {index + 1}</kbd>}
                </Command.Item>
              );
            })}
          </Command.Group>
        )}
        <Command.Group heading="Go to">
          <Command.Item onSelect={() => go('/')}>
            <Home /> Home
          </Command.Item>
          <Command.Item onSelect={() => go('/apps')}>
            <LayoutGrid /> Apps
          </Command.Item>
          <Command.Item onSelect={() => go('/apps/discover')}>
            <PackagePlus /> Discover apps
          </Command.Item>
          <Command.Item onSelect={() => go('/chat')}>
            <MessageSquare /> Chat
          </Command.Item>
          <Command.Item onSelect={() => go('/calendar')}>
            <CalendarDays /> Calendar
          </Command.Item>
          <Command.Item
            value="people household members invite sharing outside file sharing tailscale"
            onSelect={() => go('/people')}
          >
            <Users /> People
          </Command.Item>
          <Command.Item value="share files with someone outside send" onSelect={() => go('/people/send')}>
            <Share2 /> Share files…
          </Command.Item>
          {settingsSectionsFor(isAdmin)
            .filter((section) => section.id !== 'machine')
            .map((section) => (
              <Command.Item
                key={section.id}
                value={`settings ${section.label}`}
                onSelect={() => go(`/settings/${section.id}`)}
              >
                <Settings /> Settings: {section.label}
              </Command.Item>
            ))}
        </Command.Group>
        <Command.Group heading="Manage app">
          {installed.map((service) => (
            <Command.Item
              key={`manage-${service.id}`}
              value={`manage ${service.name}`}
              onSelect={() => go(`/apps/${service.id}`)}
            >
              <AppIcon id={service.id} size="sm" />
              {service.name} settings and status
            </Command.Item>
          ))}
        </Command.Group>
        <Command.Group heading="Appearance">
          <Command.Item onSelect={() => (setTheme('light'), setOpen(false))}>
            <Sun /> Light theme
          </Command.Item>
          <Command.Item onSelect={() => (setTheme('dark'), setOpen(false))}>
            <Moon /> Dark theme
          </Command.Item>
          <Command.Item onSelect={() => (setTheme('system'), setOpen(false))}>
            <Monitor /> Match system theme
          </Command.Item>
        </Command.Group>
      </Command.List>
    </Command.Dialog>
  );
}
