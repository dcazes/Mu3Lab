import { type FormEvent, useState } from 'react';
import { putJsonApi, type Service, type ServiceConfigResponse } from '../../api';
import { Card, EmptyState } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { SaveBar } from '../../components/SaveBar';
import { Segmented } from '../../components/Segmented';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { awayReason } from './AppMachine';

type Value = string | boolean | number;
type Field = ServiceConfigResponse['fields'][number];

function initialValues(config: ServiceConfigResponse | null): Record<string, Value> {
  return Object.fromEntries(
    (config?.fields || [])
      .filter((field) => field.value !== null && field.value !== undefined)
      .map((field) => [field.key, field.value as Value]),
  );
}

/**
 * Fields for a choice not taken stay out of sight: with ``vpn_type`` on WireGuard, ``vpn_openvpn_user``
 * hides. A field belongs to an option when the option's name sits between underscores in its key.
 */
export function hiddenFields(fields: Field[], values: Record<string, Value>): Set<string> {
  const others = fields.flatMap((field) =>
    field.type === 'enum'
      ? (field.options || []).filter((option) => option !== String(values[field.key] ?? field.default ?? ''))
      : [],
  );
  return new Set(
    fields.filter((field) => others.some((option) => field.key.includes(`_${option}_`))).map((field) => field.key),
  );
}

function Form({ service, config }: { service: Service; config: ServiceConfigResponse }) {
  const [saved, setSaved] = useState<Record<string, Value>>(() => initialValues(config));
  const [values, setValues] = useState(saved);
  // Sent back so a save never overwrites a change someone else made after this form loaded.
  const [revision, setRevision] = useState(config.revision ?? null);
  const { pending, run } = useAction();
  const away = awayReason(service);
  const set = (key: string, value: Value) => setValues((current) => ({ ...current, [key]: value }));
  const changed = JSON.stringify(values) !== JSON.stringify(saved);
  const hidden = hiddenFields(config.fields, values);
  // A switch's own settings (``vpn_…`` under ``vpn``) sit under it as a group.
  const switches = config.fields.filter((field) => field.type === 'boolean').map((field) => field.key);
  const owner = (field: Field) => switches.find((key) => key !== field.key && field.key.startsWith(`${key}_`));
  const save = (event: FormEvent) => {
    event.preventDefault();
    void run(
      'save',
      async () => {
        const result = await putJsonApi<ServiceConfigResponse>(`/api/v1/services/${service.id}/configuration`, {
          values,
          expected_revision: revision,
        });
        setRevision(result.revision ?? null);
        setSaved(values);
        return result;
      },
      (result) => (result.restart_required ? 'Saved. Restart the app to apply it.' : 'Settings saved'),
    );
  };
  const input = (field: Field) => {
    const label = field.label || field.key;
    if (field.type === 'boolean')
      return (
        <label className="switch-field" key={field.key}>
          <span>{label}</span>
          <input
            type="checkbox"
            role="switch"
            checked={Boolean(values[field.key] ?? field.default)}
            onChange={(event) => set(field.key, event.target.checked)}
          />
        </label>
      );
    if (field.type === 'enum') {
      const options = (field.options || []).map((option) => ({ value: option, label: option }));
      const value = String(values[field.key] ?? field.default ?? '');
      return (
        <div className="field" key={field.key}>
          <span>{label}</span>
          {options.length <= 4 ? (
            <Segmented label={label} value={value} options={options} onChange={(next) => set(field.key, next)} />
          ) : (
            <Picker label={label} hideLabel value={value} options={options} onChange={(next) => set(field.key, next)} />
          )}
        </div>
      );
    }
    return (
      <label className="field" key={field.key}>
        <span>
          {label}
          {field.required && <em> required</em>}
        </span>
        <input
          required={Boolean(field.required) && !(field.type === 'secret' && field.secret_present)}
          type={field.type === 'secret' ? 'password' : field.type === 'integer' ? 'number' : 'text'}
          autoComplete="off"
          value={String(values[field.key] ?? '')}
          placeholder={field.type === 'secret' && field.secret_present ? 'Saved — leave blank to keep' : ''}
          onChange={(event) =>
            set(field.key, field.type === 'integer' ? Number(event.target.value) : event.target.value)
          }
        />
      </label>
    );
  };
  const shown = config.fields.filter((field) => !hidden.has(field.key));
  return (
    <form className="form" onSubmit={save}>
      {shown
        .filter((field) => !owner(field))
        .map((field) => {
          const group = shown.filter((item) => owner(item) === field.key);
          return group.length ? (
            <div className="config-group" key={field.key}>
              {input(field)}
              <div className="config-group-fields">{group.map(input)}</div>
            </div>
          ) : (
            input(field)
          );
        })}
      {away && changed && <p className="muted">{away} Saving waits until it answers.</p>}
      <SaveBar
        show={changed}
        label="Save settings"
        saving={pending === 'save'}
        disabled={Boolean(away)}
        onCancel={() => setValues(saved)}
      />
    </form>
  );
}

export function ConfigurationForm({ service }: { service: Service }) {
  const config = useApi<ServiceConfigResponse>(`/api/v1/services/${service.id}/configuration`);
  return (
    <Card title="Settings" description={`Configure the options Mu3Lab manages for ${service.name}.`}>
      {config.error ? (
        <p className="error-text">{config.error}</p>
      ) : !config.data ? (
        <p className="muted">Loading…</p>
      ) : config.data.fields.length ? (
        <Form key={JSON.stringify(config.data.fields)} service={service} config={config.data} />
      ) : (
        <EmptyState title="No settings">No app settings are available through Mu3Lab.</EmptyState>
      )}
    </Card>
  );
}
