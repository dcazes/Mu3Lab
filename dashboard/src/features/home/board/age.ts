import { useSyncExternalStore } from 'react';

/** How old something is, in words: "just now", "4 min ago", "3 h ago", and its date once over a day old. */
export function ageText(at: number, short = false) {
  const age = Math.max(0, Date.now() - at) / 1000;
  const ago = short ? '' : ' ago';
  if (age < 60) return short ? 'now' : 'just now';
  if (age < 3600) return `${Math.floor(age / 60)} min${ago}`;
  if (age < 86_400) return `${Math.floor(age / 3600)} h${ago}`;
  const date = new Date(at);
  const day = date.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  return short ? day : `${day}, ${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
}

// One clock for every widget's age, only while something shows it.
const listeners = new Set<() => void>();
let timer = 0;
let ticks = 0;

function subscribe(listener: () => void) {
  listeners.add(listener);
  timer ||= window.setInterval(() => {
    ticks += 1;
    listeners.forEach((each) => each());
  }, 30_000);
  return () => {
    listeners.delete(listener);
    if (listeners.size) return;
    window.clearInterval(timer);
    timer = 0;
  };
}

/** Draws again twice a minute, so ages on screen stay true. */
export const useClockTick = () => useSyncExternalStore(subscribe, () => ticks);
