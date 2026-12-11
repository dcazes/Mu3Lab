import { Check } from 'lucide-react';
import { type ReactNode, useState } from 'react';
import { Card, PageHeader } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { Summary } from '../../components/Viz';
import { rovingKeys } from '../../lib/roving';
import { type Appearance, useAppearance } from '../../lib/theme';
import { toastUndo } from '../../lib/undo';
import { ACCENTS, DENSITY as SPACING, ROUNDNESS as ROUND, THEMES, type Theme } from '../../lib/themes';

const MODES: [Appearance['mode'], string][] = [
  ['system', 'Match device'],
  ['light', 'Light'],
  ['dark', 'Dark'],
];
const ROUNDNESS: [Appearance['roundness'], string][] = [
  ['theme', 'Theme'],
  ['sharp', 'Sharp'],
  ['soft', 'Soft'],
  ['round', 'Round'],
];
const DENSITY: [Appearance['density'], string][] = [
  ['theme', 'Theme'],
  ['compact', 'Compact'],
  ['comfortable', 'Comfortable'],
  ['spacious', 'Spacious'],
];
const TEXT: [Appearance['text'], string][] = [
  ['small', 'Small'],
  ['default', 'Default'],
  ['large', 'Large'],
];
const CARDS: [Appearance['cards'], string][] = [
  ['theme', 'Theme'],
  ['filled', 'Filled'],
  ['outlined', 'Outlined'],
  ['frosted', 'Frosted'],
];
const ICONS: [Appearance['icons'], string][] = [
  ['tiles', 'Tiles'],
  ['plain', 'Plain'],
  ['mono', 'Mono'],
];

/** Plain names for the offered accent colours, so a screen reader says "Teal" and not "#0e8f8a". */
const ACCENT_NAMES: Record<string, string> = {
  '#5e6ad2': 'Indigo',
  '#1d78c1': 'Blue',
  '#0e8f8a': 'Teal',
  '#2f8a57': 'Green',
  '#b7791f': 'Amber',
  '#d0612a': 'Orange',
  '#d33f2c': 'Red',
  '#c2477a': 'Pink',
  '#7b6cf0': 'Violet',
  '#59606e': 'Grey',
};

/** A tiny Home board drawn the way the theme draws it: its backdrop, corners, spacing, cards and accent. */
function ThemeSample({ theme, accent = theme.accent }: { theme: Theme; accent?: string }) {
  return (
    <span
      className={`theme-sample${theme.backdrop ? '' : ' is-plain'}`}
      data-tile={theme.tile}
      style={
        {
          '--sample-accent': accent,
          '--sample-radius': `${Math.round(8 * ROUND[theme.roundness])}px`,
          '--sample-gap': `${Math.round(SPACING[theme.density].gap / 2)}px`,
        } as React.CSSProperties
      }
      aria-hidden
    >
      {theme.backdrop && <u className={`is-${theme.backdrop}`} />}
      <i />
      <i />
      <i />
      <b />
    </span>
  );
}

function Choices<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (value: T) => void;
}) {
  return (
    <Segmented
      label={label}
      value={value}
      options={options.map(([option, text]) => ({ value: option, label: text }))}
      onChange={onChange}
    />
  );
}

/**
 * What the choices look like, kept in view while they are made: a small board on the theme's
 * backdrop, drawn with the real accent, corners, text size and card style, so each tap shows at once.
 */
function LivePreview() {
  const { resolved } = useAppearance();
  const backdrop = resolved.theme.backdrop;
  const now = new Date();
  return (
    <div
      className="look-preview"
      data-tile={resolved.tile}
      style={{ '--see-through': `${resolved.seeThrough}%` } as React.CSSProperties}
      aria-label="Preview of how Mu3Lab looks"
      role="img"
    >
      <div className={`look-preview-backdrop${backdrop ? ` is-${backdrop}` : ''}`} />
      <div className="look-preview-card">
        <small>Clock</small>
        <b>{now.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</b>
        <span>{now.toLocaleDateString([], { weekday: 'long' })}</span>
      </div>
      <div className="look-preview-card">
        <small>Weather</small>
        <b>4°</b>
        <span>Cloudy</span>
      </div>
      <div className="look-preview-card">
        <small>Apps</small>
        <span className="look-preview-apps">
          <i />
          <i />
          <i />
        </span>
        <span className="btn btn-primary btn-sm">Open</span>
      </div>
    </div>
  );
}

/** One line of the Fine-tune card: what it changes, then its control. */
function TuneRow({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <div className="row tune-row">
      <span className="row-text">
        <b>{label}</b>
        {hint && <small>{hint}</small>}
      </span>
      {children}
    </div>
  );
}

/**
 * Settings > Appearance: how Mu3Lab looks for you, on every device you sign in on (or only this one).
 * A named theme sets the colour, corners, spacing and the Home board's backdrop together; anything
 * changed below is kept on top of it. Each Home board can still choose its own backdrop (Edit, Look).
 */
export function AppearanceSettings() {
  const { appearance, resolved, deviceOnly, setAppearance: save, setDeviceOnly } = useAppearance();
  // Every choice here applies at once, so each says so, with Undo back to what it was.
  const setAppearance: typeof save = (patch) => {
    const before = Object.fromEntries(Object.keys(patch).map((key) => [key, appearance[key as keyof Appearance]]));
    save(patch);
    toastUndo('Saved', () => save(before), 'appearance-saved');
  };
  // Where the see-through slider started, so letting go offers Undo back to it.
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const settle = () => {
    if (dragFrom === null) return;
    const from = dragFrom;
    setDragFrom(null);
    if (from !== appearance.see_through) toastUndo('Saved', () => save({ see_through: from }), 'appearance-saved');
  };
  const accentName = appearance.accent ? (ACCENT_NAMES[appearance.accent.toLowerCase()] ?? 'Custom') : 'The theme’s';
  return (
    <>
      <PageHeader
        title="Appearance"
        description="How Mu3Lab looks for you. It follows you to every device you sign in on, unless this one keeps its own."
        help={
          <>
            <p>
              A theme sets colour, corners, spacing and the Home board's backdrop together. Anything you change after
              picking one is kept on top of it.
            </p>
            <p>
              Changes apply as you click and follow you to every device you sign in on, unless you choose This device.
              The preview above is how it looks now.
            </p>
          </>
        }
      />
      <Summary tone="gray">
        {resolved.theme.name} theme, {resolved.dark ? 'dark' : 'light'} mode, {accentName.toLowerCase()} accent,{' '}
        {deviceOnly ? 'kept on this device only.' : 'on every device you sign in on.'}
      </Summary>
      <div className="look-preview-pin">
        <LivePreview />
      </div>
      <div className="appearance-scope">
        <Choices
          label="Apply changes to"
          value={deviceOnly ? 'device' : 'everywhere'}
          options={[
            ['everywhere', 'Everywhere'],
            ['device', 'This device'],
          ]}
          onChange={(scope) => {
            setDeviceOnly(scope === 'device');
            toastUndo('Saved', () => setDeviceOnly(scope !== 'device'), 'appearance-saved');
          }}
        />
        <small className="muted">
          {deviceOnly
            ? 'Changes below apply to this device alone; your other devices keep your usual look.'
            : 'Changes below follow you to every device you sign in on.'}
        </small>
      </div>
      <Card title="Theme" description="Colour, corners, spacing and the Home board's backdrop, chosen together.">
        <div className="theme-choices" role="radiogroup" aria-label="Theme" onKeyDown={rovingKeys}>
          {THEMES.map((theme) => {
            const chosen = resolved.theme.id === theme.id;
            return (
              <button
                key={theme.id}
                type="button"
                role="radio"
                aria-checked={chosen}
                tabIndex={chosen ? 0 : -1}
                className="theme-choice"
                // A new theme brings its own colour, corners and spacing; text size stays.
                onClick={() =>
                  !chosen && setAppearance({ theme: theme.id, accent: '', roundness: 'theme', density: 'theme' })
                }
              >
                <ThemeSample theme={theme} />
                <strong>
                  {theme.name}
                  {chosen && <Check className="theme-check" aria-hidden="true" />}
                </strong>
                <small>{theme.description}</small>
              </button>
            );
          })}
        </div>
      </Card>
      {/* The finer choices, one line each, on top of the theme. */}
      <Card title="Fine-tune" flush>
        <div className="rows">
          <TuneRow label="Light or dark">
            <Choices
              label="Light or dark"
              value={appearance.mode}
              options={MODES}
              onChange={(mode) => setAppearance({ mode })}
            />
          </TuneRow>
          <TuneRow label="Accent colour" hint="Buttons, links and what is selected. Text on it is kept readable.">
            <div className="accent-choices" role="radiogroup" aria-label="Accent colour" onKeyDown={rovingKeys}>
              <button
                type="button"
                role="radio"
                aria-checked={!appearance.accent}
                tabIndex={!appearance.accent || !ACCENTS.includes(appearance.accent) ? 0 : -1}
                className="accent-choice is-theme"
                title={`The theme's (${resolved.theme.name})`}
                style={{ background: resolved.theme.accent }}
                onClick={() => setAppearance({ accent: '' })}
              >
                <span className="sr-only">The theme's colour</span>
              </button>
              {ACCENTS.map((accent) => (
                <button
                  key={accent}
                  type="button"
                  role="radio"
                  aria-checked={appearance.accent === accent}
                  tabIndex={appearance.accent === accent ? 0 : -1}
                  aria-label={ACCENT_NAMES[accent] ?? accent}
                  title={ACCENT_NAMES[accent]}
                  className="accent-choice"
                  style={{ background: accent }}
                  onClick={() => setAppearance({ accent })}
                />
              ))}
              <label className="accent-custom" title="Any colour">
                <input
                  type="color"
                  aria-label="Any colour"
                  value={resolved.accent}
                  onChange={(event) => setAppearance({ accent: event.target.value })}
                />
              </label>
            </div>
          </TuneRow>
          <TuneRow label="Corners">
            <Choices
              label="Corners"
              value={appearance.roundness}
              options={ROUNDNESS}
              onChange={(roundness) => setAppearance({ roundness })}
            />
          </TuneRow>
          <TuneRow label="Spacing" hint="How close together the Home board's widgets sit.">
            <Choices
              label="Spacing"
              value={appearance.density}
              options={DENSITY}
              onChange={(density) => setAppearance({ density })}
            />
          </TuneRow>
          <TuneRow label="Text size">
            <Choices
              label="Text size"
              value={appearance.text}
              options={TEXT}
              onChange={(text) => setAppearance({ text })}
            />
          </TuneRow>
          <TuneRow
            label="Cards"
            hint={
              resolved.theme.backdrop
                ? 'How boxes sit on the theme’s backdrop, on every page.'
                : 'How boxes sit on the page. Frosted shows best on a theme with a backdrop.'
            }
          >
            <Choices
              label="Cards"
              value={appearance.cards}
              options={CARDS}
              onChange={(cards) => setAppearance({ cards })}
            />
          </TuneRow>
          <TuneRow label="See-through" hint="How much of the backdrop shows through cards.">
            <span className="see-through">
              <input
                type="range"
                min={0}
                max={60}
                step={5}
                aria-label="See-through"
                value={appearance.see_through}
                // Shown while dragging; saved (with Undo) when let go.
                onChange={(event) => save({ see_through: Number(event.target.value) })}
                onPointerDown={() => setDragFrom(appearance.see_through)}
                onKeyDown={() => setDragFrom((from) => from ?? appearance.see_through)}
                onPointerUp={() => settle()}
                onKeyUp={() => settle()}
              />
              <output>{appearance.see_through}%</output>
            </span>
          </TuneRow>
          <TuneRow label="App icons">
            <Choices
              label="App icons"
              value={appearance.icons}
              options={ICONS}
              onChange={(icons) => setAppearance({ icons })}
            />
          </TuneRow>
        </div>
      </Card>
    </>
  );
}
