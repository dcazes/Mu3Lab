import { Minus, Pause, Play, Plus, RotateCcw, SkipForward } from 'lucide-react';
import { useEffect, useState } from 'react';
import { postJsonApi } from '../../../api';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

type Phase = 'focus' | 'short' | 'long';
const PHASE_LABEL: Record<Phase, string> = { focus: 'Focus', short: 'Short break', long: 'Long break' };
const DEFAULTS: Record<Phase, number> = { focus: 25, short: 5, long: 15 };
const LIMITS: Record<Phase, number> = { focus: 120, short: 60, long: 60 };

/** Where the timer is: kept on this device, so a reload or another tab carries on from the same second. */
interface Timer {
  phase: Phase;
  /** Focus rounds finished since the last long break. */
  done: number;
  /** When the running phase ends (ms), or null while paused. */
  endsAt: number | null;
  /** Time left while paused (ms); null before the phase has started. */
  left: number | null;
}

const fresh: Timer = { phase: 'focus', done: 0, endsAt: null, left: null };
const keyOf = (id: string) => `mu3lab-pomodoro-${id}`;

function load(id: string): Timer {
  try {
    const saved = JSON.parse(localStorage.getItem(keyOf(id)) ?? 'null') as Timer | null;
    return saved && saved.phase in PHASE_LABEL ? saved : fresh;
  } catch {
    return fresh;
  }
}

/** Three soft rising notes, made on the spot (no sound file to load). */
function chime() {
  try {
    const audio = new AudioContext();
    [523.25, 659.25, 783.99].forEach((frequency, index) => {
      const tone = audio.createOscillator();
      const volume = audio.createGain();
      const start = audio.currentTime + index * 0.18;
      tone.frequency.value = frequency;
      volume.gain.setValueAtTime(0.0001, start);
      volume.gain.exponentialRampToValueAtTime(0.2, start + 0.02);
      volume.gain.exponentialRampToValueAtTime(0.0001, start + 0.6);
      tone.connect(volume).connect(audio.destination);
      tone.start(start);
      tone.stop(start + 0.65);
    });
    window.setTimeout(() => void audio.close(), 1500);
  } catch {
    // No sound on this device: the notification and the widget still say it.
  }
}

function clock(ms: number) {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/**
 * A Pomodoro timer: focus, then a short break, and a long break after a few rounds. Each phase's length
 * changes right on the widget, a minute at a time (and the running phase with it). When time is up it
 * chimes, notifies and waits for Start, so a break never begins behind someone's back.
 */
export function PomodoroWidget({ widget, onSetting }: WidgetProps) {
  const { width, height } = useBox();
  const settings = widget.settings as Partial<Record<Phase, number>> & { rounds?: string; sound?: boolean };
  const minutes = (phase: Phase) => settings[phase] ?? DEFAULTS[phase];
  const rounds = Number(settings.rounds ?? 4) || 4;
  const [timer, setTimer] = useState<Timer>(() => load(widget.id));
  const [now, setNow] = useState(() => Date.now());

  const save = (next: Timer) => {
    setTimer(next);
    localStorage.setItem(keyOf(widget.id), JSON.stringify(next));
  };

  const length = minutes(timer.phase) * 60_000;
  const left = timer.endsAt != null ? timer.endsAt - now : (timer.left ?? length);
  const running = timer.endsAt != null;

  // Tick while running; when time is up, move to the next phase and wait for Start.
  useEffect(() => {
    const ends = timer.endsAt;
    if (ends == null) return;
    const finish = () => {
      const done = timer.phase === 'focus' ? timer.done + 1 : timer.phase === 'long' ? 0 : timer.done;
      const phase: Phase = timer.phase !== 'focus' ? 'focus' : done >= rounds ? 'long' : 'short';
      save({ phase, done, endsAt: null, left: null });
      // A focus round finished: Focus log (Settings > Automations) ticks its habit, when it is on.
      if (timer.phase === 'focus') void postJsonApi('/api/v1/automations/focus-log', {}).catch(() => undefined);
      if (settings.sound !== false) chime();
      if ('Notification' in window && Notification.permission === 'granted')
        new Notification(phase === 'focus' ? 'Break over' : 'Time for a break', {
          body: `${PHASE_LABEL[phase]}: ${minutes(phase)} minutes. Press Start when you're ready.`,
        });
    };
    const tick = window.setInterval(() => {
      const at = Date.now();
      setNow(at);
      if (at >= ends) finish();
    }, 250);
    return () => window.clearInterval(tick);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- restarts only when the timer itself changes
  }, [timer]);

  const start = () => {
    if ('Notification' in window && Notification.permission === 'default') void Notification.requestPermission();
    save({ ...timer, endsAt: Date.now() + left, left: null });
    setNow(Date.now());
  };
  const pause = () => save({ ...timer, endsAt: null, left: Math.max(0, left) });
  const skip = () => {
    const done = timer.phase === 'focus' ? timer.done + 1 : timer.phase === 'long' ? 0 : timer.done;
    save({
      phase: timer.phase !== 'focus' ? 'focus' : done >= rounds ? 'long' : 'short',
      done,
      endsAt: null,
      left: null,
    });
  };
  const reset = () => save(fresh);
  // A minute more or less for this phase: saved as its length, and the time left moves with it.
  const nudge = (by: number) => {
    const next = Math.min(LIMITS[timer.phase], Math.max(1, minutes(timer.phase) + by));
    if (next === minutes(timer.phase)) return;
    onSetting?.({ [timer.phase]: next });
    const shift = (next - minutes(timer.phase)) * 60_000;
    if (running) save({ ...timer, endsAt: (timer.endsAt ?? 0) + shift });
    else if (timer.left != null) save({ ...timer, left: Math.max(1000, timer.left + shift) });
  };

  const small = width > 0 && (width < 200 || height < 150);
  const share = Math.min(1, Math.max(0, left / length));
  const radius = 44;
  const around = 2 * Math.PI * radius;
  return (
    <div className={`pomodoro is-${timer.phase}${small ? ' is-small' : ''}`}>
      <div className="pomodoro-face">
        <svg viewBox="0 0 100 100" aria-hidden className="pomodoro-ring">
          <circle cx="50" cy="50" r={radius} className="pomodoro-track" />
          <circle
            cx="50"
            cy="50"
            r={radius}
            className="pomodoro-left"
            strokeDasharray={around}
            strokeDashoffset={around * (1 - share)}
          />
        </svg>
        <div className="pomodoro-time">
          <strong role="timer" aria-live="off">
            {clock(left)}
          </strong>
          <span>{PHASE_LABEL[timer.phase]}</span>
        </div>
      </div>
      <div className="pomodoro-side">
        <div className="pomodoro-length" role="group" aria-label={`${PHASE_LABEL[timer.phase]} length`}>
          <button type="button" aria-label="A minute less" onClick={() => nudge(-1)} disabled={!onSetting}>
            <Minus />
          </button>
          <span>{minutes(timer.phase)} min</span>
          <button type="button" aria-label="A minute more" onClick={() => nudge(1)} disabled={!onSetting}>
            <Plus />
          </button>
        </div>
        <div className="pomodoro-controls">
          <button type="button" className="pomodoro-main" onClick={running ? pause : start}>
            {running ? <Pause aria-hidden /> : <Play aria-hidden />}
            {running ? 'Pause' : timer.left != null ? 'Resume' : 'Start'}
          </button>
          <button type="button" aria-label="Skip to the next part" title="Skip" onClick={skip}>
            <SkipForward />
          </button>
          <button type="button" aria-label="Start over" title="Start over" onClick={reset}>
            <RotateCcw />
          </button>
        </div>
        <p className="pomodoro-rounds" aria-label={`${timer.done} of ${rounds} rounds before a long break`}>
          {Array.from({ length: rounds }, (_, index) => (
            <span key={index} className={index < timer.done ? 'is-done' : undefined} />
          ))}
        </p>
      </div>
    </div>
  );
}
