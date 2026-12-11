import { Plus, X } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import type { HomeWidget, HomeWidgetField, HomeWidgetKind } from '../../../api';
import { Button } from '../../../components/Button';
import { Picker } from '../../../components/Picker';
import { Segmented } from '../../../components/Segmented';
import { LinksEditor, type Link } from './BookmarksWidget';
import { type Zone, ZonesEditor } from './ClockWidget';
import { type ConvertSettings, UnitEditor } from './ConvertWidget';
import { PlaceEditor } from './WeatherWidget';

/**
 * A widget's settings, drawn from what its kind declares (ctl/home/widget_fields.py): the server checks the
 * same list, so a setting is written down once. Choices, switches, text and lists look the same in
 * every widget; a place, time zones, links and units each have an editor of their own.
 */

type Settings = Record<string, unknown>;

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

function valueOf(field: HomeWidgetField, settings: Settings) {
  return field.key in settings ? settings[field.key] : field.default;
}

function Choice({
  field,
  value,
  onChange,
}: {
  field: HomeWidgetField;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const options = field.options ?? [];
  // Choices are told apart by their place in the list: their values may be numbers or objects.
  const at = String(
    Math.max(
      0,
      options.findIndex((option) => same(option.value, value)),
    ),
  );
  const choices = options.map((option, index) => ({ value: String(index), label: option.label }));
  const choose = (index: string) => onChange(options[Number(index)]?.value);
  // A few short choices side by side; more, or longer ones, in a list.
  if (options.length <= 4 && options.every((option) => option.label.length <= 14))
    return <Segmented label={field.label ?? ''} value={at} options={choices} onChange={choose} />;
  return <Picker label={field.label ?? ''} hideLabel value={at} options={choices} onChange={choose} />;
}

/** An on/off setting: the same switch as everywhere else in Mu3Lab. */
export function SwitchRow({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="switch-field board-panel-switch">
      <span className="switch-label">
        {label}
        {hint && <small>{hint}</small>}
      </span>
      <input type="checkbox" role="switch" checked={checked} onChange={(event) => onChange(event.target.checked)} />
    </label>
  );
}

const hostOf = (url: string) => {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
};

/** Several short entries: tickers, feed addresses. */
function List({
  field,
  value,
  onChange,
}: {
  field: HomeWidgetField;
  value: string[];
  onChange: (value: string[]) => void;
}) {
  const [typed, setTyped] = useState('');
  const max = field.max_items || 50;
  let entry = field.upper ? typed.trim().toUpperCase() : typed.trim();
  if (field.url && entry && !/^https?:\/\//i.test(entry)) entry = `https://${entry}`;
  const rule = field.pattern ? new RegExp(field.pattern) : null;
  const valid =
    Boolean(entry) &&
    !value.includes(entry) &&
    value.length < max &&
    (field.url ? entry.includes('.') : !rule || rule.test(entry));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!valid) return;
    onChange([...value, entry]);
    setTyped('');
  };
  return (
    <>
      {value.length > 0 && (
        <ul className={`chip-list${field.url ? ' is-wide' : ''}`}>
          {value.map((item) => (
            <li key={item} title={item}>
              {field.url ? hostOf(item) : item}
              <button
                type="button"
                aria-label={`Remove ${field.url ? hostOf(item) : item}`}
                onClick={() => onChange(value.filter((other) => other !== item))}
              >
                <X />
              </button>
            </li>
          ))}
        </ul>
      )}
      {value.length < max && (
        <form className="inline-form" onSubmit={submit}>
          <input
            className="widget-input"
            aria-label={field.label}
            placeholder={field.placeholder}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
          />
          <Button type="submit" variant="secondary" size="sm" icon={Plus} disabled={!valid}>
            Add
          </Button>
        </form>
      )}
    </>
  );
}

function Editor({
  field,
  settings,
  onChange,
}: {
  field: HomeWidgetField;
  settings: Settings;
  onChange: (value: unknown) => void;
}) {
  const value = valueOf(field, settings);
  switch (field.type) {
    case 'choice':
      return <Choice field={field} value={value} onChange={onChange} />;
    case 'text':
      return (
        <input
          className="widget-input"
          aria-label={field.label}
          maxLength={field.max_length}
          placeholder={field.placeholder}
          value={String(settings[field.key] ?? '')}
          onChange={(event) => onChange(event.target.value)}
        />
      );
    case 'list':
      return <List field={field} value={(value as string[] | undefined) ?? []} onChange={onChange} />;
    case 'place':
      return <PlaceEditor value={value as Parameters<typeof PlaceEditor>[0]['value']} onChange={onChange} />;
    case 'zones':
      return <ZonesEditor value={(value as Zone[] | undefined) ?? []} onChange={onChange} />;
    case 'links':
      return <LinksEditor value={(value as Link[] | undefined) ?? []} onChange={onChange} />;
    case 'unit':
      return (
        <UnitEditor
          settings={settings as ConvertSettings}
          which={field.key === 'to' ? 'to' : 'from'}
          label={field.label ?? ''}
          onChange={onChange}
        />
      );
    default:
      return null;
  }
}

/** Whether a kind has any settings to show. */
export const hasFields = (kind?: HomeWidgetKind) => Boolean(kind?.fields?.length);

export function FieldsForm({
  widget,
  kind,
  onChange,
}: {
  widget: HomeWidget;
  kind?: HomeWidgetKind;
  onChange: (settings: Settings) => void;
}) {
  const settings = (widget.settings ?? {}) as Settings;
  const set = (field: HomeWidgetField, value: unknown) => {
    const next: Settings = { ...settings, [field.key]: value };
    // A conversion's units follow what it converts: changing that clears them back to its defaults.
    for (const key of field.resets ?? []) delete next[key];
    onChange(next);
  };
  return (
    <>
      {(kind?.fields ?? [])
        .filter(
          (field) =>
            !field.when ||
            same(
              valueOf(kind?.fields?.find((other) => other.key === field.when?.key) ?? field, settings),
              field.when.value,
            ),
        )
        .map((field) =>
          field.type === 'switch' ? (
            <SwitchRow
              key={field.key}
              label={field.label ?? ''}
              hint={field.hint}
              checked={valueOf(field, settings) === true}
              onChange={(checked) => set(field, checked)}
            />
          ) : (
            <div key={field.key} className="widget-setting">
              <span className="widget-setting-label">{field.label}</span>
              <Editor field={field} settings={settings} onChange={(value) => set(field, value)} />
              {field.hint && <p className="muted widget-setting-hint">{field.hint}</p>}
            </div>
          ),
        )}
    </>
  );
}
