import { Copy, ExternalLink, GripVertical, RefreshCw, Settings2, Share2, Smartphone, X } from 'lucide-react';
import { Component, type CSSProperties, type ErrorInfo, type KeyboardEvent, type ReactNode, useState } from 'react';
import type { HomeWidget } from '../../../api';
import { Menu, type MenuItem } from '../../../components/Menu';
import { Link, navigate } from '../../../lib/router';
import { launchTarget } from '../../../lib/services';
import { reportClientError } from '../../../shell/PageBoundary';
import { useDashboard } from '../../../state/dashboard';
import { refreshWidget, useBoardData } from './boardData';
import { heightOf, ONCE, useSpacing } from './cards';
import { BoxContext, useMeasured } from './size';
import type { Board } from './useBoard';
import { widgetInfo } from './widgets';

/** One widget failing (bad data from outside, a bug) blanks that widget, never the whole Home page. */
export class WidgetBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Home widget failed', error, info.componentStack);
    reportClientError('/ (a Home widget)', error, info.componentStack || '');
  }

  render() {
    return this.state.failed ? (
      <p className="widget-error">This widget hit a problem. Reload the page to try again.</p>
    ) : (
      this.props.children
    );
  }
}

/** The gear that opens a widget's (or a group's) settings in edit mode. */
export function SettingsGear({
  widget,
  title,
  current,
  onPick,
}: {
  widget: HomeWidget;
  title: string;
  current: boolean;
  onPick: (id: string) => void;
}) {
  return (
    <button
      type="button"
      className="widget-tool"
      aria-label={`${title} settings`}
      aria-haspopup="dialog"
      aria-expanded={current}
      data-settings-for={widget.id}
      onClick={() => onPick(widget.id)}
    >
      <Settings2 />
    </button>
  );
}

/** The small phone mark on a widget left off the phone's board (edit mode only). */
export function PhoneFlag() {
  return (
    <span className="widget-flag" title="Hidden on phone">
      <Smartphone aria-hidden />
      <span className="sr-only">Hidden on phone</span>
    </span>
  );
}

/** The handle that moves a widget in edit mode; arrow keys move it too. */
export function Grip({
  title,
  hint,
  onKeyDown,
}: {
  title: string;
  hint: string;
  onKeyDown: (event: KeyboardEvent) => void;
}) {
  return (
    <span
      role="button"
      tabIndex={0}
      className="widget-grip"
      aria-label={`Move ${title}`}
      title={hint}
      onKeyDown={onKeyDown}
    >
      <GripVertical />
    </span>
  );
}

export function WidgetCard({
  widget,
  board,
  current,
  stacked,
  onPick,
  onConfigure,
  onKeys,
}: {
  widget: HomeWidget;
  board: Board;
  current: boolean;
  stacked: boolean;
  onPick: (id: string) => void;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
}) {
  const info = widgetInfo(widget.kind, board.kinds);
  const kind = board.kindOf(widget.kind);
  const { editing } = board;
  const Icon = info.icon;
  const [body, box] = useMeasured<HTMLDivElement>();
  const { row, gap } = useSpacing();
  const service = useDashboard().data.services.services.find((item) => item.id === info.appId);
  const open = service ? launchTarget(service) : null;
  const shared = useBoardData();
  // Refresh asks the source again and redraws; a new key remounts the widget, so it loads afresh.
  const [round, setRound] = useState(0);
  const refresh = () =>
    void refreshWidget(widget.kind)
      .catch(() => undefined)
      .then(() => shared?.reload())
      .then(() => setRound((count) => count + 1));
  const menu: MenuItem[] = editing
    ? ONCE.has(widget.kind)
      ? []
      : [{ label: 'Duplicate', icon: Copy, onSelect: () => board.duplicate(widget.id) }]
    : [
        ...(kind?.reads ? [{ label: 'Refresh', icon: RefreshCw, onSelect: refresh }] : []),
        ...(open
          ? [
              {
                label: `Open ${info.appName ?? 'app'}`,
                icon: ExternalLink,
                onSelect: () => window.open(open.url, '_blank', 'noopener'),
              },
            ]
          : []),
        // Nextcloud's files go to people outside the household from Sharing.
        ...(open && info.appId === 'nextcloud'
          ? [{ label: 'Share outside…', icon: Share2, onSelect: () => navigate('/people/send') }]
          : []),
      ];
  // The person's own name for it, and its title bar left out outside edit mode.
  const title = widget.title || info.title;
  const untitled = Boolean(widget.hide_title) && !editing;
  // One row tall: the title sits beside the contents, which would have no room under it.
  const oneRow = widget.h === 1;
  const classes = [
    'widget',
    editing && 'is-editing',
    current && 'is-current',
    untitled && 'is-untitled',
    oneRow && 'is-one-row',
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <article
      className={classes}
      data-widget-id={widget.id}
      data-colour={widget.tint || undefined}
      data-look={widget.style || undefined}
      // Stacked on a phone, the widget is as tall as its rows would be.
      style={stacked ? ({ height: heightOf(widget.h, row, gap) } as CSSProperties) : undefined}
      aria-label={title}
    >
      {/* In edit mode the whole title bar is the handle that moves the widget. */}
      {!untitled && (
        <header className="widget-head">
          {editing && !stacked && (
            <Grip
              title={title}
              hint="Drag the title bar to move. Arrow keys move it; Shift and arrow keys resize it."
              onKeyDown={onKeys(widget)}
            />
          )}
          <Icon className="widget-icon" aria-hidden />
          <h3>
            {editing ? (
              title
            ) : info.to ? (
              <Link to={info.to}>{title}</Link>
            ) : open ? (
              <a href={open.url} target="_blank" rel="noreferrer" title={`Open ${info.appName ?? 'the app'}`}>
                {title}
              </a>
            ) : (
              title
            )}
          </h3>
          {editing && widget.hide_on_phone && <PhoneFlag />}
          {editing && <SettingsGear widget={widget} title={title} current={current} onPick={onPick} />}
          <Menu items={menu} label={`${title} actions`} compact />
          {editing && (
            <button
              type="button"
              className="widget-tool"
              aria-label={`Remove ${title}`}
              onClick={() => board.remove(widget.id)}
            >
              <X />
            </button>
          )}
        </header>
      )}
      <div ref={body} className="widget-body">
        <BoxContext.Provider value={box}>
          <WidgetBoundary>
            <info.Component
              key={round}
              widget={widget}
              kind={kind}
              onConfigure={() => onConfigure(widget.id)}
              onSetting={(patch) => void board.setSetting(widget.id, patch)}
            />
          </WidgetBoundary>
        </BoxContext.Provider>
      </div>
    </article>
  );
}
