import { Check, CheckSquare, ChevronDown, MessageCircle, MoreHorizontal, Play, RefreshCw, Square } from 'lucide-react';
import { type CSSProperties, type ReactNode, useEffect, useRef, useState } from 'react';
import type { ChatAssistant, Service } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Button } from '../../components/Button';
import { StateMark } from '../../components/Status';
import {
  asleepTitle,
  isAsleep,
  isRunning,
  isWorking,
  type LauncherSection,
  launchTarget,
  launcherSections,
  sectionSummary,
  stateTone,
  statusText,
} from '../../lib/services';
import { useSectionWidth } from '../../lib/theme';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { useWakeApp } from '../machines/wake';
import { AppDetailsCard } from './AppDetailsCard';
import { can, type Lifecycle, useLifecycle } from './lifecycle';

const FOLDED_KEY = 'mu3lab.homeFolded';
// Stored for a section that starts folded (AI & system, or one where nothing runs) once someone opens it.
const opened = (id: string) => `${id}:open`;

/** The Fold Rule: a section opens by itself only while one of its apps runs or needs someone. */
export const startsFolded = (section: Pick<LauncherSection, 'apps'>) =>
  section.apps.every((service) => ['stopped', 'asleep'].includes(service.display_state));

/** The one group around every backstage section; it always starts closed. */
const BEHIND = { id: 'backstage', label: 'AI & system' };

/** Sections folded to their heading, remembered in this browser. ``closed``: whether it starts that way. */
function useFolded() {
  const [stored, setStored] = useState<string[]>(() => {
    try {
      const value: unknown = JSON.parse(localStorage.getItem(FOLDED_KEY) || '[]');
      return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
    } catch {
      return [];
    }
  });
  const isFolded = (id: string, closed: boolean) => (closed ? !stored.includes(opened(id)) : stored.includes(id));
  const toggle = (id: string, closed: boolean) => {
    const item = closed ? opened(id) : id;
    const next = stored.includes(item) ? stored.filter((value) => value !== item) : [...stored, item];
    setStored(next);
    try {
      localStorage.setItem(FOLDED_KEY, JSON.stringify(next));
    } catch {
      // Storage can be unavailable (private mode); the choice just won't persist.
    }
  };
  return [isFolded, toggle] as const;
}

const BULK: Lifecycle[] = ['start', 'stop', 'restart'];
const BULK_LOOK = {
  start: { label: 'Start', icon: Play },
  stop: { label: 'Stop', icon: Square },
  restart: { label: 'Restart', icon: RefreshCw },
} as const;

/** An app select mode can pick: one it can start, stop or restart now. */
export const pickable = (service: Service) =>
  !isWorking(service) && !service.backing_up && BULK.some((action) => can(service, action));

/** Marks an app chat can use now; an assistant that can't is said once, on Settings > Integrations, not on every tile. */
function ChatMark({ assistant }: { assistant?: ChatAssistant }) {
  if (assistant?.status !== 'ready') return null;
  return (
    <span className="tile-chat is-ready" title="Chat can use this app">
      <MessageCircle aria-hidden="true" />
      <span className="sr-only">Chat can use this app</span>
    </span>
  );
}

interface TileProps {
  service: Service;
  assistant?: ChatAssistant;
  /** Shows the app's details card, or wakes its machine when it is asleep. */
  onDetails: () => void;
  /** In select mode a tap picks the app instead of opening it. */
  selecting: boolean;
  selected: boolean;
  onPick: () => void;
  /** Its details are showing in the card. */
  current?: boolean;
}

function tileClass({ service, selecting, selected, current }: TileProps) {
  const muted = selecting && !pickable(service);
  // In select mode only what can't be picked is dimmed, so a stopped app you can start looks pickable.
  // Grey is for off or asleep on purpose; an app in trouble keeps its colour under its red dot.
  const off = !selecting && ['stopped', 'asleep', 'needs_setup'].includes(service.display_state) && !service.backing_up;
  return `tile${muted ? ' tile-muted' : ''}${off ? ' is-off' : ''}${selecting ? ' is-selecting' : ''}${selected ? ' is-selected' : ''}${current ? ' is-current' : ''}`;
}

/** Running needs no mark; anything else shows as a dot on the icon's corner, so every tile is the same size. */
function StateDot({ service }: { service: Service }) {
  if (isRunning(service) && !service.backing_up) return null;
  return (
    <StateMark state={service.display_state} tone={service.backing_up ? 'blue' : stateTone(service.display_state)} />
  );
}

/**
 * One app: a click opens it, and "⋯" shows its details. An app that can't open now (stopped, starting,
 * or in trouble) shows its details on a click too, as that is where it is started or fixed.
 */
function LauncherTile(props: TileProps) {
  const { service, assistant, onDetails, selecting, selected, onPick, current } = props;
  const target = isRunning(service) ? launchTarget(service) : null;
  const face = (
    <>
      <span className="tile-icon">
        <AppIcon id={service.id} size="lg" />
        <StateDot service={service} />
        {!selecting && <ChatMark assistant={assistant} />}
      </span>
      <span className="tile-name">{service.name}</span>
      {selected && <Check className="tile-check" aria-hidden="true" />}
    </>
  );
  const status = `${service.name}: ${statusText(service)}`;
  return (
    <div className={tileClass(props)}>
      {selecting ? (
        <button
          type="button"
          className="tile-main"
          aria-label={status}
          aria-pressed={selected}
          disabled={!pickable(service)}
          onClick={onPick}
        >
          {face}
        </button>
      ) : target ? (
        <a
          className="tile-main"
          href={target.url}
          target="_blank"
          rel="noreferrer"
          aria-label={`${target.label} ${service.name}`}
        >
          {face}
        </a>
      ) : (
        <button
          type="button"
          className="tile-main"
          aria-label={status}
          title={isAsleep(service) ? asleepTitle(service) : statusText(service)}
          onClick={onDetails}
        >
          {face}
        </button>
      )}
      {!selecting && !isAsleep(service) && (
        <button
          type="button"
          className="tile-more"
          aria-label={`${service.name} details`}
          title="Details"
          aria-pressed={current}
          onClick={onDetails}
        >
          <MoreHorizontal aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

/** One installed app as a row in select mode: the whole row picks it. */
function PickRow({ service, selected, onToggle }: { service: Service; selected: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      className={`row row-button pick-row${selected ? ' is-selected' : ''}`}
      aria-label={`${service.name}: ${statusText(service)}`}
      aria-pressed={selected}
      disabled={!pickable(service)}
      onClick={onToggle}
    >
      <span className="pick-box" aria-hidden="true">
        {selected && <Check />}
      </span>
      <AppIcon id={service.id} />
      <span className="row-text">
        <b>{service.name}</b>
        <small>{statusText(service)}</small>
      </span>
    </button>
  );
}

/** Select mode: pick apps, then start, stop or restart them together. */
export function useAppSelection(services: Service[]) {
  const [selecting, setSelecting] = useState(false);
  const [stored, setStored] = useState<string[]>([]);
  // An app that started working on something meanwhile drops out.
  const picked = services.filter((service) => stored.includes(service.id) && pickable(service));
  const toggle = (id: string) =>
    setStored((current) => (current.includes(id) ? current.filter((value) => value !== id) : [...current, id]));
  const setMany = (ids: string[], on: boolean) =>
    setStored((current) => (on ? [...new Set([...current, ...ids])] : current.filter((id) => !ids.includes(id))));
  const finish = () => {
    setSelecting(false);
    setStored([]);
  };
  useEffect(() => {
    if (!selecting) return;
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && finish();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selecting]);
  return { selecting, start: () => setSelecting(true), finish, picked, toggle, setMany };
}

export type AppSelection = ReturnType<typeof useAppSelection>;

/** Turns select mode on and off; only administrators, and only when some app can be picked. */
export function SelectToggle({ selection, services }: { selection: AppSelection; services: Service[] }) {
  const isAdmin = useIsAdmin();
  // While selecting, the selection bar's Done ends it: one Done on the page.
  if (!isAdmin || selection.selecting || !services.some(pickable)) return null;
  return (
    <Button size="sm" variant="secondary" icon={CheckSquare} onClick={selection.start}>
      Select
    </Button>
  );
}

function SelectionBar({ picked, onDone }: { picked: Service[]; onDone: () => void }) {
  const lifecycle = useLifecycle();
  const [pending, setPending] = useState<Lifecycle | ''>('');
  const act = async (action: Lifecycle) => {
    setPending(action);
    try {
      if (
        await lifecycle(
          action,
          picked.filter((service) => can(service, action)),
        )
      )
        onDone();
    } finally {
      setPending('');
    }
  };
  return (
    <div className="action-bar selection-bar" role="region" aria-label="Selected apps">
      <span>
        {picked.length ? (
          <>
            <b>{picked.length}</b> selected · {picked.map((service) => service.name).join(', ')}
          </>
        ) : (
          'Tap apps to select them'
        )}
      </span>
      {BULK.map((action) => {
        const count = picked.filter((service) => can(service, action)).length;
        const { label, icon } = BULK_LOOK[action];
        return (
          <Button
            key={action}
            icon={icon}
            variant={action === 'start' ? 'primary' : 'secondary'}
            disabled={!count || Boolean(pending)}
            loading={pending === action}
            title={count && count < picked.length ? `${count} of the selected apps can ${action} now` : undefined}
            onClick={() => void act(action)}
          >
            {label}
            {count > 0 && count < picked.length ? ` ${count}` : ''}
          </Button>
        );
      })}
      <Button variant="ghost" onClick={onDone}>
        Done
      </Button>
    </div>
  );
}

/**
 * Start the stopped apps of a section, or stop a whole stack. Goes through the same
 * dependency prompts as any other start or stop (``useLifecycle``).
 */
function SectionAction({ section }: { section: LauncherSection }) {
  const lifecycle = useLifecycle();
  const [pending, setPending] = useState(false);
  const idle = section.apps.filter((service) => !isWorking(service) && !service.backing_up);
  const startable = idle.filter((service) => !isRunning(service) && can(service, 'start'));
  const stoppable = idle.filter((service) => isRunning(service) && can(service, 'stop'));
  const action: Lifecycle | '' = startable.length ? 'start' : section.stack && stoppable.length ? 'stop' : '';
  if (!action) return null;
  const apps = action === 'start' ? startable : stoppable;
  const { icon } = BULK_LOOK[action];
  return (
    <Button
      size="sm"
      variant="ghost"
      icon={icon}
      loading={pending}
      className="launcher-action"
      onClick={async () => {
        setPending(true);
        try {
          await lifecycle(action, apps);
        } finally {
          setPending(false);
        }
      }}
    >
      {action === 'start' ? (section.apps.length === 1 ? 'Start' : 'Start all') : 'Stop all'}
    </Button>
  );
}

/**
 * Installed apps in sections: everyday apps by category, the media stacks that only work together,
 * then everything behind the scenes in one closed group. An app's details show in a card over the
 * right edge (at the bottom on a phone), never a pop-up that dims the page.
 *
 * ``listRow``: show each section's apps as rows instead of tiles.
 * ``selection``: select mode kept by the page, which shows its own Select button (``SelectToggle``);
 * without it the stacks keep their own and show the button in a title row.
 * ``unfold``: every section open, for a search or a filter, where a closed one would hide the answer.
 */
export function AppStacks({
  services,
  title,
  listRow,
  selection: shared,
  unfold = false,
}: {
  services: Service[];
  title?: string;
  listRow?: (service: Service) => ReactNode;
  selection?: AppSelection;
  unfold?: boolean;
}) {
  const { data } = useDashboard();
  const all = data.services.services;
  const assistants = new Map((data.chat.assistants || []).map((item) => [item.id, item]));
  const sections = launcherSections(services);
  const [isFolded, toggleFolded] = useFolded();
  const { width } = useSectionWidth();
  const [panel, setPanel] = useState('');
  const isAdmin = useIsAdmin();
  const wakeApp = useWakeApp();
  const own = useAppSelection(services);
  const selection = shared || own;
  // The card opens after every tile, so keyboard focus goes to it and comes back to the tile on close.
  const opener = useRef<HTMLElement | null>(null);
  const open = (id: string) => {
    opener.current = document.activeElement as HTMLElement | null;
    setPanel((current) => (current === id ? '' : id));
  };
  const close = () => {
    setPanel('');
    opener.current?.focus({ preventScroll: true });
  };
  // Look the app up each render so the card follows its live state.
  const selected = all.find((service) => service.id === panel);
  useEffect(() => {
    if (!panel) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setPanel('');
      opener.current?.focus({ preventScroll: true });
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [panel]);
  // Picking replaces the details card, so close it when select mode starts.
  const [wasSelecting, setWasSelecting] = useState(selection.selecting);
  if (wasSelecting !== selection.selecting) {
    setWasSelecting(selection.selecting);
    if (selection.selecting) setPanel('');
  }
  const showCard = Boolean(selected) && !listRow && !selection.selecting;
  // Select mode is mostly for starting stopped apps, so every section shows its apps meanwhile.
  const openAll = unfold || selection.selecting;

  const draw = (section: LauncherSection) => {
    const { id, label, apps, stack } = section;
    const closed = startsFolded(section);
    const unfolded = openAll || !isFolded(id, closed);
    const choices = apps.filter(pickable).map((service) => service.id);
    const allPicked = choices.length > 0 && choices.every((app) => selection.picked.some((s) => s.id === app));
    const summary = sectionSummary(section);
    const stopped = apps.filter((service) => service.display_state === 'stopped').length;
    // How many run matters for a stack, which works only together; elsewhere each icon says it.
    const count = stack ? summary.count : '';
    const note = !unfolded && !count && !summary.detail && stopped > 0 ? `${stopped} stopped` : '';
    // Every section gets a row of its own, unless the display options chose to share: then a
    // small category can sit beside another (lists, stacks and backstage sections still never do).
    const wide = width === 'full' || Boolean(listRow) || stack || section.backstage || apps.length > 4;
    return (
      <section
        key={id}
        className={`launcher-group${unfolded ? '' : ' is-folded'}${wide ? ' is-wide' : ''}${stack ? ' is-stack' : ''}`}
        style={{ '--tiles': apps.length } as CSSProperties}
        aria-label={label}
      >
        <div className="launcher-head">
          <h2>
            <button
              type="button"
              className="launcher-toggle"
              aria-expanded={unfolded}
              onClick={() => toggleFolded(id, closed)}
            >
              {label}
              <ChevronDown aria-hidden="true" />
            </button>
          </h2>
          {(count || summary.detail || note) && (
            <span className={`launcher-summary tone-${summary.tone}`}>
              {count && <span className="launcher-count">{count}</span>}
              {count && summary.detail && ' · '}
              {summary.detail && <span className="launcher-detail">{summary.detail}</span>}
              {note}
            </span>
          )}
          {selection.selecting
            ? choices.length > 0 && (
                <button
                  type="button"
                  className="link-button launcher-pick"
                  onClick={() => selection.setMany(choices, !allPicked)}
                >
                  {allPicked ? 'Deselect all' : 'Select all'}
                </button>
              )
            : isAdmin && <SectionAction section={section} />}
        </div>
        {unfolded && listRow ? (
          <div className="card card-flush rows">
            {apps.map((service) =>
              selection.selecting ? (
                <PickRow
                  key={service.id}
                  service={service}
                  selected={selection.picked.some((item) => item.id === service.id)}
                  onToggle={() => selection.toggle(service.id)}
                />
              ) : (
                listRow(service)
              ),
            )}
          </div>
        ) : unfolded ? (
          <div className="launcher">
            {apps.map((service) => (
              <LauncherTile
                key={service.id}
                service={service}
                assistant={assistants.get(service.id)}
                // An asleep app has nothing to show yet: the click offers to wake its machine.
                onDetails={() => (isAsleep(service) ? void wakeApp(service) : open(service.id))}
                onPick={() => selection.toggle(service.id)}
                selecting={selection.selecting}
                selected={selection.picked.some((item) => item.id === service.id)}
                current={showCard && service.id === panel}
              />
            ))}
          </div>
        ) : null}
      </section>
    );
  };
  const front = sections.filter((section) => !section.backstage);
  const behind = sections.filter((section) => section.backstage);
  const behindApps = behind.flatMap((section) => section.apps);
  const behindOpen = openAll || !isFolded(BEHIND.id, true);
  // Closed, the group still says when something inside needs a look.
  const behindSummary = sectionSummary({ apps: behindApps, stack: false });
  return (
    <>
      {(title || !shared) && (
        <div className="section-title">
          {title ? <h2 id="apps-heading">{title}</h2> : <span />}
          {!shared && <SelectToggle selection={selection} services={services} />}
        </div>
      )}
      <div className={`stacks-layout${showCard ? ' has-pick' : ''}`}>
        {front.length > 0 && (
          <div className={`launcher-groups${selection.selecting ? ' is-selecting' : ''}${listRow ? ' is-list' : ''}`}>
            {front.map(draw)}
          </div>
        )}
        {behind.length > 0 && (
          <section className="launcher-behind" aria-label={BEHIND.label}>
            <button
              type="button"
              className="launcher-behind-toggle"
              aria-expanded={behindOpen}
              onClick={() => toggleFolded(BEHIND.id, true)}
            >
              <span>
                <b>{BEHIND.label}</b>
                <small>
                  {behindApps.length === 1 ? '1 app that works' : `${behindApps.length} apps that work`} behind the
                  scenes
                </small>
              </span>
              {behindSummary.detail && (
                <span className={`launcher-summary tone-${behindSummary.tone}`}>{behindSummary.detail}</span>
              )}
              <ChevronDown aria-hidden="true" />
            </button>
            {behindOpen && <div className={`launcher-groups${listRow ? ' is-list' : ''}`}>{behind.map(draw)}</div>}
          </section>
        )}
        {showCard && selected && <AppDetailsCard key={selected.id} service={selected} onClose={close} />}
      </div>
      {selection.selecting && <SelectionBar picked={selection.picked} onDone={selection.finish} />}
    </>
  );
}
