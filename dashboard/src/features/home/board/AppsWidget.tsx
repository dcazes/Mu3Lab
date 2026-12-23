import { ArrowRight, Moon } from 'lucide-react';
import { AppIcon } from '../../../components/AppIcon';
import { Link } from '../../../lib/router';
import {
  asleepTitle,
  isAsleep,
  isEverydayApp,
  isInstalled,
  isListed,
  isRunning,
  isWorking,
  launchTarget,
  needsAttention,
} from '../../../lib/services';
import { runsOn, useDashboard, useMachine } from '../../../state/dashboard';
import { useWakeApp } from '../../machines/wake';
import { FitList, useBox } from './size';
import type { WidgetProps } from './widgets';

/**
 * How the installed apps are doing, with the running ones a click away. Everything else (stacks,
 * starting and stopping, details) is on Apps, which "All apps" opens.
 */
export function AppsWidget({ widget }: WidgetProps) {
  const { data } = useDashboard();
  const { current, many } = useMachine();
  const wakeApp = useWakeApp();
  // This board's machine's apps, unless the widget is set to show every machine's.
  const everywhere = (widget.settings as { machine?: string }).machine === 'all';
  const { width, height } = useBox();
  const measured = width > 0;
  const installed = data.services.services.filter(
    (service) => isInstalled(service) && isListed(service) && (everywhere || !many || runsOn(service, current)),
  );
  // Counted the same way as the icons: everyday apps. The plumbing behind them shows up only as a problem.
  const everyday = installed.filter(isEverydayApp);
  const running = everyday.filter(isRunning);
  const broken = installed.filter(needsAttention);
  const busy = installed.filter(isWorking);
  // Everyday apps a person opens; the plumbing behind them (sign-in, AI, backups) counts but has no icon here.
  const shown = installed.filter(
    (service) => isEverydayApp(service) && (isAsleep(service) || (isRunning(service) && launchTarget(service))),
  );
  const label = (service: (typeof installed)[number]) =>
    everywhere && many && !runsOn(service, current) ? service.machine_name : '';
  // Names under the icons once there is room for them; the title already links to Apps, so a narrow
  // widget leaves out "All apps".
  const named = !measured || height >= 150;
  const big = measured && named && width >= 320;
  return (
    <div className={`apps-widget${named ? ' is-named' : ''}${big ? ' is-big' : ''}`}>
      <div className="apps-widget-summary">
        <p>
          <strong>{running.length}</strong> of {everyday.length} {everyday.length === 1 ? 'app' : 'apps'} running
        </p>
        {broken.length > 0 && (
          <Link to="/apps" className="apps-widget-flag tone-red">
            {broken.length} need{broken.length === 1 ? 's' : ''} attention
          </Link>
        )}
        {busy.length > 0 && <span className="apps-widget-flag tone-blue">{busy.length} busy</span>}
        {(!measured || width >= 300) && (
          <Link to="/apps" className="widget-link apps-widget-all">
            All apps
            <ArrowRight />
          </Link>
        )}
      </div>
      {shown.length > 0 ? (
        // As many icons as fit; the count above and the title (which opens Apps) cover the rest.
        <FitList className="apps-widget-icons" label="Running apps">
          {shown.map((service) => {
            const target = launchTarget(service);
            const where = label(service);
            return (
              <li key={service.id}>
                {isAsleep(service) ? (
                  <button
                    type="button"
                    className="apps-widget-asleep is-off"
                    title={asleepTitle(service)}
                    aria-label={`${service.name}. ${asleepTitle(service)}`}
                    onClick={() => void wakeApp(service)}
                  >
                    <span className="apps-widget-icon">
                      <AppIcon id={service.id} size={big ? 'lg' : 'md'} />
                      <Moon className="state-moon" aria-hidden="true" />
                    </span>
                    <span className="apps-widget-name">{service.name}</span>
                    {where && <small className="apps-widget-machine">{where}</small>}
                  </button>
                ) : (
                  <a
                    href={target?.url}
                    target="_blank"
                    rel="noreferrer"
                    title={`Open ${service.name}${where ? ` (${where})` : ''}`}
                    aria-label={`Open ${service.name}`}
                  >
                    <AppIcon id={service.id} size={big ? 'lg' : 'md'} />
                    <span className="apps-widget-name">{service.name}</span>
                    {where && <small className="apps-widget-machine">{where}</small>}
                  </a>
                )}
              </li>
            );
          })}
        </FitList>
      ) : (
        <p className="muted">No everyday apps are running.</p>
      )}
    </div>
  );
}
