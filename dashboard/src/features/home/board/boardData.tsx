import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { api, type HomeBoardData, type HomeWidget, type HomeWidgetData, type HomeWidgetOwn } from '../../../api';
import { useApi } from '../../../lib/useApi';
import { boardPath } from './useBoard';

export const dataPath = (kind: string) => `/api/v1/home/widgets/${encodeURIComponent(kind)}/data`;

const key = (settings: unknown) => JSON.stringify(settings ?? {});

/** Ask the source again now, skipping what Mu3Lab keeps between refreshes, and wait for its answer. */
export async function refreshWidget(widget: Pick<HomeWidget, 'kind' | 'settings'>) {
  await api<HomeWidgetData>(`${dataPath(widget.kind)}?fresh=1&settings=${encodeURIComponent(key(widget.settings))}`);
}

// How often the board asks for its widgets' data. Each widget's data is kept on the server for its own
// time (an app widget's refresh_seconds, a minute for stocks), so most answers come straight from there.
const EVERY = 30_000;
// The server never keeps the board waiting for an app: it sends what it knows and reads what is out of
// date behind it. The board asks again soon for those, then less and less often for a slow app.
const SOON = [700, 1_000, 2_000, 4_000, 8_000];

interface BoardDataValue {
  data: HomeBoardData | null;
  error: string;
  /** Answered since Home was opened; before that, ``data`` is what this device remembers. */
  live: boolean;
  reload: () => Promise<unknown>;
  /** The settings each widget's data was read with: the saved board's. */
  saved: ReadonlyMap<string, string>;
}

const BoardData = createContext<BoardDataValue | null>(null);

/**
 * Every widget's data on the board, in one request: the board refreshes together, and a hidden tab
 * asks for nothing. A widget whose settings were changed but not saved yet asks for its own until the
 * board is saved.
 */
export function BoardDataProvider({
  tab,
  widgets,
  children,
}: {
  tab: string;
  /** The board as saved (not the arrangement being edited). */
  widgets: readonly HomeWidget[];
  children: ReactNode;
}) {
  const path = boardPath('board/data', '', tab);
  // How many answers in a row still had something being read again.
  const [asked, setAsked] = useState<{ data: HomeBoardData | null; soon: number }>({ data: null, soon: 0 });
  const { data, error, at, reload } = useApi<HomeBoardData>(path, {
    interval: asked.soon ? SOON[Math.min(asked.soon, SOON.length) - 1] : EVERY,
  });
  if (asked.data !== data) {
    const waiting = Object.values(data?.widgets ?? {}).some((widget) => widget.refreshing);
    setAsked({ data, soon: waiting ? asked.soon + 1 : 0 });
  }
  const [opened] = useState(() => Date.now());
  const saved = useMemo(() => {
    const found = new Map<string, string>();
    for (const widget of widgets) {
      found.set(widget.id, key(widget.settings));
      for (const child of widget.children ?? []) found.set(child.id, key(child.settings));
    }
    return found;
  }, [widgets]);
  // Widgets were added, or saved with other settings: their data is read at once, not at the next refresh.
  const wanted = useMemo(() => [...saved].map(([id, settings]) => `${id}=${settings}`).join('|'), [saved]);
  const first = useRef(true);
  const latest = useRef(reload);
  useLayoutEffect(() => {
    latest.current = reload;
  });
  useEffect(() => {
    if (first.current) first.current = false;
    else void latest.current();
  }, [wanted]);
  const live = at >= opened;
  const value = useMemo(() => ({ data, error, live, reload, saved }), [data, error, live, reload, saved]);
  return <BoardData.Provider value={value}>{children}</BoardData.Provider>;
}

/** In the Add gallery: each kind's last known figures, so no preview asks an app for anything. */
export const PreviewData = createContext<Record<string, HomeWidgetData> | null>(null);

/** What a widget's card shows about its data: how old it is, whether new is coming, and asking again. */
export interface WidgetReport {
  /** When what it shows was read (milliseconds); 0 for nothing to say. */
  at: number;
  refreshing: boolean;
  refresh?: () => Promise<unknown>;
}

export const ReportContext = createContext<((report: WidgetReport) => void) | null>(null);

/** Tell the widget's card about its data (the card draws "4 min ago" and offers Refresh). */
export function useReport({ at, refreshing, refresh }: WidgetReport) {
  const report = useContext(ReportContext);
  const latest = useRef(refresh);
  useLayoutEffect(() => {
    latest.current = refresh;
  });
  const refreshable = Boolean(refresh);
  useEffect(() => {
    report?.({
      at,
      refreshing,
      refresh: refreshable ? () => latest.current?.() ?? Promise.resolve() : undefined,
    });
  }, [report, at, refreshing, refreshable]);
}

/**
 * One widget's data: from the board's, when the board read it with these settings; otherwise (a
 * widget being set up, or not saved yet) asked for on its own. ``reload`` asks the source again and
 * waits for it, so what a person just did in the widget shows.
 */
export function useWidgetData(widget: HomeWidget, refreshSeconds = 300, enabled = true) {
  const board = useContext(BoardData);
  const preview = useContext(PreviewData);
  const settings = key(widget.settings);
  const fromBoard = !preview && Boolean(board && board.saved.get(widget.id) === settings);
  const shared = fromBoard ? board?.data?.widgets?.[widget.id] : undefined;
  const own = useApi<HomeWidgetData>(
    preview || fromBoard || !enabled ? null : `${dataPath(widget.kind)}?settings=${encodeURIComponent(settings)}`,
    { interval: refreshSeconds * 1000 },
  );
  const reloadShared = board?.reload;
  const reloadOwn = own.reload;
  const { kind } = widget;
  const reload = useCallback(async (): Promise<unknown> => {
    await refreshWidget({ kind, settings: JSON.parse(settings) as HomeWidget['settings'] }).catch(() => undefined);
    return fromBoard && reloadShared ? reloadShared() : reloadOwn();
  }, [kind, settings, fromBoard, reloadShared, reloadOwn]);
  const data = preview
    ? (preview[kind] ?? null)
    : fromBoard
      ? // Nothing known yet: the widget draws its placeholder, as while a request is on its way.
        shared && shared.state !== 'loading'
        ? shared
        : null
      : own.data;
  // Remembered from an earlier visit until the server has answered: shown, but not to be written over.
  const refreshing = fromBoard ? !board?.live || Boolean(shared?.refreshing) : false;
  const known = Boolean(data && (data.state === 'ok' || data.saved));
  useReport({
    at: known ? (data?.updated_at ?? 0) * 1000 : 0,
    refreshing: refreshing && known,
    refresh: enabled && !preview ? reload : undefined,
  });
  return {
    data,
    error: fromBoard
      ? // The board's own request failing, or (rarely) this widget missing from its answer.
        board?.error || (board?.live && board.data && !shared ? 'This widget has no data yet.' : '')
      : own.error,
    refreshing,
    reload,
  };
}

/**
 * A Mu3Lab widget's own data (weather, stocks, news): what it draws, or why there is none. ``enabled``
 * false while the widget still needs a setting (it says so itself, without asking the server).
 */
export function useOwnData<K extends keyof HomeWidgetOwn>(
  widget: HomeWidget,
  name: K,
  refreshSeconds: number,
  enabled = true,
) {
  const { data, error } = useWidgetData(widget, refreshSeconds, enabled);
  const value = (data?.own?.[name] ?? null) as NonNullable<HomeWidgetOwn[K]> | null;
  return {
    data: value,
    error: value ? '' : data && data.state !== 'ok' ? data.detail : error,
    // The last answer, kept while the service could not give a new one.
    saved: Boolean(data?.saved),
  };
}
