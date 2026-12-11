import { AudioLines, Mic, MicOff, PhoneOff } from 'lucide-react';
import type { Room } from 'livekit-client';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { postApi, type TalkResponse } from '../../../api';
import { errorText } from '../../../lib/format';
import { Link } from '../../../lib/router';
import { useDashboard } from '../../../state/dashboard';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

type CallState = 'idle' | 'connecting' | 'listening' | 'thinking' | 'speaking' | 'initializing';
const SAID: Record<CallState, string> = {
  idle: 'Talk to the assistant',
  connecting: 'Calling…',
  initializing: 'Joining…',
  listening: 'Listening',
  thinking: 'Thinking…',
  speaking: 'Speaking',
};

interface Line {
  id: string;
  you: boolean;
  text: string;
}

/**
 * A voice call with the household assistant, right on Home: the same assistant and app tools as the
 * voice page, as the signed-in person, with a live caption of what each of you says. LiveKit's library
 * loads only when a call starts.
 */
export function TalkWidget(_props: WidgetProps) {
  const { height } = useBox();
  const [state, setState] = useState<CallState>('idle');
  const [muted, setMuted] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const room = useRef<Room | null>(null);
  const speakers = useRef<HTMLDivElement>(null);
  const captions = useRef<HTMLOListElement>(null);
  useEffect(() => () => void room.current?.disconnect(), []);
  useEffect(() => {
    captions.current?.lastElementChild?.scrollIntoView({ block: 'nearest' });
  }, [lines]);

  const end = () => {
    void room.current?.disconnect();
    room.current = null;
    setState('idle');
    setMuted(false);
  };

  const start = async () => {
    setState('connecting');
    setLines([]);
    try {
      const [{ Room, RoomEvent, Track }, details] = await Promise.all([
        import('livekit-client'),
        postApi<TalkResponse>('/api/v1/home/talk'),
      ]);
      const call = new Room();
      room.current = call;
      call.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) speakers.current?.appendChild(track.attach());
      });
      call.on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((element) => element.remove()));
      call.on(RoomEvent.ParticipantAttributesChanged, (_changed, participant) => {
        const said = participant.attributes['lk.agent.state'];
        if (said && said in SAID) setState(said as CallState);
      });
      call.on(RoomEvent.Disconnected, () => {
        if (room.current === call) end();
      });
      // Captions: each stream is one stretch of speech, sent whole (yours) or a few words at a time (the assistant's).
      call.registerTextStreamHandler('lk.transcription', async (reader, sender) => {
        const id = reader.info.attributes?.['lk.segment_id'] ?? reader.info.id;
        const you = sender.identity === call.localParticipant.identity;
        let text = '';
        for await (const chunk of reader) {
          text += chunk;
          const now = text;
          setLines((current) => {
            const at = current.findIndex((line) => line.id === id);
            if (at < 0) return [...current, { id, you, text: now }].slice(-30);
            const next = [...current];
            next[at] = { ...next[at], text: now };
            return next;
          });
        }
      });
      await call.connect(details.server_url, details.token);
      await call.startAudio();
      await call.localParticipant.setMicrophoneEnabled(true);
      setState((current) => (current === 'connecting' ? 'initializing' : current));
    } catch (cause) {
      end();
      toast.error(`The call did not start: ${errorText(cause)}`);
    }
  };

  const mute = async () => {
    const next = !muted;
    await room.current?.localParticipant.setMicrophoneEnabled(!next);
    setMuted(next);
  };

  const voiceApp = useDashboard().data.services.services.find((item) => item.id === 'livekit');
  if (!voiceApp || voiceApp.display_state === 'not_installed')
    return (
      <div className="widget-empty">
        <p>Talking needs the voice assistant (LiveKit).</p>
        <Link to="/apps" className="widget-link">
          Install it in Apps
        </Link>
      </div>
    );
  const live = state !== 'idle';
  const roomy = height === 0 || height >= 200;
  return (
    <div className={`talk is-${state}`}>
      <div className="talk-top">
        {live ? (
          <>
            <span className="talk-orb" aria-hidden>
              <AudioLines />
            </span>
            <span role="status" className="talk-state">
              {muted ? 'Muted' : SAID[state]}
            </span>
            <span className="quote-spacer" />
            <button
              type="button"
              className="talk-round"
              aria-pressed={muted}
              aria-label={muted ? 'Unmute' : 'Mute'}
              title={muted ? 'Unmute' : 'Mute'}
              disabled={state === 'connecting'}
              onClick={() => void mute()}
            >
              {muted ? <MicOff /> : <Mic />}
            </button>
            <button
              type="button"
              className="talk-round is-end"
              aria-label="End the call"
              title="End the call"
              onClick={end}
            >
              <PhoneOff />
            </button>
          </>
        ) : (
          <button type="button" className="talk-start" onClick={() => void start()}>
            <Mic aria-hidden />
            Talk
          </button>
        )}
      </div>
      {live && roomy && (
        <ol className="talk-captions" ref={captions} aria-label="What was said" aria-live="polite">
          {lines.map((line) => (
            <li key={line.id} className={line.you ? 'is-you' : undefined}>
              {line.text}
            </li>
          ))}
        </ol>
      )}
      {!live && roomy && <p className="muted talk-hint">Ask anything, or have it add to your apps, out loud.</p>}
      <div ref={speakers} hidden />
    </div>
  );
}
