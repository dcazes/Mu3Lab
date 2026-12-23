import {
  ArrowLeftRight,
  Bookmark,
  CalendarDays,
  Cctv,
  Clock,
  CloudSun,
  Gauge,
  Group,
  LayoutGrid,
  ToggleRight,
  Workflow,
  Mic,
  Monitor,
  AudioLines,
  type LucideIcon,
  MessageCircle,
  Newspaper,
  Server,
  Search,
  Thermometer,
  Timer,
  TrendingUp,
  TrendingUpDown,
} from 'lucide-react';
import type { ComponentType } from 'react';
import type { HomeWidget, HomeWidgetKind } from '../../../api';
import { AppIcon } from '../../../components/AppIcon';
import { AppWidget, KeySettings } from './AppWidget';
import { AppsWidget } from './AppsWidget';
import { AskWidget } from './AskWidget';
import { CalendarWidget } from './CalendarWidget';
import { CameraWidget, CameraWidgetSettings } from './CameraWidget';
import { SearchWidget } from './SearchWidget';
import { StocksWidget } from './StocksWidget';
import { ThermostatWidget } from './ThermostatWidget';
import { WeatherWidget } from './WeatherWidget';
import { ClockWidget } from './ClockWidget';
import { BookmarksWidget } from './BookmarksWidget';
import { ComputerWidget } from './ComputerWidget';
import { ConvertWidget } from './ConvertWidget';
import { RssWidget } from './RssWidget';
import { MachineWidget } from './MachineWidget';
import { ResourcesWidget } from './ResourcesWidget';
import { MoversWidget } from './MoversWidget';
import { NotesSettings, NotesWidget } from './NotesWidget';
import { JournalWidget } from './JournalWidget';
import { DreamsWidget } from './DreamsWidget';
import { BudgetWidget } from './BudgetWidget';
import { PlayerWidget } from './PlayerWidget';
import { PomodoroWidget } from './PomodoroWidget';
import { AutomationsWidget } from './AutomationsWidget';
import { AppSwitchesWidget, AppSwitchesSettings } from './AppSwitchesWidget';
import { DictateWidget } from './DictateWidget';
import { TalkWidget } from './TalkWidget';
import { SlideshowSettings, SlideshowWidget } from './SlideshowWidget';

export interface WidgetProps {
  widget: HomeWidget;
  /** Its kind as the server describes it: sizes, settings fields, an app widget's details. */
  kind?: HomeWidgetKind;
  /** Open this widget's settings (switching to edit mode), for a widget not set up yet. */
  onConfigure: () => void;
  /** Save some of its settings outside edit mode (a quick choice on the widget itself). */
  onSetting?: (patch: Record<string, unknown>) => void;
}

export interface SettingsProps {
  widget: HomeWidget;
  onChange: (settings: object) => void;
}

export interface WidgetInfo {
  title: string;
  description: string;
  icon: LucideIcon | ComponentType<{ className?: string }>;
  /** The solid tile behind the icon (Mu3Lab's own; an app's icon brings its own). */
  colour?: string;
  Component: ComponentType<WidgetProps>;
  /** Settings of its own, after the ones its kind declares (FieldsForm): a picker that needs the app. */
  Settings?: ComponentType<SettingsProps>;
  /** Open the settings as soon as it is added (default: whenever it has settings). */
  setUpOnAdd?: boolean;
  /** Where its title links to, when it has a page of its own. */
  to?: string;
  /** An app's widget: its title opens the app, and the Add list groups it under the app. */
  appId?: string;
  appName?: string;
}

/** Mu3Lab's own widgets; apps add theirs (``widgetInfo``). */
export const WIDGETS: Record<string, WidgetInfo> = {
  weather: {
    title: 'Weather',
    colour: '#3a7bf0',
    description: 'Now and the next few days, for a place you choose.',
    icon: CloudSun,
    Component: WeatherWidget,
  },
  calendar: {
    title: 'Calendar',
    colour: '#cf4a2f',
    description: 'Your upcoming events, from the same calendar as the Calendar page.',
    icon: CalendarDays,
    Component: CalendarWidget,
    to: '/calendar',
  },
  ask: {
    title: 'Ask',
    colour: '#5e6ad2',
    description: 'A quick question to the Mu3Lab assistant, answered right here.',
    icon: MessageCircle,
    Component: AskWidget,
  },
  search: {
    title: 'Search',
    colour: '#0e8f8a',
    description: 'A private web search, or Firecrawl to read a page or search deeper.',
    icon: Search,
    Component: SearchWidget,
  },
  apps: {
    title: 'Apps',
    colour: '#4b5575',
    description: 'How many apps are running, with the running ones a click away.',
    icon: LayoutGrid,
    Component: AppsWidget,
    to: '/apps',
  },
  stocks: {
    title: 'Stocks',
    colour: '#1b8a52',
    description: 'Prices and today’s change for the tickers you follow (Yahoo Finance).',
    icon: TrendingUp,
    Component: StocksWidget,
  },
  thermostat: {
    title: 'Thermostat',
    colour: '#c8551b',
    description: 'The temperature at home. Administrators can change it.',
    icon: Thermometer,
    Component: ThermostatWidget,
  },
  automations: {
    title: 'Automations',
    colour: '#7a4fd0',
    description: 'Send a photo to be filed in the right apps, and add or skip what your automations found.',
    icon: Workflow,
    Component: AutomationsWidget,
    setUpOnAdd: false,
    to: '/settings/automations',
  },
  'app-switches': {
    title: 'App switches',
    colour: '#4b5575',
    description: 'Start and stop apps from Home, with a switch for each (administrators only).',
    icon: ToggleRight,
    Component: AppSwitchesWidget,
    Settings: AppSwitchesSettings,
    setUpOnAdd: false,
  },
  dictate: {
    title: 'Dictate',
    colour: '#c2417a',
    description: 'Speak and it writes it down, to copy, add to your journal or a note, or ask the assistant.',
    icon: Mic,
    Component: DictateWidget,
    setUpOnAdd: false,
  },
  talk: {
    title: 'Talk',
    colour: '#7a4fd0',
    description: 'A voice conversation with the assistant right here, with captions as you both speak.',
    icon: AudioLines,
    Component: TalkWidget,
    setUpOnAdd: false,
  },
  pomodoro: {
    title: 'Pomodoro',
    colour: '#cf3f3f',
    description: 'A focus timer: work, then a short break, and a longer one every few rounds.',
    icon: Timer,
    Component: PomodoroWidget,
    setUpOnAdd: false,
  },
  group: {
    title: 'Group',
    colour: '#4b5575',
    description: 'A titled box that keeps several widgets together. Drag widgets into it; they move with it.',
    icon: Group,
    Component: () => null,
  },
  clock: {
    title: 'Clock',
    colour: '#2f3a56',
    description: 'The time here, and in up to six other places.',
    icon: Clock,
    Component: ClockWidget,
    setUpOnAdd: false,
  },
  bookmarks: {
    title: 'Links',
    colour: '#b0720f',
    description: 'Your bookmarks as tiles or a list, a click away.',
    icon: Bookmark,
    Component: BookmarksWidget,
  },
  convert: {
    title: 'Convert',
    colour: '#0e8f8a',
    description: 'Quick conversions: length, weight, temperature, cooking, and currency at today’s rates.',
    icon: ArrowLeftRight,
    Component: ConvertWidget,
    setUpOnAdd: false,
  },
  rss: {
    title: 'News',
    colour: '#c8551b',
    description: 'The newest stories from the news feeds (RSS or Atom) you choose.',
    icon: Newspaper,
    Component: RssWidget,
  },
  resources: {
    title: 'Resources',
    colour: '#1d78c1',
    description: 'A computer’s processor, memory, graphics memory and drives at a glance.',
    icon: Gauge,
    Component: ResourcesWidget,
  },
  machine: {
    title: 'Machine',
    colour: '#1d78c1',
    description: 'How this board’s machine is doing, with a button to wake it when it is asleep (administrators only).',
    icon: Server,
    Component: MachineWidget,
  },
  computer: {
    title: 'Computer heading',
    colour: '#1d78c1',
    description: 'A heading for the widgets of one computer: whether it is awake, and a button to wake it.',
    icon: Monitor,
    Component: ComputerWidget,
    setUpOnAdd: false,
  },
  movers: {
    title: 'Top movers',
    colour: '#1b8a52',
    description: 'A ticker of today’s biggest stock gainers, losers or most traded, or your own tickers.',
    icon: TrendingUpDown,
    Component: MoversWidget,
    setUpOnAdd: false,
  },
  camera: {
    title: 'Front door',
    colour: '#2f3a56',
    description: 'The front-door camera, live (administrators only). Adding it sets up what it needs.',
    icon: Cctv,
    Component: CameraWidget,
    Settings: CameraWidgetSettings,
  },
};

const fromApps = new Map<string, WidgetInfo>();

// App widgets drawn their own way (manifest ``view``); the rest show figures and a list.
const VIEWS: Partial<Record<string, ComponentType<WidgetProps & { kind?: HomeWidgetKind }>>> = {
  notes: NotesWidget,
  slideshow: SlideshowWidget,
  journal: JournalWidget,
  dreams: DreamsWidget,
  budget: BudgetWidget,
  player: PlayerWidget,
};

/**
 * What the board needs to draw any widget: Mu3Lab's own from ``WIDGETS``, an app's from what the
 * server says about it (``kinds``). Kept per kind, so each keeps one component and one icon.
 */
export function widgetInfo(kind: string, kinds: readonly HomeWidgetKind[]): WidgetInfo {
  const own = WIDGETS[kind];
  if (own) return own;
  const entry = kinds.find((item) => item.kind === kind);
  const key = `${kind}|${entry?.title ?? ''}|${entry?.refresh_seconds ?? ''}|${entry?.view ?? ''}`;
  const known = fromApps.get(key);
  if (known) return known;
  const appId = entry?.app_id ?? kind.split(':')[0];
  const info: WidgetInfo = {
    title: entry?.title ?? 'App widget',
    description: entry?.description ?? '',
    icon: function Icon({ className }: { className?: string }) {
      return (
        <span className={className}>
          <AppIcon id={appId} size="sm" />
        </span>
      );
    },
    Component: (() => {
      const View = entry?.view ? VIEWS[entry.view] : undefined;
      return View
        ? function Widget(props: WidgetProps) {
            return <View {...props} kind={entry} />;
          }
        : function Widget(props: WidgetProps) {
            return <AppWidget {...props} kind={entry} />;
          };
    })(),
    Settings:
      entry?.view === 'notes'
        ? NotesSettings
        : entry?.view === 'slideshow'
          ? SlideshowSettings
          : entry?.key_label
            ? function Settings(props: SettingsProps) {
                return <KeySettings {...props} kind={entry} />;
              }
            : undefined,
    // A widget that takes a key, or a view that needs a choice (which document), opens its settings when added.
    setUpOnAdd: Boolean(entry?.key_label) || entry?.view === 'notes',
    appId,
    appName: entry?.app_name ?? undefined,
  };
  fromApps.set(key, info);
  return info;
}
