import { ChevronLeft, ChevronRight, ExternalLink, Heart, Sparkles, Trash2 } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { type HomeWidgetActionResult, type HomeWidgetKind, postJsonApi } from '../../../api';
import { errorText } from '../../../lib/format';
import { SavedBanner, Unavailable } from './AppWidget';
import { MicButton } from './DictateWidget';
import { useDictation } from '../../../lib/useDictation';
import { useWidgetData } from './boardData';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

interface Quote {
  text: string;
  author: string;
  source: 'built-in' | 'ai' | 'favourite';
  favourite?: boolean;
}

interface Quotes {
  day: string;
  quotes: Quote[];
  favourites: Quote[];
}

interface JournalView {
  quotes?: Quotes;
  entry?: { id: string; text: string; url: string; updated_at: string } | null;
  journal_url?: string;
}

const PAUSE = 1200;

export const act = (kind: string, action: string, data: object = {}) =>
  postJsonApi<HomeWidgetActionResult>(`/api/v1/home/widgets/${encodeURIComponent(kind)}/action`, {
    action,
    data,
    settings: {},
  });

type Saving = 'saved' | 'waiting' | 'saving' | 'failed';

/** One quote, with paging through the day's others, favourite, remove and "another one" from the AI. */
function QuoteCard({
  kind,
  quotes,
  onQuotes,
  onShow,
}: {
  kind: string;
  quotes: Quotes;
  onQuotes: (next: Quotes) => void;
  /** The quote on screen: the one a new journal page starts with. */
  onShow: (quote: Quote | null) => void;
}) {
  const [index, setIndex] = useState(0);
  const [busy, setBusy] = useState<'' | 'more' | 'change'>('');
  const [loved, setLoved] = useState(false);
  const list = loved ? quotes.favourites.map((item) => ({ ...item, favourite: true })) : quotes.quotes;
  const at = Math.min(index, Math.max(0, list.length - 1));
  const quote = list[at];
  useEffect(() => onShow(quote ?? null), [quote, onShow]);

  const run = async (action: string, data: object, then?: (next: Quotes) => void) => {
    setBusy(action === 'more' ? 'more' : 'change');
    try {
      const reply = await act(kind, action, data);
      const next = reply.result?.quotes as unknown as Quotes | undefined;
      if (next) {
        onQuotes(next);
        then?.(next);
      }
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setBusy('');
    }
  };

  return (
    <figure className="quote">
      {quote ? (
        <>
          <blockquote>“{quote.text}”</blockquote>
          <figcaption>
            — {quote.author}
            {quote.source === 'ai' && <span className="quote-tag">Chosen by AI</span>}
          </figcaption>
        </>
      ) : (
        <p className="muted">
          {loved ? 'No favourites yet. Tap the heart on a quote to keep it.' : 'No quote left today.'}
        </p>
      )}
      <div className="quote-bar">
        {list.length > 1 && (
          <span className="quote-pages">
            <button type="button" aria-label="Previous quote" disabled={at === 0} onClick={() => setIndex(at - 1)}>
              <ChevronLeft />
            </button>
            <span aria-live="polite">
              {at + 1} of {list.length}
            </span>
            <button
              type="button"
              aria-label="Next quote"
              disabled={at >= list.length - 1}
              onClick={() => setIndex(at + 1)}
            >
              <ChevronRight />
            </button>
          </span>
        )}
        {quote && (
          <button
            type="button"
            aria-pressed={Boolean(quote.favourite)}
            aria-label={quote.favourite ? 'Remove from favourites' : 'Add to favourites'}
            title={quote.favourite ? 'Remove from favourites' : 'Add to favourites'}
            className={quote.favourite ? 'is-loved' : undefined}
            disabled={busy !== ''}
            onClick={() => void run('favourite', { quote, keep: !quote.favourite })}
          >
            <Heart />
          </button>
        )}
        {quote && !loved && (
          <button
            type="button"
            aria-label="Remove this quote"
            title="Remove this quote"
            disabled={busy !== ''}
            onClick={() => void run('remove', { text: quote.text })}
          >
            <Trash2 />
          </button>
        )}
        <span className="quote-spacer" />
        <button
          type="button"
          className={loved ? 'is-on' : undefined}
          aria-pressed={loved}
          onClick={() => {
            setLoved(!loved);
            setIndex(0);
          }}
        >
          Favourites{quotes.favourites.length ? ` (${quotes.favourites.length})` : ''}
        </button>
        {!loved && (
          <button
            type="button"
            disabled={busy !== ''}
            onClick={() => void run('more', {}, (next) => setIndex(next.quotes.length - 1))}
          >
            <Sparkles aria-hidden />
            {busy === 'more' ? 'Thinking…' : 'New quote'}
          </button>
        )}
      </div>
    </figure>
  );
}

/**
 * The daily quote and journal: today's quote above a few lines of writing, saved as you type to
 * today's page in the person's own private Journal in Outline (made with the quote at its top).
 */
export function JournalWidget({ widget, kind, onConfigure }: WidgetProps & { kind?: HomeWidgetKind }) {
  const { height } = useBox();
  const tiny = height > 0 && height < 200;
  const { data, error, refreshing, reload } = useWidgetData(widget, kind?.refresh_seconds ?? 900);
  const view = (data?.view ?? {}) as JournalView;
  const [quotes, setQuotes] = useState<Quotes | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [state, setState] = useState<Saving>('saved');
  // Today's page once a save made it (before the widget reads it back).
  const [madeUrl, setMadeUrl] = useState('');
  const page = useRef<{ id: string; updated_at: string; url: string } | null>(null);
  const latest = useRef<string | null>(null);
  const timer = useRef(0);
  const shownQuote = useRef<Quote | null>(null);
  const entry = view.entry ?? null;
  useEffect(() => {
    if (latest.current === null && entry) page.current = { id: entry.id, updated_at: entry.updated_at, url: entry.url };
  }, [entry]);
  const dayQuotes = quotes && quotes.day === view.quotes?.day ? quotes : (view.quotes ?? null);
  const onShow = useCallback((quote: Quote | null) => {
    shownQuote.current = quote;
  }, []);

  const save = async () => {
    window.clearTimeout(timer.current);
    const text = latest.current;
    if (text === null) return;
    setState('saving');
    try {
      const reply = await act(widget.kind, 'write', {
        text,
        updated_at: page.current?.updated_at ?? '',
        quote: shownQuote.current,
      });
      page.current = {
        id: String(reply.result?.id ?? ''),
        updated_at: String(reply.result?.updated_at ?? ''),
        url: String(reply.result?.url ?? ''),
      };
      setMadeUrl(page.current.url);
      if (latest.current === text) {
        latest.current = null;
        setDraft(null);
        setState('saved');
        void reload();
      } else setState('waiting');
    } catch (cause) {
      setState('failed');
      toast.error(`Your journal was not saved: ${errorText(cause)}`);
    }
  };
  const type = (text: string) => {
    setDraft(text);
    latest.current = text;
    setState('waiting');
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(), PAUSE);
  };
  const dictation = useDictation(
    (words) => {
      const before = latest.current ?? entry?.text ?? '';
      type(before.trim() ? `${before.trimEnd()}\n\n${words}` : words);
    },
    (message) => toast.error(message),
  );
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
      if (latest.current !== null)
        void act(widget.kind, 'write', { text: latest.current, updated_at: page.current?.updated_at ?? '' }).catch(
          () => undefined,
        );
    },
    // Only on the way out.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  if (!data) return error ? <p className="appw-state appw-error">{error}</p> : <p className="muted">Loading…</p>;
  const saved = data.state !== 'ok' && Boolean(data.saved);
  const retry = () => void reload();
  if (data.state !== 'ok' && !saved)
    return <Unavailable data={data} onRetry={retry} onConfigure={onConfigure} takesKey={false} tiny={tiny} />;
  const url = entry?.url || madeUrl || view.journal_url;
  return (
    <div className={`journal${tiny ? ' is-tiny' : ''}`}>
      {saved && <SavedBanner data={data} onRetry={retry} tiny={tiny} />}
      {dayQuotes && <QuoteCard kind={widget.kind} quotes={dayQuotes} onQuotes={setQuotes} onShow={onShow} />}
      {!tiny && (
        <>
          <textarea
            className="notes-text"
            aria-label="Today's journal"
            value={draft ?? entry?.text ?? ''}
            // An older copy shows at once; writing waits a moment for the newest, so nothing is written over.
            readOnly={saved || (refreshing && draft === null)}
            placeholder="A few lines about today…"
            onChange={(event) => type(event.target.value)}
            onBlur={() => {
              if (latest.current !== null) void save();
            }}
          />
          <p className="notes-foot muted">
            {!saved && <MicButton {...dictation} onClick={dictation.toggle} />}
            <span className={`notes-state is-${state}`} role="status">
              {state === 'saving'
                ? 'Saving…'
                : state === 'waiting'
                  ? 'Typing…'
                  : state === 'failed'
                    ? 'Not saved'
                    : entry || madeUrl
                      ? 'Saved to your Journal'
                      : 'Saves to your private Journal in Outline'}
            </span>
            {url && (
              <a href={url} target="_blank" rel="noreferrer">
                Journal <ExternalLink aria-hidden />
              </a>
            )}
          </p>
        </>
      )}
    </div>
  );
}
