import {
  ChevronsUpDown,
  GitBranch,
  LogOut,
  type LucideIcon,
  Monitor,
  Moon,
  Power,
  Rocket,
  Settings,
  Sparkles,
  Sun,
} from 'lucide-react';
import { useId, useRef, useState } from 'react';
import type { Mu3LabUpdate } from '../api';
import { navigate } from '../lib/router';
import type { ThemePreference } from '../lib/theme';
import { rovingKeys } from '../lib/roving';
import { eraseApiAnswers, useApi } from '../lib/useApi';
import { usePopover } from '../lib/usePopover';
import { useDashboard, useIsAdmin } from '../state/dashboard';

const REPOSITORY_URL = 'https://github.com/dcazes/Mu3Lab';
// Authentik's outpost ends the dashboard session and sends the person to its sign-out page.
const SIGN_OUT_URL = '/outpost.goauthentik.io/sign_out';

// What this device remembers goes first, so it is gone even if the sign-out page never loads. Never waits long.
const signOut = () => {
  const leave = () => window.location.assign(SIGN_OUT_URL);
  void Promise.race([eraseApiAnswers(), new Promise((resolve) => setTimeout(resolve, 1000))]).then(leave, leave);
};

const THEMES: { value: ThemePreference; label: string; icon: LucideIcon }[] = [
  { value: 'system', label: 'Match system', icon: Monitor },
  { value: 'light', label: 'Light', icon: Sun },
  { value: 'dark', label: 'Dark', icon: Moon },
];

interface Item {
  label: string;
  icon: LucideIcon;
  run: () => void;
  badge?: boolean;
  danger?: boolean;
}

/** The person's name opens everything about Mu3Lab itself: releases, the server's power and signing out. */
export function UserMenu({
  theme,
  setTheme,
  compact = false,
  settings = false,
}: {
  theme: ThemePreference;
  setTheme: (theme: ThemePreference) => void;
  compact?: boolean;
  /** On a phone, Settings opens from here instead of the tab bar. */
  settings?: boolean;
}) {
  const { data } = useDashboard();
  const admin = useIsAdmin();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = useId();
  // Only administrators can update, so only they are told an update is waiting.
  const update = useApi<Mu3LabUpdate>(admin ? '/api/v1/system/update' : null).data;
  const user = data.identity.display_name || data.identity.username || 'Account';
  usePopover(open, () => setOpen(false), root);
  const go = (path: string) => () => navigate(path);
  const external = (url: string) => () => window.open(url, '_blank', 'noopener,noreferrer');
  const groups: Item[][] = [
    settings ? [{ label: 'Settings', icon: Settings, run: go('/settings') }] : [],
    [
      { label: 'Get started', icon: Rocket, run: go('/settings/get-started') },
      ...(admin ? [{ label: 'What’s new', icon: Sparkles, run: go('/settings/whats-new') }] : []),
      { label: 'GitHub', icon: GitBranch, run: external(REPOSITORY_URL) },
    ],
    // Update, Restart and Turn off live on Settings > Updates & power; the dot says an update waits there.
    admin ? [{ label: 'Power', icon: Power, run: go('/settings/system'), badge: Boolean(update?.available) }] : [],
    [{ label: 'Log out', icon: LogOut, run: signOut, danger: true }],
  ].filter((items) => items.length);
  return (
    <div className={`user-menu${compact ? ' is-compact' : ''}`} ref={root}>
      <button
        ref={trigger}
        type="button"
        className="user-menu-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={id}
        aria-label={compact ? `${user} menu` : undefined}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="user-avatar" aria-hidden="true">
          {user.slice(0, 1).toUpperCase()}
        </span>
        {!compact && (
          <>
            <span className="sidebar-user-name">{user}</span>
            {update?.available && <span className="user-menu-dot" aria-label="Update available" />}
            <ChevronsUpDown className="user-menu-chevron" aria-hidden="true" />
          </>
        )}
      </button>
      {open && (
        <div
          className="menu-list user-menu-list"
          role="menu"
          id={id}
          aria-label={`${user} menu`}
          data-popover
          onKeyDown={rovingKeys}
        >
          {compact && (
            <p className="user-menu-name" role="presentation">
              {user}
            </p>
          )}
          {groups.map((items, index) => (
            <div key={index} className="user-menu-group" role="group">
              {items.map(({ label, icon: Icon, run, badge, danger }) => (
                <button
                  key={label}
                  type="button"
                  role="menuitem"
                  tabIndex={-1}
                  className={danger ? 'danger' : ''}
                  onClick={() => {
                    setOpen(false);
                    // Focus returns first, so a confirmation this opens can give it back.
                    trigger.current?.focus();
                    run();
                  }}
                >
                  <Icon />
                  {label}
                  {badge && <span className="user-menu-dot" aria-hidden="true" />}
                </button>
              ))}
            </div>
          ))}
          <div className="user-menu-theme" role="group" aria-label="Theme">
            {THEMES.map(({ value, label, icon: Icon }) => (
              <button
                key={value}
                type="button"
                role="menuitemradio"
                tabIndex={-1}
                aria-checked={theme === value}
                aria-label={label}
                title={label}
                onClick={() => setTheme(value)}
              >
                <Icon />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
