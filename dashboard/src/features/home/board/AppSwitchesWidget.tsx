import type { Service } from '../../../api';
import { AppIcon } from '../../../components/AppIcon';
import { isRunning, isWorking, statusText } from '../../../lib/services';
import { Link } from '../../../lib/router';
import { useDashboard, useIsAdmin } from '../../../state/dashboard';
import { useLifecycle } from '../../apps/lifecycle';
import { useBox } from './size';
import type { SettingsProps, WidgetProps } from './widgets';

/** Apps someone might switch on and off: installed, able to start or stop, and not infrastructure. */
function switchable(services: Service[]) {
  return services
    .filter((service) => service.installed && service.group !== 'infrastructure')
    .filter((service) => (service.allowed_actions ?? []).some((action) => action === 'start' || action === 'stop'))
    .sort((a, b) => a.name.localeCompare(b.name));
}

const chosenOf = (widget: WidgetProps['widget']) =>
  ((widget.settings as { apps?: string[] }).apps ?? []).filter(Boolean);

/**
 * A switch per app, to start or stop it from Home (administrators): the apps chosen in its settings,
 * or every app that can be switched. Stopping asks first, as on the Apps page, and says what else
 * stops with it.
 */
export function AppSwitchesWidget({ widget }: WidgetProps) {
  const { width } = useBox();
  const isAdmin = useIsAdmin();
  const lifecycle = useLifecycle();
  const services = useDashboard().data.services.services;
  const chosen = chosenOf(widget);
  const all = switchable(services);
  const apps = chosen.length ? all.filter((service) => chosen.includes(service.id)) : all;
  if (!isAdmin) return <p className="muted">Only administrators start and stop apps.</p>;
  if (!apps.length)
    return (
      <div className="widget-empty">
        <p>No apps to switch yet.</p>
        <Link to="/apps" className="widget-link">
          Add apps
        </Link>
      </div>
    );
  return (
    <ul className={`app-switches${width > 0 && width < 260 ? ' is-narrow' : ''}`} aria-label="Apps">
      {apps.map((service) => {
        const on = isRunning(service);
        const busy = isWorking(service);
        return (
          <li key={service.id} className={on ? undefined : 'is-off'}>
            <AppIcon id={service.id} size="sm" />
            <span className="app-switch-name">
              <span>{service.name}</span>
              <small>{statusText(service)}</small>
            </span>
            <input
              type="checkbox"
              role="switch"
              aria-label={`${service.name} ${on ? 'on' : 'off'}`}
              checked={on}
              disabled={busy}
              onChange={() => void lifecycle(on ? 'stop' : 'start', [service])}
            />
          </li>
        );
      })}
    </ul>
  );
}

/** Which apps it shows: tick them, or tick none for every app that can be switched. */
export function AppSwitchesSettings({ widget, onChange }: SettingsProps) {
  const services = useDashboard().data.services.services;
  const chosen = chosenOf(widget);
  const toggle = (id: string, on: boolean) =>
    onChange({ ...widget.settings, apps: on ? [...chosen, id] : chosen.filter((item) => item !== id) });
  return (
    <fieldset className="widget-setting">
      <legend className="widget-setting-label">Apps</legend>
      <p className="muted widget-setting-hint">Tick the apps to show, or none to show every app.</p>
      <div className="app-switch-choices">
        {switchable(services).map((service) => (
          <label key={service.id}>
            <input
              type="checkbox"
              checked={chosen.includes(service.id)}
              onChange={(event) => toggle(service.id, event.target.checked)}
            />
            <AppIcon id={service.id} size="sm" />
            {service.name}
          </label>
        ))}
      </div>
    </fieldset>
  );
}
