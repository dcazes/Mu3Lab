import { ChevronRight, Trash2, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { HomeWidget } from '../../../api';
import { Button } from '../../../components/Button';
import { Segmented } from '../../../components/Segmented';
import { FieldsForm, SwitchRow } from './fields';
import { sizesOf } from './sizes';
import { type Board, groupTitle, isGroup, locate } from './useBoard';
import { removeWidget } from './WidgetCard';
import { widgetInfo } from './widgets';

// A widget's own tint: the same colours a group takes.
const TINTS: [NonNullable<HomeWidget['tint']>, string][] = [
  ['', 'None'],
  ['blue', 'Blue'],
  ['green', 'Green'],
  ['amber', 'Amber'],
  ['red', 'Red'],
  ['violet', 'Violet'],
  ['teal', 'Teal'],
  ['pink', 'Pink'],
];

/** The widget itself, found on the page (the grid draws it, not this file). */
const cardOf = (id: string) => document.querySelector<HTMLElement>(`[data-widget-id="${CSS.escape(id)}"]`);

/**
 * One widget's settings, at the side of the page (from the bottom on a phone), so the widget stays in
 * view and shows each change as it is made. What the widget shows comes first; its name, colour and
 * style are folded at the end. Changes are saved as they are made, or with Done while arranging.
 */
export function SettingsPanel({ board, widget, onClose }: { board: Board; widget: HomeWidget; onClose: () => void }) {
  const panel = useRef<HTMLElement>(null);
  const [looks, setLooks] = useState(false);
  const info = widgetInfo(widget.kind, board.kinds);
  const kind = board.kindOf(widget.kind);
  const group = isGroup(widget);
  const Settings = group ? undefined : info.Settings;
  const name = group ? groupTitle(widget) : widget.title || info.title;
  const within = locate(board.widgets, widget.id)?.group;
  const sizes =
    kind && !group ? sizesOf(kind, within ? Math.min(board.columns, within.w) : board.columns, board.base) : [];
  const size = sizes.find((item) => item.w === widget.w && item.h === widget.h)?.label ?? '';
  const change = (settings: object) => board.update(widget.id, { settings: settings as HomeWidget['settings'] });

  // The panel takes the focus as it opens, brings its widget into view, and Escape gives both back.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    const element = panel.current;
    cardOf(widget.id)?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
    element?.focus({ preventScroll: true });
    const key = (event: KeyboardEvent) => {
      // An open list or dialog closes on its own first.
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if ((event.target as Element).closest?.('.picker-list, dialog')) return;
      onClose();
    };
    document.addEventListener('keydown', key);
    return () => {
      document.removeEventListener('keydown', key);
      if (!element?.contains(document.activeElement) && document.activeElement !== document.body) return;
      (opener?.isConnected ? opener : cardOf(widget.id)?.querySelector<HTMLElement>('.widget-tool'))?.focus();
    };
  }, [widget.id, onClose]);

  return createPortal(
    <section ref={panel} className="board-settings" role="dialog" aria-label={`${name} settings`} tabIndex={-1}>
      <header className="board-settings-head">
        <h2>{name}</h2>
        <button type="button" className="widget-tool" aria-label="Close" onClick={onClose}>
          <X />
        </button>
      </header>
      <div className="board-settings-body">
        <FieldsForm widget={widget} kind={kind} onChange={change} />
        {Settings && <Settings widget={widget} onChange={change} />}
        {sizes.length > 1 && (
          <div className="widget-setting board-settings-size">
            <span className="widget-setting-label">Size</span>
            <Segmented
              label="Size"
              value={size}
              options={sizes.map(({ label }) => ({ value: label, label }))}
              onChange={(label) => {
                const chosen = sizes.find((item) => item.label === label);
                if (chosen) board.resize(widget.id, chosen);
              }}
            />
            {!size && <p className="muted widget-setting-hint">A size of your own, dragged while arranging.</p>}
          </div>
        )}
        <SwitchRow
          label="Show on phone"
          checked={!widget.hide_on_phone}
          onChange={(checked) => board.update(widget.id, { hide_on_phone: !checked })}
        />
        {!group && (
          <div className="board-settings-look">
            <button type="button" aria-expanded={looks} onClick={() => setLooks(!looks)}>
              Name, colour and style
              <ChevronRight aria-hidden />
            </button>
            {looks && (
              <>
                <label className="widget-setting">
                  <span className="widget-setting-label">Name</span>
                  <input
                    className="widget-input"
                    maxLength={40}
                    value={widget.title ?? ''}
                    placeholder={info.title}
                    onChange={(event) => board.update(widget.id, { title: event.target.value })}
                  />
                </label>
                <SwitchRow
                  label="Show the name"
                  hint="Off: the widget shows only its contents."
                  checked={!widget.hide_title}
                  onChange={(checked) => board.update(widget.id, { hide_title: !checked })}
                />
                <div className="widget-setting">
                  <span className="widget-setting-label">Colour</span>
                  <div className="tint-choices" role="radiogroup" aria-label="Colour">
                    {TINTS.map(([value, label]) => (
                      <button
                        key={value || 'none'}
                        type="button"
                        role="radio"
                        aria-checked={(widget.tint ?? '') === value}
                        aria-label={label}
                        title={label}
                        data-colour={value || undefined}
                        className="tint-choice"
                        onClick={() => board.update(widget.id, { tint: value })}
                      />
                    ))}
                  </div>
                </div>
                <div className="widget-setting">
                  <span className="widget-setting-label">Style</span>
                  <Segmented
                    label="Style"
                    value={widget.style ?? ''}
                    options={[
                      { value: '', label: 'Card' },
                      { value: 'tinted', label: 'Tinted' },
                      { value: 'plain', label: 'Plain' },
                    ]}
                    onChange={(style) => board.update(widget.id, { style })}
                  />
                </div>
              </>
            )}
          </div>
        )}
      </div>
      <footer className="board-settings-foot">
        <Button
          variant="ghost"
          icon={Trash2}
          className="danger-text"
          onClick={() => {
            onClose();
            removeWidget(board, widget.id, name);
          }}
        >
          {group ? 'Remove the group' : 'Remove'}
        </Button>
        <Button variant="primary" onClick={onClose}>
          Done
        </Button>
      </footer>
    </section>,
    document.body,
  );
}
