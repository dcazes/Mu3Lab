import { ArrowLeft, Check, Plus, RotateCcw, Search, Sparkles } from 'lucide-react';
import { type CSSProperties, useMemo, useState } from 'react';
import { toast } from 'sonner';
import type { HomeWidget, HomeWidgetKind, HomeWidgetsKnown } from '../../../api';
import { Button } from '../../../components/Button';
import { Dialog } from '../../../components/Dialog';
import { Segmented } from '../../../components/Segmented';
import { CATEGORIES, categoryLabel } from '../../../lib/services';
import { useApi } from '../../../lib/useApi';
import { useDashboard } from '../../../state/dashboard';
import { MachineGlyph } from '../../machines/machineText';
import { PreviewData } from './boardData';
import { heightOf, ONCE, useSpacing } from './cards';
import { type Source, SourceLabel, useSources } from './computers';
import { FieldsForm } from './fields';
import { SAMPLE_SETTINGS, samples } from './samples';
import { BoxContext } from './size';
import { type Size, sizesOf } from './sizes';
import { type Board, everyWidget, GROUP } from './useBoard';
import { WidgetBoundary } from './WidgetCard';
import { widgetInfo } from './widgets';

// These would do something when drawn (the camera starts its stream), or show nothing on their own.
const NO_PREVIEW = new Set(['camera', 'machine', 'computer', GROUP]);
// A preview is drawn at the width a board column has on a laptop, then shrunk to fit its card.
const COLUMN = 92;
// A widget's frame around its body: padding, and the title above it.
const FRAME_X = 28;
const FRAME_Y = 26 + 32;

/** A widget as it would look, shrunk to `width`; nothing in it can be focused or clicked. */
function Preview({
  kind,
  board,
  size,
  settings,
  width: room,
  height: tall,
}: {
  kind: HomeWidgetKind;
  board: Board;
  size: { w: number; h: number };
  settings: object;
  width: number;
  height: number;
}) {
  const info = widgetInfo(kind.kind, board.kinds);
  const Icon = info.icon;
  const { row, gap } = useSpacing();
  const width = ((size.w * board.base) / board.columns) * COLUMN - gap;
  const height = heightOf(size.h, row, gap);
  const scale = Math.min(1, room / width, tall / height);
  const sample: HomeWidget = {
    id: `preview-${kind.kind.replace(/[^a-z0-9-]/g, '-')}`,
    kind: kind.kind,
    x: 0,
    y: 0,
    w: size.w,
    h: size.h,
    hide_on_phone: false,
    settings: settings as HomeWidget['settings'],
  };
  return (
    <div
      className="gallery-preview"
      style={{ width: width * scale, height: height * scale }}
      aria-hidden
      // Set directly: React 18 does not know the attribute.
      ref={(element) => element?.setAttribute('inert', '')}
    >
      <div className="widget" style={{ width, height, transform: `scale(${scale})` }}>
        <header className="widget-head">
          <span className="widget-tile" style={info.colour ? ({ '--tile': info.colour } as CSSProperties) : undefined}>
            <Icon className="widget-icon" />
          </span>
          <h3>{info.title}</h3>
        </header>
        <div className="widget-body">
          <BoxContext.Provider value={{ width: width - FRAME_X, height: height - FRAME_Y }}>
            <WidgetBoundary>
              <info.Component widget={sample} kind={kind} onConfigure={() => undefined} />
            </WidgetBoundary>
          </BoxContext.Provider>
        </div>
      </div>
    </div>
  );
}

/** Stands in for a preview: the widget's icon, large. */
function Emblem({ kind, board }: { kind: HomeWidgetKind; board: Board }) {
  const info = widgetInfo(kind.kind, board.kinds);
  const Icon = info.icon;
  return (
    <span
      className="gallery-emblem"
      aria-hidden
      style={info.colour ? ({ '--tile': info.colour } as CSSProperties) : undefined}
    >
      <Icon className="widget-icon" />
    </span>
  );
}

// Mu3Lab's own widgets in two groups: about the computers and their apps, and everyday ones.
const COMPUTER_KINDS = new Set(['apps', 'resources', 'machine', 'computer', 'app-switches', 'group']);
const GROUP_NAMES: Record<string, string> = { everyday: 'Everyday', mu3lab: 'Computers & layout' };
const ORDER = ['everyday', ...CATEGORIES.map((category) => category.id), 'mu3lab'];
const MOST_SUGGESTED = 9;
// Apps that keep the others going are on their shelves, not among the suggestions.
const PLUMBING = new Set(['system', 'ai', 'automation']);

/**
 * "Add a widget": every widget as it would look, by what it is about or the computer it runs on.
 * "For you" starts with the installed apps that have nothing on this page yet. Choosing one shows it
 * large, in the size it will have, with its settings, before it is added.
 */
export function Gallery({
  board,
  onClose,
  onConfigure,
}: {
  board: Board;
  onClose: () => void;
  onConfigure: (id: string) => void;
}) {
  const [query, setQuery] = useState('');
  const [shelf, setShelf] = useState('suggested');
  const [chosen, setChosen] = useState<HomeWidgetKind | null>(null);
  const { services } = useDashboard().data.services;
  const { machines } = useDashboard().data;
  const { source, many } = useSources();
  // Each app widget's last figures, for its preview: no app is asked for anything here.
  const { data: known } = useApi<HomeWidgetsKnown>('/api/v1/home/widgets/known');
  const figures = useMemo(() => ({ ...samples(), ...known?.widgets }), [known]);
  const onBoard = new Map<string, number>();
  for (const widget of everyWidget(board.widgets)) onBoard.set(widget.kind, (onBoard.get(widget.kind) ?? 0) + 1);

  const all = board.kinds
    .filter((kind) => many || kind.kind !== 'computer')
    .map((kind) => {
      const info = widgetInfo(kind.kind, board.kinds);
      const app = info.appId ? services.find((service) => service.id === info.appId) : undefined;
      const about = info.appId ? app?.category || 'other' : COMPUTER_KINDS.has(kind.kind) ? 'mu3lab' : 'everyday';
      return { kind, info, about, source: source(kind.kind, kind) };
    });
  type Entry = (typeof all)[number];
  const runsOn = (entry: Entry) => (entry.source && !entry.source.online ? entry.source.machine.id : '');
  const shelves = [...new Set(all.map((entry) => entry.about))].sort(
    (a, b) => (ORDER.indexOf(a) + 1 || 99) - (ORDER.indexOf(b) + 1 || 99),
  );
  // One widget for each app with none on this page, then the everyday ones people usually want.
  const appsHere = new Set(all.filter((entry) => onBoard.has(entry.kind.kind)).map((entry) => entry.info.appId));
  const seen = new Set<string>();
  const suggested = [
    ...all.filter(({ info, about }) => {
      if (!info.appId || appsHere.has(info.appId) || seen.has(info.appId) || PLUMBING.has(about)) return false;
      seen.add(info.appId);
      return true;
    }),
    ...all.filter(({ kind, about }) => about === 'everyday' && !onBoard.has(kind.kind)),
  ].slice(0, MOST_SUGGESTED);

  const wanted = query.trim().toLowerCase();
  const shown = wanted
    ? all.filter(({ info }) =>
        `${info.title} ${info.description} ${info.appName ?? 'Mu3Lab'}`.toLowerCase().includes(wanted),
      )
    : shelf === 'suggested'
      ? suggested
      : shelf.startsWith('on:')
        ? all.filter((entry) => runsOn(entry) === shelf.slice(3))
        : all.filter((entry) => entry.about === shelf);
  const shelfButton = (id: string, label: string, count: number | null, icon?: React.ReactNode) => (
    <button
      key={id}
      type="button"
      aria-pressed={!wanted && shelf === id}
      onClick={() => {
        setQuery('');
        setShelf(id);
      }}
    >
      {icon}
      <span>{label}</span>
      {count !== null && <small>{count}</small>}
    </button>
  );

  const added = (id: string, title: string) => {
    onClose();
    // The grid draws it a moment later; then the page moves to it.
    window.setTimeout(
      () =>
        document
          .querySelector(`[data-widget-id="${CSS.escape(id)}"]`)
          ?.scrollIntoView?.({ block: 'center', behavior: 'smooth' }),
      150,
    );
    if (!board.editing)
      toast.success(`${title} is on this page.`, { action: { label: 'Settings', onClick: () => onConfigure(id) } });
  };

  return (
    <Dialog open onClose={onClose} title="Add a widget" size="gallery">
      <PreviewData.Provider value={figures}>
        {chosen ? (
          <Chosen
            key={chosen.kind}
            kind={chosen}
            board={board}
            source={source(chosen.kind, chosen)}
            figures={Boolean(figures[chosen.kind])}
            onBack={() => setChosen(null)}
            onAdded={added}
          />
        ) : (
          <div className="gallery">
            <nav className="gallery-shelves" aria-label="Kinds of widgets">
              {shelfButton('suggested', 'For you', null, <Sparkles aria-hidden />)}
              {shelves.map((id) =>
                shelfButton(id, GROUP_NAMES[id] ?? categoryLabel(id), all.filter((entry) => entry.about === id).length),
              )}
              {many && (
                <>
                  <h3>Runs on</h3>
                  {(machines ?? []).map((machine) =>
                    shelfButton(
                      `on:${machine.id}`,
                      machine.name,
                      all.filter((entry) => runsOn(entry) === machine.id).length,
                      <MachineGlyph icon={machine.icon} />,
                    ),
                  )}
                </>
              )}
            </nav>
            <div className="gallery-main">
              <label className="gallery-search">
                <Search aria-hidden />
                <input
                  type="search"
                  value={query}
                  data-autofocus
                  placeholder="Search widgets"
                  aria-label="Search widgets"
                  onChange={(event) => setQuery(event.target.value)}
                />
              </label>
              {!wanted && shelf === 'suggested' && shown.length > 0 && (
                <p className="muted gallery-hint">From your apps, and not on this page yet.</p>
              )}
              {!shown.length && (
                <p className="muted gallery-hint">
                  {wanted ? `No widget matches “${query}”.` : 'Everything you have is on this page already.'}
                </p>
              )}
              <ul className="gallery-cards">
                {shown.map(({ kind, info, source: from }) => (
                  <li key={kind.kind}>
                    <button type="button" onClick={() => setChosen(kind)}>
                      <span className="gallery-stage">
                        {canPreview(kind, figures) ? (
                          <Preview
                            kind={kind}
                            board={board}
                            size={sizesOf(kind, board.columns, board.base).find((size) => size.label === 'Medium')!}
                            settings={SAMPLE_SETTINGS[kind.kind] ?? {}}
                            width={232}
                            height={150}
                          />
                        ) : (
                          <Emblem kind={kind} board={board} />
                        )}
                      </span>
                      <span className="gallery-name">
                        {info.title}
                        {onBoard.has(kind.kind) && (
                          <small className="gallery-here">
                            <Check aria-hidden /> On this page
                          </small>
                        )}
                      </span>
                      <span className="gallery-about">{info.appName ? `From ${info.appName}` : info.description}</span>
                    </button>
                    {from && <SourceLabel source={from} />}
                  </li>
                ))}
              </ul>
              {!wanted && shelf === 'suggested' && (
                <Button
                  variant="ghost"
                  size="sm"
                  icon={RotateCcw}
                  className="gallery-reset"
                  onClick={() => {
                    const before = board.now();
                    void board.reset().then((done) => {
                      if (!done) return;
                      onClose();
                      if (!board.editing)
                        toast('This page starts over.', {
                          action: { label: 'Undo', onClick: () => board.restore(before) },
                        });
                    });
                  }}
                >
                  Start this page over
                </Button>
              )}
            </div>
          </div>
        )}
      </PreviewData.Provider>
    </Dialog>
  );
}

/** An app widget needs figures from before to show; Mu3Lab's own draw themselves. */
const canPreview = (kind: HomeWidgetKind, figures: Record<string, unknown>) =>
  !NO_PREVIEW.has(kind.kind) && (!kind.app_id || Boolean(figures[kind.kind]));

/** One widget before it is added: how it will look in the size chosen, and what it needs to know. */
function Chosen({
  kind,
  board,
  source,
  figures,
  onBack,
  onAdded,
}: {
  kind: HomeWidgetKind;
  board: Board;
  source: Source | null;
  figures: boolean;
  onBack: () => void;
  onAdded: (id: string, title: string) => void;
}) {
  const info = widgetInfo(kind.kind, board.kinds);
  const sizes = sizesOf(kind, board.columns, board.base);
  const [size, setSize] = useState<Size>(() => sizes.find((item) => item.label === 'Medium') ?? sizes[0]);
  const [settings, setSettings] = useState<object>({});
  const once = ONCE.has(kind.kind) && everyWidget(board.widgets).some((widget) => widget.kind === kind.kind);
  const draft = { id: 'draft', kind: kind.kind, x: 0, y: 0, w: size.w, h: size.h, settings } as HomeWidget;
  // Until something is chosen, the sample's own settings draw it; from then on, the person's.
  const shown = Object.keys(settings).length
    ? { ...SAMPLE_SETTINGS[kind.kind], ...settings }
    : SAMPLE_SETTINGS[kind.kind];
  const Settings = kind.kind === GROUP ? undefined : info.Settings;
  // A phone's stage is lower and as wide as the window.
  const phone = window.innerWidth <= 760;
  const add = () => {
    const id = board.add(kind, { size, settings });
    onAdded(id, info.title);
  };
  return (
    <div className="gallery-chosen">
      <div className="gallery-stage is-large">
        {canPreview(kind, { [kind.kind]: figures }) ? (
          <Preview
            kind={kind}
            board={board}
            size={size}
            settings={shown ?? {}}
            width={phone ? window.innerWidth - 64 : 560}
            height={phone ? 228 : 420}
          />
        ) : (
          <Emblem kind={kind} board={board} />
        )}
      </div>
      <div className="gallery-side">
        <Button variant="ghost" size="sm" icon={ArrowLeft} onClick={onBack}>
          All widgets
        </Button>
        <h3>{info.title}</h3>
        <p>{info.description}</p>
        {source && <SourceLabel source={source} />}
        {sizes.length > 1 && (
          <div className="widget-setting">
            <span className="widget-setting-label">Size</span>
            <Segmented
              label="Size"
              value={size.label}
              options={sizes.map(({ label }) => ({ value: label, label }))}
              onChange={(label) => setSize(sizes.find((item) => item.label === label) ?? size)}
            />
          </div>
        )}
        <FieldsForm widget={draft} kind={kind} onChange={setSettings} />
        {Settings && <Settings widget={draft} onChange={setSettings} />}
        <div className="gallery-add">
          <Button variant="primary" icon={once ? undefined : Plus} disabled={once} onClick={add}>
            {once ? 'Already on this page' : 'Add to this page'}
          </Button>
        </div>
      </div>
    </div>
  );
}
