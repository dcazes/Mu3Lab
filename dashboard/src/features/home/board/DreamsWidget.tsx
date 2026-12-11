import { ExternalLink, MoonStar } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import type { HomeWidgetKind } from '../../../api';
import { Button } from '../../../components/Button';
import { errorText } from '../../../lib/format';
import { refreshWidget, SavedBanner, Unavailable } from './AppWidget';
import { useWidgetData } from './boardData';
import { MicButton } from './DictateWidget';
import { act } from './JournalWidget';
import { useDictation } from '../../../lib/useDictation';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

interface DreamsView {
  dreams?: { title: string; url: string; when: string }[];
  dreams_url?: string;
}

/**
 * The dream journal: write a dream down as soon as you wake, and Save makes it a page of its own in
 * the person's private Dreams collection in Outline (titled with the date and its first words).
 */
export function DreamsWidget({ widget, kind, onConfigure }: WidgetProps & { kind?: HomeWidgetKind }) {
  const { height } = useBox();
  const tiny = height > 0 && height < 160;
  const { data, error, reload } = useWidgetData(widget, kind?.refresh_seconds ?? 900);
  const view = (data?.view ?? {}) as DreamsView;
  const [text, setText] = useState('');
  const [saving, setSaving] = useState(false);
  const dictation = useDictation(
    (words) => setText((current) => (current.trim() ? `${current.trimEnd()} ${words}` : words)),
    (message) => toast.error(message),
  );

  if (!data) return error ? <p className="appw-state appw-error">{error}</p> : <p className="muted">Loading…</p>;
  const stale = data.state !== 'ok' && Boolean(data.saved);
  const retry = () =>
    void refreshWidget(widget.kind)
      .catch(() => undefined)
      .then(() => reload());
  if (data.state !== 'ok' && !stale)
    return <Unavailable data={data} onRetry={retry} onConfigure={onConfigure} takesKey={false} tiny={tiny} />;

  const save = async () => {
    setSaving(true);
    try {
      const reply = await act(widget.kind, 'write', { text });
      setText('');
      toast.success(`Saved to Dreams: ${String(reply.result?.title ?? 'your dream')}`);
      void refreshWidget(widget.kind)
        .catch(() => undefined)
        .then(() => reload());
    } catch (cause) {
      toast.error(`Your dream was not saved: ${errorText(cause)}`);
    } finally {
      setSaving(false);
    }
  };
  const dreams = view.dreams ?? [];
  return (
    <div className="dreams">
      {stale && <SavedBanner data={data} onRetry={retry} tiny={tiny} />}
      <textarea
        className="notes-text"
        aria-label="Your dream"
        value={text}
        readOnly={stale}
        placeholder="What did you dream? Write it down before it fades…"
        onChange={(event) => setText(event.target.value)}
      />
      <div className="dreams-bar">
        <MicButton {...dictation} onClick={dictation.toggle} />
        <Button size="sm" disabled={!text.trim() || saving || stale} onClick={() => void save()}>
          <MoonStar aria-hidden />
          {saving ? 'Saving…' : 'Save dream'}
        </Button>
        {view.dreams_url && (
          <a className="muted" href={view.dreams_url} target="_blank" rel="noreferrer">
            All dreams <ExternalLink aria-hidden />
          </a>
        )}
      </div>
      {!tiny && dreams.length > 0 && (
        <ul className="dreams-list" aria-label="Latest dreams">
          {dreams.slice(0, 4).map((dream) => (
            <li key={dream.url || dream.title}>
              <a href={dream.url} target="_blank" rel="noreferrer">
                {dream.title}
              </a>
              <span className="muted">{dream.when}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
