import { useEffect, useSyncExternalStore } from 'react';
import type { Appearance as SavedAppearance } from '../api';
import { api, putJsonApi } from '../api/client';
import {
  accentTokens,
  surfaceTokens,
  DENSITY,
  type Density,
  ROUNDNESS,
  type Roundness,
  TEXT_SCALE,
  themeOf,
  type Theme,
  type Tile,
} from './themes';

/** The person's look, every part set (the API leaves defaults out). */
export type Appearance = Required<SavedAppearance>;
export type ThemePreference = Appearance['mode'];
/** How the Apps page draws its sections: each in a frame, or open on the page. */
export type SectionStyle = 'framed' | 'open';
/** Whether every Apps section takes a full row (the default), or small ones share a row. */
export type SectionWidth = 'full' | 'compact';

/**
 * How Mu3Lab looks: kept with the person on the server (Settings > Appearance), so every device they
 * sign in on looks the same. A device can keep its own instead ("Only on this device"). The last one
 * seen is kept on the device too, so a page opens in the right colours before the server answers.
 */
const CACHE_KEY = 'mu3lab.appearance';
const DEVICE_KEY = 'mu3lab.appearance.device';
// Before 2026-11-27 only light or dark was chosen, on each device.
const OLD_THEME_KEY = 'mu3lab.theme';
const SECTIONS_KEY = 'mu3lab.sections';
const WIDTH_KEY = 'mu3lab.sectionWidth';
const media = () => window.matchMedia?.('(prefers-color-scheme: dark)');

export const DEFAULT_APPEARANCE: Appearance = {
  mode: 'system',
  theme: 'mu3lab',
  accent: '',
  roundness: 'theme',
  density: 'theme',
  text: 'default',
  icons: 'tiles',
  cards: 'theme',
  see_through: 0,
};

function read(key: string) {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    /* Private browsing: the choice lasts for this session only. */
  }
}

function parsed(text: string | null): Appearance | null {
  if (!text) return null;
  try {
    const value = JSON.parse(text) as Partial<Appearance>;
    return { ...DEFAULT_APPEARANCE, ...value };
  } catch {
    return null;
  }
}

function firstSeen(): Appearance {
  const cached = parsed(read(CACHE_KEY));
  if (cached) return cached;
  const old = read(OLD_THEME_KEY);
  return { ...DEFAULT_APPEARANCE, mode: old === 'light' || old === 'dark' ? old : 'system' };
}

export function storedSectionStyle(): SectionStyle {
  return read(SECTIONS_KEY) === 'open' ? 'open' : 'framed';
}

export function storedSectionWidth(): SectionWidth {
  return read(WIDTH_KEY) === 'compact' ? 'compact' : 'full';
}

/** What the person's choices come to, with "theme" filled in from their theme. */
export interface Resolved {
  theme: Theme;
  dark: boolean;
  accent: string;
  roundness: Roundness;
  density: Density;
  spacing: (typeof DENSITY)[Density];
  /** How cards are drawn on every page: the theme's way unless the person chose one. */
  tile: Tile;
  /** How much of the backdrop shows through cards, in percent. */
  seeThrough: number;
}

export function resolve(value: Appearance): Resolved {
  const theme = themeOf(value.theme);
  const dark = value.mode === 'dark' || (value.mode === 'system' && Boolean(media()?.matches));
  const density = value.density === 'theme' ? theme.density : value.density;
  return {
    theme,
    dark,
    accent: /^#[0-9a-f]{6}$/i.test(value.accent) ? value.accent : theme.accent,
    roundness: value.roundness === 'theme' ? theme.roundness : value.roundness,
    density,
    spacing: DENSITY[density],
    tile: value.cards === 'theme' || !value.cards ? theme.tile : value.cards,
    seeThrough: value.see_through ?? 0,
  };
}

export function applyAppearance(value: Appearance) {
  const root = document.documentElement;
  const look = resolve(value);
  root.dataset.theme = look.dark ? 'dark' : 'light';
  root.dataset.density = look.density;
  root.dataset.tile = look.tile;
  // The theme's backdrop sits behind every page (Home draws its board's own).
  if (look.theme.backdrop) root.dataset.backdrop = look.theme.backdrop;
  else delete root.dataset.backdrop;
  root.style.setProperty('--see-through', `${look.seeThrough}%`);
  root.dataset.icons = value.icons ?? 'tiles';
  const surfaces = surfaceTokens(look.accent, look.dark);
  for (const [name, token] of Object.entries({ ...surfaces, ...accentTokens(look.accent, look.dark) }))
    root.style.setProperty(name, token);
  root.style.setProperty('--round', String(ROUNDNESS[look.roundness]));
  root.style.setProperty('--text-scale', String(TEXT_SCALE[value.text] ?? 1));
  root.style.setProperty('--board-gap', `${look.spacing.gap}px`);
  root.style.setProperty('--widget-pad', `${look.spacing.pad}px`);
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', surfaces['--bg']);
}

/** Kept for the first paint (main.tsx): the look last seen on this device. */
export function applyStoredAppearance() {
  applyAppearance(parsed(read(DEVICE_KEY)) ?? firstSeen());
  applySectionStyle(storedSectionStyle());
}

export function applySectionStyle(style: SectionStyle) {
  document.documentElement.dataset.sections = style;
}

// One copy of each choice for the whole page, so the sidebar, the command palette and
// Settings > Appearance always agree.
let saved = firstSeen();
let device = parsed(read(DEVICE_KEY));
let loaded = false;
let sections = storedSectionStyle();
let width = storedSectionWidth();
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};
const changed = () => {
  applyAppearance(device ?? saved);
  listeners.forEach((listener) => listener());
};

let sending: ReturnType<typeof setTimeout> | null = null;
function send() {
  // A slider sends many changes in a row: only the last one is saved.
  if (sending) clearTimeout(sending);
  sending = setTimeout(() => {
    sending = null;
    putJsonApi<Appearance>('/api/v1/me/appearance', saved).catch(() => undefined);
  }, 400);
}

/** The person's saved look, read once a page has a signed-in person. */
export function loadAppearance() {
  if (loaded) return;
  loaded = true;
  api<Appearance>('/api/v1/me/appearance')
    .then((value) => {
      saved = { ...DEFAULT_APPEARANCE, ...value };
      write(CACHE_KEY, JSON.stringify(saved));
      changed();
    })
    .catch(() => undefined);
}

/** Change part of the look: the person's (every device), or this device's when it keeps its own. */
export function setAppearance(patch: Partial<Appearance>) {
  if (device) {
    device = { ...device, ...patch };
    write(DEVICE_KEY, JSON.stringify(device));
  } else {
    saved = { ...saved, ...patch };
    write(CACHE_KEY, JSON.stringify(saved));
    send();
  }
  changed();
}

/** This device keeps a look of its own (starting from the person's), or goes back to the person's. */
export function setDeviceOnly(on: boolean) {
  device = on ? { ...saved } : null;
  write(DEVICE_KEY, device ? JSON.stringify(device) : null);
  changed();
}

const current = () => device ?? saved;

export function useAppearance() {
  const value = useSyncExternalStore(subscribe, current);
  const deviceOnly = useSyncExternalStore(subscribe, () => device !== null);
  useEffect(() => {
    if (value.mode !== 'system') return;
    const query = media();
    const follow = () => changed();
    query?.addEventListener('change', follow);
    return () => query?.removeEventListener('change', follow);
  }, [value.mode]);
  return { appearance: value, resolved: resolve(value), deviceOnly, setAppearance, setDeviceOnly };
}

/** Light, dark or the device's: the part of the look the sidebar and command palette change. */
export function useTheme() {
  const { appearance } = useAppearance();
  return { preference: appearance.mode, setPreference: (mode: ThemePreference) => setAppearance({ mode }) };
}

function setSectionStyle(style: SectionStyle) {
  sections = style;
  write(SECTIONS_KEY, style === 'framed' ? null : style);
  applySectionStyle(style);
  listeners.forEach((listener) => listener());
}

function setSectionWidth(value: SectionWidth) {
  width = value;
  write(WIDTH_KEY, value === 'full' ? null : value);
  listeners.forEach((listener) => listener());
}

export function useSectionStyle() {
  const style = useSyncExternalStore(subscribe, () => sections);
  return { style, setStyle: setSectionStyle };
}

export function useSectionWidth() {
  const value = useSyncExternalStore(subscribe, () => width);
  return { width: value, setWidth: setSectionWidth };
}
