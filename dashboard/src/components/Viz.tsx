import { ChevronRight } from 'lucide-react';
import type { ReactNode } from 'react';
import { bytes } from '../lib/format';
import type { Tone } from '../lib/services';
import { Dot } from './Status';

/**
 * The pictures Settings pages lead with: a page's one-sentence status, a usage meter, a drive as one
 * bar with what is on it, a chain of steps, and a row of past and next runs. Each shows what the page
 * controls, so the controls below it read as changes to the picture.
 */

const clamp = (percent: number) => Math.min(100, Math.max(0, percent));
export const meterTone = (percent: number): Tone => (percent >= 90 ? 'red' : percent >= 75 ? 'amber' : 'green');

// Drives turn amber at the household's level (Settings > Notifications) and red at 95%. The level
// arrives with every snapshot, before anything that draws a drive renders.
let driveWarning = 85;
export function setDriveWarning(level: number | undefined) {
  driveWarning = level || 85;
}
export const driveTone = (percent: number): Tone =>
  percent >= 95 ? 'red' : percent >= driveWarning ? 'amber' : 'green';

/**
 * The sentence a page opens with, then its picture in a card: what is true now, before any control. ``tone``
 * follows the Tone Rule: grey (the default) stopped or asleep on purpose, or information; amber
 * someone should do something; red something failed or data is at risk; green working.
 */
export function Summary({
  tone = 'gray',
  children,
  picture,
}: {
  tone?: Tone;
  children: ReactNode;
  picture?: ReactNode;
}) {
  return (
    <section className={`viz-summary tone-${tone}`}>
      <p className="viz-summary-line">
        <Dot tone={tone} />
        <span>{children}</span>
      </p>
      {picture && <div className="viz-summary-picture">{picture}</div>}
    </section>
  );
}

/** How full something is: a label, the figure people read, and a bar that turns amber then red. */
export function Meter({
  label,
  percent,
  detail,
  tone = meterTone(percent),
}: {
  label: ReactNode;
  percent: number;
  detail: ReactNode;
  /** For a meter that is not about fullness (keys added of keys needed): by the Tone Rule. */
  tone?: Tone;
}) {
  return (
    <div className="viz-meter">
      <span className="viz-meter-label">{label}</span>
      <span className="viz-meter-detail">{detail}</span>
      <span
        className={`viz-meter-bar tone-${tone}`}
        role="meter"
        aria-label={typeof label === 'string' ? label : undefined}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(clamp(percent))}
      >
        <i style={{ width: `${clamp(percent)}%` }} />
      </span>
    </div>
  );
}

export interface Segment {
  key: string;
  label: string;
  bytes: number;
  /** A CSS colour, normally one of the --series-N tokens. */
  color: string;
  /** Shown on hover: where it is kept, who can see it. */
  title?: string;
  onSelect?: () => void;
}

/** A drive's usable free space from any of Mu3Lab's reports: ``free``, an agent's ``free_bytes``, else total − used. */
export const driveFree = (drive: {
  total?: number | null;
  used?: number | null;
  free?: number | null;
  free_bytes?: number | null;
}) => drive.free ?? drive.free_bytes ?? Math.max(0, Number(drive.total ?? 0) - Number(drive.used ?? 0));

/**
 * One drive: a bar as long as the drive, one coloured part per library or folder on it, the rest of
 * what is used in grey, and the free space left empty. The figure is always "N free of M".
 */
export function DriveBar({
  name,
  detail,
  total,
  used: measured,
  free: available,
  segments = [],
  muted = false,
  action,
}: {
  name: ReactNode;
  detail?: ReactNode;
  total: number;
  used: number;
  /**
   * What people can still use, as the server measures it (``free`` / ``free_bytes``): less than total − used by
   * what the filesystem keeps for itself. Without it, total − used.
   */
  free?: number | null;
  segments?: Segment[];
  /** Another machine's drive: shown for the whole picture, managed there. */
  muted?: boolean;
  action?: ReactNode;
}) {
  const size = Math.max(total, 1);
  const free = Math.max(0, available ?? total - measured);
  // Everything that is not free to use: the bar never shows room nobody can fill.
  const used = Math.max(0, total - free);
  const named = segments.reduce((sum, segment) => sum + segment.bytes, 0);
  const other = Math.max(0, used - named);
  const full = (used / size) * 100;
  // Slivers share one legend entry, so the entries that matter can be read.
  const slivers = segments.filter((segment) => segment.bytes < size / 100);
  const listed = slivers.length > 1 ? segments.filter((segment) => !slivers.includes(segment)) : segments;
  return (
    <div className={`viz-drive${muted ? ' is-muted' : ''}`}>
      <div className="viz-drive-head">
        <span className="viz-drive-name">{name}</span>
        <span className="viz-drive-figure">
          {bytes(free)} free of {bytes(total)}
        </span>
        {driveTone(full) !== 'green' && (
          <span className={`viz-drive-full tone-${driveTone(full)}`}>{Math.round(full)}% full</span>
        )}
        {action}
      </div>
      {detail && <p className="viz-drive-detail">{detail}</p>}
      <div
        className={`viz-drive-bar tone-${driveTone(full)}`}
        role="img"
        aria-label={`${bytes(used)} used of ${bytes(total)}${segments.map((s) => `, ${s.label} ${bytes(s.bytes)}`).join('')}`}
      >
        {segments.map((segment) => (
          <i
            key={segment.key}
            style={{ width: `${(segment.bytes / size) * 100}%`, background: segment.color }}
            title={`${segment.label}: ${bytes(segment.bytes)}${segment.title ? ` · ${segment.title}` : ''}`}
          />
        ))}
        {other > 0 && (
          <i
            // With nothing named on it, the used part is the drive's fullness: green, then amber, then red.
            className={segments.length ? 'is-other' : 'is-used'}
            style={{ width: `${(other / size) * 100}%` }}
            title={segments.length ? `Other: ${bytes(other)}` : `${bytes(other)} used`}
          />
        )}
      </div>
      {segments.length > 0 && (
        <ul className="viz-legend">
          {listed.map((segment) => (
            <li key={segment.key}>
              {segment.onSelect ? (
                <button type="button" onClick={segment.onSelect} title={segment.title}>
                  <i style={{ background: segment.color }} aria-hidden="true" />
                  {segment.label}
                  <span>{bytes(segment.bytes)}</span>
                </button>
              ) : (
                <span title={segment.title}>
                  <i style={{ background: segment.color }} aria-hidden="true" />
                  {segment.label}
                  <span>{bytes(segment.bytes)}</span>
                </span>
              )}
            </li>
          ))}
          {listed !== segments && (
            <li>
              <span title={slivers.map((segment) => `${segment.label}: ${bytes(segment.bytes)}`).join(', ')}>
                Small ({slivers.length})<span>{bytes(slivers.reduce((sum, segment) => sum + segment.bytes, 0))}</span>
              </span>
            </li>
          )}
          {other > 0 && (
            <li>
              <span title="The system, apps and folders not measured yet">
                <i className="is-other" aria-hidden="true" />
                Other
                <span>{bytes(other)}</span>
              </span>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

export interface Step {
  key: string;
  icon?: ReactNode;
  title: ReactNode;
  /** One short line under the title: the model, the place, the state. */
  detail?: ReactNode;
  /** A small tag on the step: "Stays home", "Leaves the house". */
  tag?: ReactNode;
  tone?: Tone;
  /** A control that changes this step (a model picker), shown under it. */
  control?: ReactNode;
}

/** What happens, in order: You speak → Hearing → Answer → Speaking. Wraps to a column on a phone. */
export function Flow({ steps, label }: { steps: Step[]; label: string }) {
  return (
    <ol className="viz-flow" aria-label={label}>
      {steps.map((step, index) => (
        <li key={step.key} className={`viz-step${step.tone ? ` tone-${step.tone}` : ''}`}>
          {index > 0 && <ChevronRight className="viz-flow-arrow" aria-hidden="true" />}
          <div className="viz-step-body">
            <span className="viz-step-title">
              {step.icon}
              {step.title}
              {step.tone && <Dot tone={step.tone} />}
            </span>
            {step.detail && <span className="viz-step-detail">{step.detail}</span>}
            {step.tag && <span className="viz-step-tag">{step.tag}</span>}
            {step.control}
          </div>
        </li>
      ))}
    </ol>
  );
}

export interface Run {
  key: string;
  state: 'ok' | 'failed' | 'skipped' | 'next' | 'none';
  /** Said on hover and to screen readers: "Sun 6 Dec, 03:30 · backed up". */
  label: string;
}

/** Past runs as dots, oldest first, and the next one outlined: gaps and failures show at a glance. */
export function Runs({ label, runs }: { label: ReactNode; runs: Run[] }) {
  return (
    <div className="viz-runs">
      <span className="viz-runs-label">{label}</span>
      <ol>
        {runs.map((run) => (
          <li key={run.key} className={`is-${run.state}`} title={run.label}>
            <span className="sr-only">{run.label}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
