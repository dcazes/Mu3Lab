import { Check, CheckSquare, ChevronDown, MessageCircle, Play, RefreshCw, Square } from 'lucide-react';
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
import { AppDetailsCard, AppsSummaryCard } from './AppDetailsCard';
import { can, type Lifecycle, useLifecycle } from './lifecycle';

const FOLDED_KEY = 'mu3lab.homeFolded';
// Stored for a section that starts folded (AI, System, or one where nothing runs) once someone opens it.
const opened = (id: string) => `${id}:open`;

/** The Fold Rule: a section opens by itself only while one of its apps runs or needs someone. */
export const startsFolded = (section: LauncherSection) =>
  section.foldedByDefault || section.apps.every((service) => ['stopped', 'asleep'].includes(service.display_state));

/** Sections folded to a row of icons, remembered in this browser. */
function useFolded() {
  const [stored, setStored] = useState<string[]>(() => {
    try {
      const value: unknown = JSON.parse(localStorage.getItem(FOLDED_KEY) || '[]');
      return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
    } catch {
      return [];
    }
  });
  const isFolded = (section: LauncherSection) =>
    startsFolded(section) ? !stored.includes(opened(section.id)) : stored.includes(section.id);
  const toggle = (section: LauncherSection) => {
    const item = startsFolded(section) ? opened(section.id) : section.id;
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
  onOpen: () => void;
  /** In select mode a tap picks the app instead of opening its panel. */
  selecting: boolean;
  selected: boolean;
  /** Its details are showing in the card. */
  current?: boolean;
}

function tileClass(base: string, { service, selecting, selected, current }: TileProps) {
  const muted = selecting ? !pickable(service) : !launchTarget(service);
  // In select mode only what can't be picked is dimmed, so a stopped app you can start looks pickable.
  const off = !selecting && !isRunning(service) && !isWorking(service) && !service.backing_up;
  return `${base}${muted ? ' tile-muted' : ''}${off ? ' is-off' : ''}${selecting ? ' is-selecting' : ''}${selected ? ' is-selected' : ''}${current ? ' is-current' : ''}`;
}

/** Running needs no mark; anything else shows as a dot on the icon's corner, so every tile is the same size. */
function StateDot({ service }: { service: Service }) {
  if (isRunning(service) && !service.backing_up) return null;
  return (
    <StateMark state={service.display_state} tone={service.backing_up ? 'blue' : stateTone(service.display_state)} />
  );
}

/** A tile opens the app's quick panel; the panel's Open button opens the app itself. */
function LauncherTile(props: TileProps) {
  const { service, assistant, onOpen, selecting, selected } = props;
  return (
    <button
      type="button"
      className={tileClass('tile', props)}
      aria-label={`${service.name}: ${statusText(service)}`}
      title={isRunning(service) ? undefined : isAsleep(service) ? asleepTitle(service) : statusText(service)}
      aria-pressed={selecting ? selected : props.current}
      disabled={selecting && !pickable(service)}
      onClick={onOpen}
    >
      <span className="tile-icon">
        <AppIcon id={service.id} size="lg" />
        <StateDot service={service} />
      </span>
      <span className="tile-name">{service.name}</span>
      {selected ? <Check className="tile-check" aria-hidden="true" /> : <ChatMark assistant={assistant} />}
    </button>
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
 * Installed apps in sections: everyday apps by category, the stacks that only work together
 * (with how many of each are running), then Automation, AI and Backups & system. Picking a tile
 * shows its details in a card beside the tiles (at the bottom on a phone), never a pop-up.
 * A folded section is its heading alone: the name and how many of its apps are running.
 *
 * ``listRow``: show each section's apps as rows instead of tiles.
 * ``selection``: select mode kept by the page, which shows its own Select button (``SelectToggle``);
 * without it the stacks keep their own and show the button in a title row.
 */
export function AppStacks({
  services,
  title,
  listRow,
  selection: shared,
}: {
  services: Service[];
  title?: string;
  listRow?: (service: Service) => ReactNode;
  selection?: AppSelection;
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
    if (selection.selecting) return selection.toggle(id);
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
  const showCard = !listRow && !selection.selecting;
  return (
    <>
      {(title || !shared) && (
        <div className="section-title">
          {title ? <h2 id="apps-heading">{title}</h2> : <span />}
          {!shared && <SelectToggle selection={selection} services={services} />}
        </div>
      )}
      <div className={`stacks-layout${showCard ? ' has-card' : ''}${selected && showCard ? ' has-pick' : ''}`}>
        <div className={`launcher-groups${selection.selecting ? ' is-selecting' : ''}${listRow ? ' is-list' : ''}`}>
          {sections.map((section) => {
            const { id, label, apps, stack } = section;
            // Select mode is mostly for starting stopped apps, so every section shows its apps meanwhile.
            const unfolded = selection.selecting || !isFolded(section);
            const choices = apps.filter(pickable).map((service) => service.id);
            const allPicked = choices.length > 0 && choices.every((app) => selection.picked.some((s) => s.id === app));
            const summary = sectionSummary(section);
            const stopped = apps.filter((service) => service.display_state === 'stopped').length;
            // Every section gets a row of its own, unless Settings > Appearance chose Compact: then a
            // small category can share one (lists, stacks and backstage sections still never do).
            const wide = width === 'full' || Boolean(listRow) || stack || section.foldedByDefault || apps.length > 4;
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
                      onClick={() => toggleFolded(section)}
                    >
                      <ChevronDown />
                      {label}
                    </button>
                  </h2>
                  {(summary.count || summary.detail || stopped > 0) && (
                    <span className={`launcher-summary tone-${summary.tone}`}>
                      {summary.count && <span className="launcher-count">{summary.count}</span>}
                      {summary.count && summary.detail && ' · '}
                      {summary.detail && <span className="launcher-detail">{summary.detail}</span>}
                      {!summary.count && !summary.detail && `${stopped} stopped`}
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
                        onOpen={() =>
                          isAsleep(service) && !selection.selecting ? void wakeApp(service) : open(service.id)
                        }
                        selecting={selection.selecting}
                        selected={selection.picked.some((item) => item.id === service.id)}
                        current={showCard && service.id === panel}
                      />
                    ))}
                  </div>
                ) : null}
              </section>
            );
          })}
        </div>
        {showCard &&
          (selected ? (
            <AppDetailsCard key={selected.id} service={selected} onClose={close} />
          ) : (
            <AppsSummaryCard services={services} onPick={setPanel} />
          ))}
      </div>
      {selection.selecting && <SelectionBar picked={selection.picked} onDone={selection.finish} />}
    </>
  );
}
