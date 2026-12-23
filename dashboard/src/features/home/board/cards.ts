import { createContext, type KeyboardEvent, useContext, useState } from 'react';
import type { HomeWidget } from '../../../api';
import { useAppearance } from '../../../lib/theme';
import type { Board } from './useBoard';

/** What every widget card needs from the board, shared so a change reaches cells without rebuilding the grid. */
export interface CardContext {
  board: Board;
  /** The widget whose settings are open. */
  picked?: string;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
}

export const Cards = createContext<CardContext | null>(null);

/** One grid row's height and the gap between widgets, from the person's density (Settings > Appearance). */
export function useSpacing() {
  const { row, gap } = useAppearance().resolved.spacing;
  return { row, gap };
}

/** How tall a widget `rows` tall is, gaps between its rows included. */
export const heightOf = (rows: number, row: number, gap: number) => rows * row + (rows - 1) * gap;

// Kinds one board needs only once; the rest (two places' weather, two watchlists) can repeat.
export const ONCE = new Set(['apps', 'ask']);

/**
 * A choice made right in a widget (the chat Ask uses, Search's mode), kept in its settings on the
 * board, so it follows the person to every device. A preview (the Add list) keeps it only for now.
 */
export function useWidgetSetting<T>(widget: HomeWidget, key: string, fallback: T) {
  const context = useContext(Cards);
  const [local, setLocal] = useState<T | undefined>(undefined);
  const stored = (widget.settings as Record<string, unknown> | undefined)?.[key] as T | undefined;
  const value = (context ? stored : local) ?? fallback;
  const set = (next: T) => {
    if (context) context.board.setSetting(widget.id, { [key]: next });
    else setLocal(next);
  };
  return [value, set] as const;
}
