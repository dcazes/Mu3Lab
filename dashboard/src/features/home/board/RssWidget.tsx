import { Plus } from 'lucide-react';
import { Button } from '../../../components/Button';
import { useOwnData } from './boardData';
import { FitList, useBox } from './size';
import type { WidgetProps } from './widgets';

interface RssSettings {
  feeds?: string[];
  summaries?: boolean;
}

function hostOf(url: string) {
  try {
    return new URL(url).hostname.replace(/^www\./, '');
  } catch {
    return url;
  }
}

/** "3 h", "2 d": how long ago an item came out. */
function age(seconds: number) {
  if (!seconds) return '';
  const minutes = Math.max(0, (Date.now() / 1000 - seconds) / 60);
  if (minutes < 60) return `${Math.max(1, Math.round(minutes))} min`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h`;
  return `${Math.round(minutes / 60 / 24)} d`;
}

/** The newest items of the person's feeds, together and newest first, each with where it is from. */
export function RssWidget({ widget, onConfigure }: WidgetProps) {
  const { feeds = [], summaries = false } = widget.settings as RssSettings;
  const { height } = useBox();
  const { data, error } = useOwnData(widget, 'feeds', 900, feeds.length > 0);
  if (!feeds.length)
    return (
      <div className="widget-empty">
        <p>No news feeds yet.</p>
        <Button variant="secondary" size="sm" icon={Plus} onClick={onConfigure}>
          Add a feed
        </Button>
      </div>
    );
  if (!data) return error ? <p className="widget-error">{error}</p> : <p className="muted">Loading…</p>;
  const items = data.feeds
    .flatMap((feed) =>
      (feed.items ?? []).map((item) => ({
        ...item,
        source: feed.title || hostOf(feed.url),
        key: `${feed.url}|${item.url}`,
      })),
    )
    .sort((a, b) => (b.published ?? 0) - (a.published ?? 0));
  const failed = data.feeds.filter((feed) => feed.error);
  const withSummary = summaries && height >= 160;
  if (!items.length)
    return <p className="widget-error">{failed[0]?.error || 'These feeds have nothing to show yet.'}</p>;
  return (
    <FitList className={`rss-list${withSummary ? ' has-summaries' : ''}`} label="News">
      {items.map((item) => (
        <li key={item.key}>
          <a href={item.url} target="_blank" rel="noreferrer">
            <span className="rss-title">{item.title}</span>
            {withSummary && item.summary && <span className="rss-summary">{item.summary}</span>}
            <small className="muted">
              {item.source}
              {item.published ? ` · ${age(item.published)}` : ''}
            </small>
          </a>
        </li>
      ))}
    </FitList>
  );
}
