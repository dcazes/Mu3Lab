import { useEffect, useRef, useState } from 'react';
import { postFileApi, type TranscriptResponse } from '../api';
import { errorText } from './format';

export type Dictation = 'idle' | 'recording' | 'working';
// Long enough for a dream or a list; the server takes about five minutes.
const LONGEST_MS = 4 * 60 * 1000;

/**
 * Speak instead of typing: ``toggle`` starts recording from the microphone, and again stops it and
 * sends it to the household's speech model, then calls ``onText`` with the words. ``level`` (0–1)
 * follows the voice while recording, for a meter.
 */
export function useDictation(onText: (text: string) => void, onError: (message: string) => void) {
  const [state, setState] = useState<Dictation>('idle');
  const [level, setLevel] = useState(0);
  const [seconds, setSeconds] = useState(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const stopAll = useRef<() => void>(() => undefined);
  const handlers = useRef({ onText, onError });
  useEffect(() => {
    handlers.current = { onText, onError };
  });
  useEffect(() => () => stopAll.current(), []);

  const start = async () => {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      handlers.current.onError('This browser cannot record. Try Chrome, Edge, Firefox or Safari.');
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      handlers.current.onError('Mu3Lab may not use the microphone. Allow it in the browser’s site settings.');
      return;
    }
    const chunks: Blob[] = [];
    const media = new MediaRecorder(stream);
    const audio = new AudioContext();
    const analyser = audio.createAnalyser();
    audio.createMediaStreamSource(stream).connect(analyser);
    const samples = new Uint8Array(analyser.fftSize);
    const began = Date.now();
    const meter = window.setInterval(() => {
      analyser.getByteTimeDomainData(samples);
      let peak = 0;
      for (const value of samples) peak = Math.max(peak, Math.abs(value - 128));
      setLevel(Math.min(1, peak / 64));
      setSeconds(Math.floor((Date.now() - began) / 1000));
      if (Date.now() - began > LONGEST_MS && media.state === 'recording') media.stop();
    }, 100);
    stopAll.current = () => {
      window.clearInterval(meter);
      stream.getTracks().forEach((track) => track.stop());
      void audio.close().catch(() => undefined);
      if (media.state === 'recording') media.stop();
    };
    media.ondataavailable = (event) => chunks.push(event.data);
    media.onstop = async () => {
      stopAll.current();
      setLevel(0);
      setState('working');
      try {
        const blob = new Blob(chunks, { type: media.mimeType || 'audio/webm' });
        const reply = await postFileApi<TranscriptResponse>('/api/v1/home/transcribe', blob);
        handlers.current.onText(reply.text);
      } catch (cause) {
        handlers.current.onError(errorText(cause));
      } finally {
        setState('idle');
      }
    };
    recorder.current = media;
    media.start();
    setSeconds(0);
    setState('recording');
  };

  const toggle = () => {
    if (state === 'recording') recorder.current?.stop();
    else if (state === 'idle') void start();
  };
  return { state, level, seconds, toggle };
}
