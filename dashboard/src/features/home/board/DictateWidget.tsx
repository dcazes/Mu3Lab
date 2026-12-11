import { BookOpen, Copy, Loader2, Mic, MessageCircle, Square, X } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import { type AskResponse, postJsonApi } from '../../../api';
import { Menu, type MenuItem } from '../../../components/Menu';
import { errorText } from '../../../lib/format';
import { type Dictation, useDictation } from '../../../lib/useDictation';
import { useDashboard } from '../../../state/dashboard';
import { act } from './JournalWidget';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

const JOURNAL = 'outline:journal';

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;

/** The microphone button: tap to speak, tap again to stop; its ring follows the voice. */
export function MicButton({
  state,
  level,
  onClick,
  large = false,
}: {
  state: Dictation;
  level: number;
  onClick: () => void;
  large?: boolean;
}) {
  const label = state === 'recording' ? 'Stop and write it down' : state === 'working' ? 'Writing it down' : 'Speak';
  return (
    <button
      type="button"
      className={`mic-button is-${state}${large ? ' is-large' : ''}`}
      aria-label={label}
      title={label}
      disabled={state === 'working'}
      onClick={onClick}
      style={{ ['--level' as string]: level.toFixed(2) }}
    >
      {state === 'recording' ? <Square /> : state === 'working' ? <Loader2 className="spin" /> : <Mic />}
    </button>
  );
}

/**
 * Speech to text: tap, speak, tap again; the words appear here to fix up, then copy them, add them to
 * today's journal page or a note in Outline, or ask the assistant.
 */
export function DictateWidget(_props: WidgetProps) {
  const { height } = useBox();
  const services = useDashboard().data.services.services;
  const outline = services.find((item) => item.id === 'outline');
  const hasOutline = Boolean(outline && outline.display_state !== 'not_installed');
  const [text, setText] = useState('');
  const [answer, setAnswer] = useState('');
  const [busy, setBusy] = useState(false);
  const [documents, setDocuments] = useState<{ id: string; title: string }[] | null>(null);
  const dictation = useDictation(
    (words) => setText((current) => (current.trim() ? `${current.trimEnd()} ${words}` : words)),
    (message) => toast.error(message),
  );

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success('Copied');
    } catch {
      toast.error('This browser would not copy. Select the text and copy it instead.');
    }
  };
  const addTo = async (documentId = '') => {
    setBusy(true);
    try {
      const reply = await act(JOURNAL, 'append', { text, document_id: documentId });
      toast.success(`Added to ${String(reply.result?.title || 'your journal')}`);
      setText('');
    } catch (cause) {
      toast.error(`Not added: ${errorText(cause)}`);
    } finally {
      setBusy(false);
    }
  };
  const loadDocuments = async () => {
    if (documents) return;
    try {
      const reply = await act(JOURNAL, 'documents');
      setDocuments((reply.result?.documents as unknown as { id: string; title: string }[]) ?? []);
    } catch {
      setDocuments([]);
    }
  };
  const ask = async () => {
    setBusy(true);
    setAnswer('');
    try {
      const reply = await postJsonApi<AskResponse>('/api/v1/home/ask', { question: text });
      setAnswer(reply.answer);
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setBusy(false);
    }
  };

  const destinations: MenuItem[] = [
    { label: 'Today’s journal', icon: BookOpen, onSelect: () => void addTo() },
    ...(documents ?? []).slice(0, 8).map((item, index) => ({
      label: item.title,
      divider: index === 0,
      onSelect: () => void addTo(item.id),
    })),
  ];
  const roomy = height === 0 || height >= 220;
  const hint =
    dictation.state === 'recording'
      ? `Listening… ${clock(dictation.seconds)}`
      : dictation.state === 'working'
        ? 'Writing it down…'
        : text
          ? 'Tap to add more'
          : 'Tap and speak';
  return (
    <div className={`dictate${text ? ' has-text' : ''}`}>
      <div className="dictate-top">
        <MicButton {...dictation} onClick={dictation.toggle} large={!text && roomy} />
        <span className="muted" role="status">
          {hint}
        </span>
      </div>
      {text && (
        <>
          <textarea
            className="notes-text"
            aria-label="What you said"
            value={text}
            onChange={(event) => setText(event.target.value)}
          />
          <div className="dictate-actions">
            <button type="button" onClick={() => void copy()}>
              <Copy aria-hidden />
              Copy
            </button>
            {hasOutline && (
              <span onPointerDown={() => void loadDocuments()} onFocus={() => void loadDocuments()}>
                <Menu
                  label="Add to"
                  items={destinations}
                  trigger={{
                    className: 'dictate-menu',
                    children: (
                      <>
                        <BookOpen aria-hidden />
                        Add to…
                      </>
                    ),
                  }}
                />
              </span>
            )}
            <button type="button" disabled={busy} onClick={() => void ask()}>
              <MessageCircle aria-hidden />
              Ask
            </button>
            <span className="quote-spacer" />
            <button
              type="button"
              aria-label="Clear"
              title="Clear"
              onClick={() => {
                setText('');
                setAnswer('');
              }}
            >
              <X />
            </button>
          </div>
          {answer && <p className="dictate-answer">{answer}</p>}
        </>
      )}
    </div>
  );
}
