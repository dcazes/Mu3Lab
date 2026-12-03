import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
} from 'react';
import { api, type HomeBoardData, type HomeWidget, type HomeWidgetData, type HomeWidgetOwn } from '../../../api';
import { useApi } from '../../../lib/useApi';
import { machineQuery, useMachine } from '../../../state/dashboard';
import { boardPath } from './useBoard';

export const dataPath = (kind: string) => `/api/v1/home/widgets/${encodeURIComponent(kind)}/data`;

/** Ask again now, skipping the data Mu3Lab keeps between refreshes. */
export async function refreshWidget(kind: string) {
  await api<HomeWidgetData>(`${dataPath(kind)}?fresh=1`);
}

// How often the board asks for its widgets' data. Each widget's data is kept on the server for its own
// time (an app widget's refresh_seconds, a minute for stocks), so most answers come straight from there.
const EVERY = 30_000;

interface BoardDataValue {
  data: HomeBoardData | null;
  error: string;
  reload: () => Promise<unknown>;
  /** The settings each widget's data was read with: the saved board's. */
  saved: ReadonlyMap<string, string>;
}

const BoardData = createContext<BoardDataValue | null>(null);

const key = (settings: unknown) => JSON.stringify(settings ?? {});

/**
 * Every widget's data on the board, in one request: the board refreshes together, and a hidden tab
 * asks for nothing. A widget whose settings were changed but not saved yet (while arranging) asks
 * for its own until the board is saved.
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
  const path = boardPath('board/data', machineQuery(useMachine().current), tab);
  const { data, error, reload } = useApi<HomeBoardData>(path, { interval: EVERY });
  const saved = useMemo(() => {
    const found = new Map<string, string>();
    for (const widget of widgets) {
      found.set(widget.id, key(widget.settings));
      for (const child of widget.children ?? []) found.set(child.id, key(child.settings));
    }
    return found;
  }, [widgets]);
  // The board was saved with other settings: its data is read again at once, not at the next refresh.
  const first = useRef(true);
  const latest = useRef(reload);
  useLayoutEffect(() => {
    latest.current = reload;
  });
  useEffect(() => {
    if (first.current) first.current = false;
    else void latest.current();
  }, [saved]);
  const value = useMemo(() => ({ data, error, reload, saved }), [data, error, reload, saved]);
  return <BoardData.Provider value={value}>{children}</BoardData.Provider>;
}

export function useBoardData() {
  return useContext(BoardData);
}

/**
 * One widget's data: from the board's, when the board read it with these settings; otherwise (a
 * widget being set up, a preview in the Add list) asked for on its own.
 */
export function useWidgetData(widget: HomeWidget, refreshSeconds = 300, enabled = true) {
  const board = useContext(BoardData);
  const settings = key(widget.settings);
  const fromBoard = Boolean(board && board.saved.get(widget.id) === settings);
  const shared = fromBoard ? board?.data?.widgets?.[widget.id] : undefined;
  const own = useApi<HomeWidgetData>(
    fromBoard || !enabled ? null : `${dataPath(widget.kind)}?settings=${encodeURIComponent(settings)}`,
    { interval: refreshSeconds * 1000 },
  );
  const reloadShared = board?.reload;
  const reloadOwn = own.reload;
  const reload = useCallback(
    async (): Promise<unknown> => (fromBoard && reloadShared ? reloadShared() : reloadOwn()),
    [fromBoard, reloadShared, reloadOwn],
  );
  if (fromBoard)
    return {
      data: shared ?? null,
      // The board's own request failing, or (rarely) this widget missing from its answer.
      error: board?.error || (board?.data && !shared ? 'This widget has no data yet.' : ''),
      reload,
    };
  return { data: own.data, error: own.error, reload };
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
