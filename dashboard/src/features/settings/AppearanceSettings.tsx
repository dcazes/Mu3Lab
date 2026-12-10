import { toast } from 'sonner';
import { Card, PageHeader } from '../../components/Layout';
import { PageHelp } from '../../components/PageHelp';
import { Summary } from '../../components/Viz';
import { type Appearance, useAppearance } from '../../lib/theme';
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
function ThemeSample({ theme, accent = theme.accent, large }: { theme: Theme; accent?: string; large?: boolean }) {
  return (
    <span
      className={`theme-sample${theme.backdrop ? '' : ' is-plain'}${large ? ' is-large' : ''}`}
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
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map(([option, text]) => (
        <button
          key={option}
          type="button"
          role="radio"
          aria-checked={value === option}
          onClick={() => onChange(option)}
        >
          {text}
        </button>
      ))}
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
  // Every choice here applies at once, so each says so.
  const setAppearance: typeof save = (patch) => {
    save(patch);
    toast.success('Saved', { id: 'appearance-saved' });
  };
  const accentName = appearance.accent ? (ACCENT_NAMES[appearance.accent.toLowerCase()] ?? 'Custom') : 'The theme’s';
  return (
    <>
      <PageHeader
        title="Appearance"
        description="How Mu3Lab looks for you. It follows you to every device you sign in on, unless this one keeps its own."
      />
      <Summary tone="gray" picture={<ThemeSample theme={resolved.theme} accent={resolved.accent} large />}>
        {resolved.theme.name} theme, {resolved.dark ? 'dark' : 'light'} mode, {accentName.toLowerCase()} accent,{' '}
        {deviceOnly ? 'kept on this device only.' : 'on every device you sign in on.'}
      </Summary>
      <PageHelp>
        <p>
          A theme sets colour, corners, spacing and the Home board's backdrop together. Anything you change after
          picking one is kept on top of it.
        </p>
        <p>
          Changes apply as you click and follow you to every device you sign in on, unless you choose This device. The
          preview above is how it looks now.
        </p>
      </PageHelp>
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
            toast.success('Saved', { id: 'appearance-saved' });
          }}
        />
        <small className="muted">
          {deviceOnly
            ? 'Changes below apply to this device alone; your other devices keep your usual look.'
            : 'Changes below follow you to every device you sign in on.'}
        </small>
      </div>
      <Card title="Theme" description="Colour, corners, spacing and the Home board's backdrop, chosen together.">
        <div className="theme-choices" role="radiogroup" aria-label="Theme">
          {THEMES.map((theme) => (
            <button
              key={theme.id}
              type="button"
              role="radio"
              aria-checked={resolved.theme.id === theme.id}
              className="theme-choice"
              // A new theme brings its own colour, corners and spacing; text size stays.
              onClick={() => setAppearance({ theme: theme.id, accent: '', roundness: 'theme', density: 'theme' })}
            >
              {resolved.theme.id !== theme.id && <ThemeSample theme={theme} />}
              <strong>
                {theme.name}
                {resolved.theme.id === theme.id && <small> · in use, shown above</small>}
              </strong>
              <small>{theme.description}</small>
            </button>
          ))}
        </div>
      </Card>
      <Card title="Light or dark">
        <Choices
          label="Light or dark"
          value={appearance.mode}
          options={MODES}
          onChange={(mode) => setAppearance({ mode })}
        />
      </Card>
      <Card title="Accent colour" description="Buttons, links and what is selected. Text on it is kept readable.">
        <div className="accent-choices" role="radiogroup" aria-label="Accent colour">
          <button
            type="button"
            role="radio"
            aria-checked={!appearance.accent}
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
      </Card>
      <Card title="Corners">
        <Choices
          label="Corners"
          value={appearance.roundness}
          options={ROUNDNESS}
          onChange={(roundness) => setAppearance({ roundness })}
        />
      </Card>
      <Card title="Spacing" description="How close together the Home board's widgets sit.">
        <Choices
          label="Spacing"
          value={appearance.density}
          options={DENSITY}
          onChange={(density) => setAppearance({ density })}
        />
      </Card>
      <Card title="Text size">
        <Choices
          label="Text size"
          value={appearance.text}
          options={TEXT}
          onChange={(text) => setAppearance({ text })}
        />
      </Card>
    </>
  );
}
