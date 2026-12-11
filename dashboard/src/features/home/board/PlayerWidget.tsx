import { Pause, Play, SkipBack, SkipForward, Square } from 'lucide-react';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import { type HomeWidgetActionResult, type HomeWidgetKind, postJsonApi } from '../../../api';
import { errorText } from '../../../lib/format';
import { refreshWidget, SavedBanner, Unavailable } from './AppWidget';
import { useWidgetData } from './boardData';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

interface Player {
  session: string;
  item: string;
  title: string;
  subtitle: string;
  device: string;
  paused: boolean;
  position: number;
  length: number;
  music: boolean;
  controllable: boolean;
  picture: boolean;
}

const time = (seconds: number) => {
  const whole = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(whole / 3600);
  const rest = `${Math.floor((whole % 3600) / 60)}`.padStart(hours ? 2 : 1, '0') + `:${String(whole % 60).padStart(2, '0')}`;
  return hours ? `${hours}:${rest}` : rest;
};

/** Seconds since the figures were read, so the bar moves between refreshes while it plays. */
function useSince(stamp: unknown, running: boolean) {
  const [since, setSince] = useState(0);
  useEffect(() => {
    const start = Date.now();
    const timer = running ? window.setInterval(() => setSince((Date.now() - start) / 1000), 1000) : 0;
    return () => {
      window.clearInterval(timer);
      setSince(0);
    };
  }, [stamp, running]);
  return since;
}

function PlayerCard({ widget, player, onSent }: { widget: WidgetProps['widget']; player: Player; onSent: () => void }) {
  const [paused, setPaused] = useState<boolean | null>(null);
  const isPaused = paused ?? player.paused;
  const since = useSince(player.position, !isPaused);
  const at = Math.min(player.length || Infinity, player.position + since);
  const send = async (command: string) => {
    if (command === 'PlayPause') setPaused(!isPaused);
    try {
      await postJsonApi<HomeWidgetActionResult>(`/api/v1/home/widgets/${encodeURIComponent(widget.kind)}/action`, {
        action: command,
        data: { session: player.session },
        settings: {},
      });
      window.setTimeout(onSent, 1200);
    } catch (cause) {
      setPaused(null);
      toast.error(errorText(cause));
    }
  };
  return (
    <div className="player">
      {player.picture && (
        <img
          className={`player-art${player.music ? ' is-square' : ''}`}
          alt=""
          src={`/api/v1/home/widgets/${encodeURIComponent(widget.kind)}/file/${player.item}?settings=%7B%7D`}
        />
      )}
      <div className="player-main">
        <p className="player-title">{player.title}</p>
        <p className="player-sub muted">
          {[player.subtitle, player.device].filter(Boolean).join(' · ')}
        </p>
        {player.length > 0 && (
          <div className="player-progress">
            <span className="player-bar" aria-hidden>
              <span style={{ width: `${Math.min(100, (at / player.length) * 100)}%` }} />
            </span>
            <span className="muted">
              {time(at)} / {time(player.length)}
            </span>
          </div>
        )}
        {player.controllable ? (
          <div className="player-controls">
            <button type="button" aria-label="Previous" title="Previous" onClick={() => void send('PreviousTrack')}>
              <SkipBack />
            </button>
            <button
              type="button"
              className="player-play"
              aria-label={isPaused ? 'Play' : 'Pause'}
              onClick={() => void send('PlayPause')}
            >
              {isPaused ? <Play /> : <Pause />}
            </button>
            <button type="button" aria-label="Next" title="Next" onClick={() => void send('NextTrack')}>
              <SkipForward />
            </button>
            <button type="button" aria-label="Stop" title="Stop" onClick={() => void send('Stop')}>
              <Square />
            </button>
          </div>
        ) : (
          <p className="muted player-note">This player can’t be controlled from here.</p>
        )}
      </div>
    </div>
  );
}

/** What the viewer is playing in Jellyfin, on any of their devices, with play, pause and skip. */
export function PlayerWidget({ widget, kind, onConfigure }: WidgetProps & { kind?: HomeWidgetKind }) {
  const { height } = useBox();
  const tiny = height > 0 && height < 110;
  const { data, error, reload } = useWidgetData(widget, kind?.refresh_seconds ?? 15);
  if (!data) return error ? <p className="appw-state appw-error">{error}</p> : <p className="muted">Loading…</p>;
  const stale = data.state !== 'ok' && Boolean(data.saved);
  const retry = () =>
    void refreshWidget(widget.kind)
      .catch(() => undefined)
      .then(() => reload());
  if (data.state !== 'ok' && !stale)
    return <Unavailable data={data} onRetry={retry} onConfigure={onConfigure} takesKey={false} tiny={tiny} />;
  const players = ((data.view ?? {}) as { players?: Player[] }).players ?? [];
  return (
    <div className="players">
      {stale && <SavedBanner data={data} onRetry={retry} tiny={tiny} />}
      {players.length ? (
        players.slice(0, 3).map((player) => (
          <PlayerCard key={player.session} widget={widget} player={player} onSent={retry} />
        ))
      ) : (
        <p className="muted player-empty">Nothing playing. Start something in Jellyfin and control it here.</p>
      )}
    </div>
  );
}
