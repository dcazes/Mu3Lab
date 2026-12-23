/**
 * Mu3Lab's named themes. Each sets the accent colour, how round corners are, how close together
 * things sit, and how the Home board looks behind its widgets (a board can still choose its own).
 * The person can change any part of it afterwards in Settings > Appearance.
 */

export type Roundness = 'sharp' | 'soft' | 'round';
export type Density = 'compact' | 'comfortable' | 'spacious';
export type TextSize = 'small' | 'default' | 'large';
export type Tile = 'filled' | 'outlined' | 'frosted';
/** The gradients a board can sit on (board.css draws each, in light and dark). */
export const GRADIENTS = ['aurora', 'dusk', 'ocean', 'forest', 'ember', 'slate', 'dawn', 'night'] as const;
export type Gradient = (typeof GRADIENTS)[number];

export interface Theme {
  id: string;
  name: string;
  description: string;
  accent: string;
  roundness: Roundness;
  density: Density;
  tile: Tile;
  /** Behind the Home board: nothing, or one of the gradients. */
  backdrop: Gradient | null;
}

export const THEMES: Theme[] = [
  {
    id: 'mu3lab',
    name: 'Mu3Lab',
    description: 'Calm indigo on plain cards.',
    accent: '#5e6ad2',
    roundness: 'soft',
    density: 'comfortable',
    tile: 'filled',
    backdrop: null,
  },
  {
    id: 'forest',
    name: 'Forest',
    description: 'Deep green over a soft forest wash.',
    accent: '#2f8a57',
    roundness: 'soft',
    density: 'comfortable',
    tile: 'filled',
    backdrop: 'forest',
  },
  {
    id: 'ocean',
    name: 'Ocean',
    description: 'Blue, round, and frosted glass cards.',
    accent: '#1d78c1',
    roundness: 'round',
    density: 'comfortable',
    tile: 'frosted',
    backdrop: 'ocean',
  },
  {
    id: 'sunset',
    name: 'Sunset',
    description: 'Warm orange over an evening glow.',
    accent: '#d0612a',
    roundness: 'round',
    density: 'comfortable',
    tile: 'frosted',
    backdrop: 'ember',
  },
  {
    id: 'rose',
    name: 'Rose',
    description: 'Pink, airy and rounded.',
    accent: '#c2477a',
    roundness: 'round',
    density: 'spacious',
    tile: 'filled',
    backdrop: 'dawn',
  },
  {
    id: 'midnight',
    name: 'Midnight',
    description: 'Violet glass over a night sky.',
    accent: '#7b6cf0',
    roundness: 'soft',
    density: 'comfortable',
    tile: 'frosted',
    backdrop: 'night',
  },
  {
    id: 'graphite',
    name: 'Graphite',
    description: 'Grey, square and compact: the most on screen.',
    accent: '#59606e',
    roundness: 'sharp',
    density: 'compact',
    tile: 'outlined',
    backdrop: null,
  },
];

export const themeOf = (id: string) => THEMES.find((theme) => theme.id === id) ?? THEMES[0];

/** Accent colours offered beside a custom one. */
export const ACCENTS = [
  '#5e6ad2',
  '#1d78c1',
  '#0e8f8a',
  '#2f8a57',
  '#b7791f',
  '#d0612a',
  '#d33f2c',
  '#c2477a',
  '#7b6cf0',
  '#59606e',
];

export const ROUNDNESS: Record<Roundness, number> = { sharp: 0.4, soft: 1, round: 1.35 };
export const TEXT_SCALE: Record<TextSize, number> = { small: 0.93, default: 1, large: 1.12 };
/** The Home board's spacing: the gap between widgets, a row's height and a widget's padding (px). */
export const DENSITY: Record<Density, { gap: number; row: number; pad: number }> = {
  compact: { gap: 10, row: 52, pad: 11 },
  comfortable: { gap: 16, row: 60, pad: 14 },
  spacious: { gap: 22, row: 68, pad: 18 },
};

// --- Colour arithmetic, so any accent stays readable -----------------------------------

type Rgb = [number, number, number];

export const hexToRgb = (hex: string): Rgb => {
  const value = Number.parseInt(hex.slice(1), 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
};

const toHex = ([r, g, b]: Rgb) =>
  `#${[r, g, b]
    .map((part) =>
      Math.round(Math.min(255, Math.max(0, part)))
        .toString(16)
        .padStart(2, '0'),
    )
    .join('')}`;

const channel = (value: number) => {
  const c = value / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
};

const luminance = ([r, g, b]: Rgb) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);

export function contrast(a: string, b: string) {
  const [x, y] = [luminance(hexToRgb(a)), luminance(hexToRgb(b))];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** `hex` mixed with `toward` by `amount` (0 to 1). */
export const mix = (hex: string, toward: string, amount: number) => {
  const [a, b] = [hexToRgb(hex), hexToRgb(toward)];
  return toHex(a.map((part, index) => part + (b[index] - part) * amount) as Rgb);
};

/** The nearest shade of `hex` (darker on light, lighter on dark) that reads at `ratio` on `background`. */
export function readable(hex: string, background: string, ratio = 4.5) {
  const toward = luminance(hexToRgb(background)) > 0.5 ? '#000000' : '#ffffff';
  for (let step = 0; step <= 20; step += 1) {
    const shade = mix(hex, toward, step / 20);
    if (contrast(shade, background) >= ratio) return shade;
  }
  return toward;
}

/** The page and its cards, faintly tinted with the accent so a theme colours the whole page. */
export function surfaceTokens(accent: string, dark: boolean) {
  return dark
    ? {
        '--bg': mix('#101219', accent, 0.04),
        '--surface': mix('#191c25', accent, 0.04),
        '--surface-2': mix('#22252f', accent, 0.04),
        '--surface-hover': mix('#282c38', accent, 0.05),
      }
    : {
        '--bg': mix('#f4f5f9', accent, 0.05),
        '--surface': '#ffffff',
        '--surface-2': mix('#f7f8fb', accent, 0.03),
        '--surface-hover': mix('#ebedf4', accent, 0.06),
      };
}

/** Every accent token for one accent colour, on a light or a dark page. */
export function accentTokens(accent: string, dark: boolean) {
  // The hardest surface accent text sits on: the page in light, a card's inner tint in dark.
  const surface = surfaceTokens(accent, dark)[dark ? '--surface-2' : '--bg'];
  const strength = dark ? 0.2 : 0.13;
  // A button's own colour: as chosen, nudged until white (or near-black) text on it reads.
  let fill = dark ? mix(accent, '#ffffff', 0.08) : accent;
  let onAccent = contrast('#ffffff', fill) >= 4.5 ? '#ffffff' : '#111216';
  if (contrast(onAccent, fill) < 4.5) {
    fill = readable(fill, '#ffffff');
    onAccent = '#ffffff';
  }
  const [r, g, b] = hexToRgb(fill);
  return {
    '--accent': fill,
    '--accent-hover': dark ? mix(fill, '#ffffff', 0.12) : mix(fill, '#000000', 0.1),
    '--accent-soft': `rgba(${r}, ${g}, ${b}, ${strength})`,
    '--accent-text': readable(dark ? mix(accent, '#ffffff', 0.35) : accent, mix(surface, fill, strength)),
    '--on-accent': onAccent,
  };
}
