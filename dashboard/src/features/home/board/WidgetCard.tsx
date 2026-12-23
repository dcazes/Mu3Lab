import {
  Copy,
  ExternalLink,
  GripVertical,
  PanelsTopLeft,
  RefreshCw,
  Settings2,
  Share2,
  Smartphone,
  Trash2,
  X,
} from 'lucide-react';
import {
  Component,
  type CSSProperties,
  type ErrorInfo,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useState,
} from 'react';
import { toast } from 'sonner';
import type { HomeWidget } from '../../../api';
import { Button } from '../../../components/Button';
import { Dialog } from '../../../components/Dialog';
import { Menu, type MenuChoice, type MenuItem } from '../../../components/Menu';
import { Link, navigate } from '../../../lib/router';
import { launchTarget } from '../../../lib/services';
import { reportClientError } from '../../../shell/PageBoundary';
import { useDashboard } from '../../../state/dashboard';
import { ageText, useClockTick } from './age';
import { ReportContext, type WidgetReport } from './boardData';
import { heightOf, ONCE, useSpacing } from './cards';
import { isAwake, SourceLabel, useSources } from './computers';
import { BoxContext, useMeasured } from './size';
import { sizesOf } from './sizes';
import { type Board, locate } from './useBoard';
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
  onPointerDown,
}: {
  title: string;
  hint: string;
  onKeyDown: (event: KeyboardEvent) => void;
  onPointerDown?: (event: PointerEvent<HTMLElement>) => void;
}) {
  return (
    <span
      role="button"
      tabIndex={0}
      className="widget-grip"
      aria-label={`Move ${title}`}
      title={hint}
      onKeyDown={onKeyDown}
      onPointerDown={onPointerDown}
    >
      <GripVertical />
    </span>
  );
}

/** Take a widget off its board; outside arranging it goes at once, with Undo in the notice. */
export function removeWidget(board: Board, id: string, title: string) {
  const before = board.now();
  board.remove(id);
  if (!board.editing)
    toast(`${title} is off this page.`, { action: { label: 'Undo', onClick: () => board.restore(before) } });
}

/** "4 min ago", with a turning arrow while something newer is on its way. */
function Age({ report, short }: { report: WidgetReport; short: boolean }) {
  useClockTick();
  if (!report.at) return null;
  return (
    <span className="widget-age" title={`Last updated ${new Date(report.at).toLocaleString()}`}>
      {report.refreshing && <RefreshCw className="spin" aria-label="Updating" />}
      <span className="sr-only">Updated </span>
      {ageText(report.at, short)}
    </span>
  );
}

export function WidgetCard({
  widget,
  board,
  current,
  stacked,
  onConfigure,
  onKeys,
  onGrip,
  half = false,
}: {
  widget: HomeWidget;
  board: Board;
  current: boolean;
  stacked: boolean;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
  /** On a phone: starts dragging it to another place in the phone's order. */
  onGrip?: (event: PointerEvent<HTMLElement>) => void;
  /** On a phone: beside another small widget. */
  half?: boolean;
}) {
  const info = widgetInfo(widget.kind, board.kinds);
  const kind = board.kindOf(widget.kind);
  const { editing } = board;
  const Icon = info.icon;
  const [body, box] = useMeasured<HTMLDivElement>();
  const { row, gap } = useSpacing();
  const service = useDashboard().data.services.services.find((item) => item.id === info.appId);
  const open = service ? launchTarget(service) : null;
  const { source: sourceOf } = useSources();
  const source = sourceOf(widget.kind, kind, widget.settings);
  const [report, setReport] = useState<WidgetReport>({ at: 0, refreshing: false });
  // The person's own name for it, and its title bar left out outside edit mode.
  const title = widget.title || info.title;
  const heading = widget.kind === 'computer';
  const untitled = (Boolean(widget.hide_title) || heading) && !editing;
  // One row tall: the title sits beside the contents, which would have no room under it.
  const oneRow = widget.h === 1;
  // Small: where it runs and its age sit in the title bar, as a line under the figures would squeeze them.
  const small = half || widget.h <= 2;
  const about = !heading && (source || report.at > 0);
  const asleep = Boolean(source && !source.online && !isAwake(source.machine));
  const columns = board.columns;
  const inGroup = locate(board.widgets, widget.id)?.group;
  const sizes = kind && !heading ? sizesOf(kind, inGroup ? Math.min(columns, inGroup.w) : columns, board.base) : [];
  const choice: MenuChoice | undefined = stacked
    ? heading
      ? undefined
      : {
          label: 'Width',
          options: [
            { label: 'Half', checked: half, onSelect: () => board.update(widget.id, { phone_half: true }) },
            { label: 'Full', checked: !half, onSelect: () => board.update(widget.id, { phone_half: false }) },
          ],
        }
    : sizes.length > 1
      ? {
          label: 'Size',
          options: sizes.map(({ label, w, h }) => ({
            label,
            checked: widget.w === w && widget.h === h,
            onSelect: () => board.resize(widget.id, { w, h }),
          })),
        }
      : undefined;
  const move = async (id: string, name: string) => {
    if (await board.sendTo(widget.id, id))
      toast.success(`${title} is on ${name} now.`, {
        action: { label: 'Show it', onClick: () => void board.switchTab(id) },
      });
  };
  const [moving, setMoving] = useState(false);
  const elsewhere = board.tabs.filter((tab) => tab.id && tab.id !== board.tab);
  const menu: MenuItem[] = [
    ...(heading ? [] : [{ label: 'Settings', icon: Settings2, onSelect: () => onConfigure(widget.id) }]),
    ...(report.refresh && !editing
      ? [{ label: 'Refresh now', icon: RefreshCw, onSelect: () => void report.refresh?.() }]
      : []),
    ...(open && !editing
      ? [
          {
            label: `Open ${info.appName ?? 'app'}`,
            icon: ExternalLink,
            onSelect: () => window.open(open.url, '_blank', 'noopener'),
          },
        ]
      : []),
    // Nextcloud's files go to people outside the household from Sharing.
    ...(open && !editing && info.appId === 'nextcloud'
      ? [{ label: 'Share outside…', icon: Share2, onSelect: () => navigate('/people/send') }]
      : []),
    ...(ONCE.has(widget.kind)
      ? []
      : [{ label: 'Duplicate', icon: Copy, divider: true, onSelect: () => board.duplicate(widget.id) }]),
    ...(elsewhere.length && !editing
      ? [{ label: 'Move to another page', icon: PanelsTopLeft, onSelect: () => setMoving(true) }]
      : []),
    { label: 'Remove', icon: Trash2, danger: true, onSelect: () => removeWidget(board, widget.id, title) },
  ];
  const classes = [
    'widget',
    editing && 'is-editing',
    current && 'is-current',
    untitled && 'is-untitled',
    oneRow && 'is-one-row',
    heading && 'widget-computer',
    asleep && 'is-asleep',
    half && 'is-half',
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <article
      className={classes}
      data-widget-id={widget.id}
      data-colour={widget.tint || undefined}
      data-computer={(!heading && source && !source.online && source.tint) || undefined}
      data-look={widget.style || undefined}
      // Stacked on a phone, the widget is as tall as its rows would be; small ones share a row and a height.
      style={
        stacked && !heading
          ? ({ height: heightOf(half ? 2 : Math.max(2, widget.h), row, gap) } as CSSProperties)
          : undefined
      }
      aria-label={title}
    >
      {editing && (
        <button
          type="button"
          className="widget-remove"
          aria-label={`Remove ${title}`}
          title="Remove"
          onClick={() => board.remove(widget.id)}
        >
          <X />
        </button>
      )}
      {/* In edit mode the whole title bar is the handle that moves the widget. */}
      {!untitled && (
        <header className="widget-head">
          {editing && (
            <Grip
              title={title}
              hint={
                stacked
                  ? 'Drag to move it up or down. Arrow keys move it too.'
                  : 'Drag the title bar to move. Arrow keys move it; Shift and arrow keys resize it.'
              }
              onKeyDown={onKeys(widget)}
              onPointerDown={onGrip}
            />
          )}
          <span className="widget-tile" style={info.colour ? ({ '--tile': info.colour } as CSSProperties) : undefined}>
            <Icon className="widget-icon" aria-hidden />
          </span>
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
          {small && about && !oneRow && !editing && (
            <span className="widget-about">
              {source && <SourceLabel source={source} iconOnly />}
              {!half && <Age report={report} short />}
            </span>
          )}
          <Menu items={menu} choice={choice} label={`${title} actions`} compact />
        </header>
      )}
      <div ref={body} className="widget-body">
        <BoxContext.Provider value={box}>
          <ReportContext.Provider value={setReport}>
            <WidgetBoundary>
              <info.Component
                widget={widget}
                kind={kind}
                onConfigure={() => onConfigure(widget.id)}
                onSetting={(patch) => board.setSetting(widget.id, patch)}
              />
            </WidgetBoundary>
          </ReportContext.Provider>
        </BoxContext.Provider>
      </div>
      {!small && about && (
        <footer className="widget-foot">
          {source && <SourceLabel source={source} />}
          <Age report={report} short={false} />
        </footer>
      )}
      {moving && (
        <Dialog open onClose={() => setMoving(false)} title={`Move ${title} to`}>
          <ul className="move-pages">
            {elsewhere.map((tab) => (
              <li key={tab.id}>
                <Button
                  onClick={() => {
                    setMoving(false);
                    void move(tab.id ?? '', tab.name);
                  }}
                >
                  {tab.name}
                </Button>
              </li>
            ))}
          </ul>
        </Dialog>
      )}
    </article>
  );
}
