import {
  CalendarClock,
  Droplets,
  Fan,
  Flame,
  type LucideIcon,
  Minus,
  Plus,
  Power,
  Snowflake,
  SunSnow,
} from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { postJsonApi, type ThermostatChange, type ThermostatStatus } from '../../../api';
import { Segmented } from '../../../components/Segmented';
import { errorText } from '../../../lib/format';
import { Link } from '../../../lib/router';
import { useApi } from '../../../lib/useApi';
import { useDashboard } from '../../../state/dashboard';
import { useReport } from './boardData';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

type Mode = NonNullable<ThermostatStatus['mode']>;
const MODE_LABEL: Record<Mode, string> = { off: 'Off', heat: 'Heat', cool: 'Cool', auto: 'Auto' };
// A small widget shows the modes as icons (each still named for screen readers and on hover).
const MODE_ICON: Record<Mode, LucideIcon> = { off: Power, heat: Flame, cool: Snowflake, auto: SunSnow };
type Comfort = NonNullable<ThermostatStatus['comfort']>;
// The ecobee's own names for its comfort settings.
const COMFORT_LABEL: Record<Comfort, string> = { home: 'Home', sleep: 'Sleep', away: 'Away' };

/** HomeKit always speaks Celsius; show the unit the thermostat itself shows. */
function shown(celsius: number | null | undefined, units: ThermostatStatus['units']) {
  if (celsius == null) return '—';
  const value = units === 'fahrenheit' ? celsius * 1.8 + 32 : celsius;
  return `${Math.round(value)}°`;
}

/** One step on the thermostat's own scale: 1 °F or half a degree Celsius. */
const stepOf = (data: ThermostatStatus) => (data.units === 'fahrenheit' ? 1 / 1.8 : Math.max(data.step ?? 0.5, 0.5));

function Setpoint({
  label,
  shortLabel,
  value,
  data,
  disabled,
  readOnly,
  onChange,
}: {
  label: string;
  /** What shows, when the row already says which setting this is (``label`` still names the buttons). */
  shortLabel?: string;
  value: number | null | undefined;
  data: ThermostatStatus;
  disabled: boolean;
  /** Members see the set point; only administrators get the buttons. */
  readOnly: boolean;
  onChange: (value: number) => void;
}) {
  if (value == null) return null;
  const step = stepOf(data);
  if (readOnly)
    return (
      <div className="setpoint">
        <span className="setpoint-label">{shortLabel ?? label}</span>
        <strong>{shown(value, data.units)}</strong>
      </div>
    );
  return (
    <div className="setpoint">
      <span className="setpoint-label">{shortLabel ?? label}</span>
      <button
        type="button"
        aria-label={`${label} lower`}
        disabled={disabled || value - step < (data.minimum ?? 10)}
        onClick={() => onChange(value - step)}
      >
        <Minus />
      </button>
      <strong>{shown(value, data.units)}</strong>
      <button
        type="button"
        aria-label={`${label} higher`}
        disabled={disabled || value + step > (data.maximum ?? 33)}
        onClick={() => onChange(value + step)}
      >
        <Plus />
      </button>
    </div>
  );
}

/** The household thermostat: everyone sees it; administrators change the mode and temperature. */
export function ThermostatWidget(_props: WidgetProps) {
  const { width, height } = useBox();
  const { data: dashboard } = useDashboard();
  const isAdmin = dashboard.identity.is_admin;
  const { data, error, at, reload } = useApi<ThermostatStatus>('/api/v1/home/thermostat', { interval: 60_000 });
  useReport({ at: data?.paired ? at : 0, refreshing: false, refresh: reload });
  const [pending, setPending] = useState(false);
  const [optimistic, setOptimistic] = useState<Partial<ThermostatStatus> | null>(null);

  if (!data) return error ? <p className="widget-error">{error}</p> : <p className="muted">Loading…</p>;
  if (!data.paired)
    return (
      <div className="widget-empty">
        <p>No thermostat is paired yet.</p>
        {isAdmin ? (
          <Link to="/settings/home-devices" className="widget-link">
            Pair it in Settings
          </Link>
        ) : (
          <p className="muted">An administrator pairs it in Settings.</p>
        )}
      </div>
    );

  const view = { ...data, ...optimistic };
  const change = async (body: ThermostatChange) => {
    const { comfort_temps: temps, resume: _resume, ...given } = body;
    // Only what was chosen, as the thermostat will report it.
    const plain = Object.fromEntries(
      Object.entries(given).filter(([, value]) => value != null),
    ) as Partial<ThermostatStatus>;
    setOptimistic((current) => ({
      ...current,
      ...plain,
      ...(temps
        ? { comforts: (view.comforts ?? []).map((item) => (item.name === temps.name ? { ...item, ...temps } : item)) }
        : {}),
    }));
    setPending(true);
    try {
      await postJsonApi<ThermostatStatus>('/api/v1/home/thermostat', body);
      await reload();
    } catch (cause) {
      toast.error(`The thermostat was not changed: ${errorText(cause)}`);
    } finally {
      setOptimistic(null);
      setPending(false);
    }
  };
  const StateIcon = view.state === 'heating' ? Flame : view.state === 'cooling' ? Snowflake : null;
  // Short: the reading beside the set point, with the modes on the same line once wide, or on a line
  // of their own below. Tall: the same parts stacked and larger. Narrow: the set point's label goes,
  // its buttons and value stay, and the modes become icons. Administrators always get the modes.
  const measured = width > 0;
  const modes = isAdmin && (view.modes?.length ?? 0) > 1;
  const tall = !measured || height >= (modes ? 170 : 140);
  const huge = measured && height >= 280 && width >= 300;
  const narrow = measured && width < 250;
  const inline = modes && !tall && width >= 560;
  const below = modes && !inline;
  const icons = measured && width < 210;
  // Short with the modes below it: the heating line goes when the two lines leave it no room.
  const tight = below && !tall && height < 96;
  const comforts = view.comforts ?? [];
  // The ecobee's Home, Sleep and Away temperatures, and resuming its schedule, once there is room.
  const roomy = !measured || (height >= 300 && width >= 280);
  const details = [
    view.comfort ? COMFORT_LABEL[view.comfort] : '',
    view.fan_speed != null ? `Fan ${view.fan_speed}%` : '',
    view.aux_heat ? 'Backup heat on' : '',
  ].filter(Boolean);
  const size = `${tall ? ' is-tall' : ' is-short'}${huge ? ' is-huge' : ''}${narrow ? ' is-narrow' : ''}${below && !tall ? ' modes-below' : ''}${tight ? ' is-tight' : ''}${modes ? '' : ' no-modes'}`;
  return (
    <div className={`thermostat${size}`}>
      <div className="thermostat-now">
        <p className="thermostat-temp">{shown(view.current, view.units)}</p>
        <p className="thermostat-state">
          {StateIcon && <StateIcon aria-hidden />}
          {view.state === 'heating' ? 'Heating' : view.state === 'cooling' ? 'Cooling' : MODE_LABEL[view.mode ?? 'off']}
          {view.humidity != null && (
            <span className="muted">
              <Droplets aria-hidden />
              {Math.round(view.humidity)}%
            </span>
          )}
        </p>
        {details.length > 0 && (
          <p className="thermostat-details muted">
            {view.fan_speed != null && <Fan aria-hidden />}
            {details.join(' · ')}
          </p>
        )}
      </div>
      {view.mode === 'auto' ? (
        <div className="setpoints">
          <Setpoint
            label="Heat to"
            value={view.heat_to}
            data={view}
            disabled={pending}
            readOnly={!isAdmin}
            onChange={(value) => void change({ heat_to: value })}
          />
          <Setpoint
            label="Cool to"
            value={view.cool_to}
            data={view}
            disabled={pending}
            readOnly={!isAdmin}
            onChange={(value) => void change({ cool_to: value })}
          />
        </div>
      ) : view.mode !== 'off' ? (
        <div className="setpoints">
          <Setpoint
            label={view.mode === 'cool' ? 'Cool to' : 'Heat to'}
            value={view.target}
            data={view}
            disabled={pending}
            readOnly={!isAdmin}
            onChange={(value) => void change({ target: value })}
          />
        </div>
      ) : null}
      {modes && (
        <Segmented
          label="Thermostat mode"
          className={`thermostat-modes${icons ? ' is-icons' : ''}`}
          // No mode reported: none is shown as chosen.
          value={(view.mode ?? '') as Mode}
          disabled={pending}
          options={(view.modes ?? []).map((mode) => {
            const ModeIcon = MODE_ICON[mode];
            return {
              value: mode,
              // An icon alone is named by its title.
              label: icons ? <ModeIcon aria-hidden /> : MODE_LABEL[mode],
              title: icons ? MODE_LABEL[mode] : undefined,
            };
          })}
          onChange={(mode) => void change({ mode })}
        />
      )}
      {isAdmin && view.can_choose_comfort && (
        <Segmented
          label="Comfort setting"
          className="thermostat-modes"
          value={(view.comfort ?? '') as Comfort}
          disabled={pending}
          options={(['home', 'sleep', 'away'] as const).map((value) => ({ value, label: COMFORT_LABEL[value] }))}
          onChange={(comfort) => void change({ comfort })}
        />
      )}
      {roomy && comforts.length > 0 && (
        <ul className="thermostat-comforts" aria-label="Comfort settings">
          {comforts.map((item) => (
            <li key={item.name} className={item.name === view.comfort ? 'is-current' : undefined}>
              <span className="thermostat-comfort-name">{COMFORT_LABEL[item.name]}</span>
              <Setpoint
                label={`${COMFORT_LABEL[item.name]} heat to`}
                shortLabel="Heat"
                value={item.heat_to}
                data={view}
                disabled={pending}
                readOnly={!isAdmin}
                onChange={(value) => void change({ comfort_temps: { name: item.name, heat_to: value } })}
              />
              <Setpoint
                label={`${COMFORT_LABEL[item.name]} cool to`}
                shortLabel="Cool"
                value={item.cool_to}
                data={view}
                disabled={pending}
                readOnly={!isAdmin}
                onChange={(value) => void change({ comfort_temps: { name: item.name, cool_to: value } })}
              />
            </li>
          ))}
        </ul>
      )}
      {roomy && isAdmin && view.can_resume && (
        <button
          type="button"
          className="thermostat-resume"
          disabled={pending}
          onClick={() => void change({ resume: true })}
        >
          <CalendarClock aria-hidden />
          Resume schedule
        </button>
      )}
    </div>
  );
}
