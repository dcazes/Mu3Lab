import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { HomeWidget } from '../../../api';
import { PomodoroWidget } from './PomodoroWidget';

const widget = (settings: object) => ({ id: 'p1', kind: 'pomodoro', x: 0, y: 0, w: 3, h: 3, settings }) as HomeWidget;

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.useRealTimers();
});

describe('Pomodoro', () => {
  it('moves to a short break when focus time is up, and waits for Start', () => {
    vi.useFakeTimers();
    render(<PomodoroWidget widget={widget({ focus: 1, sound: false })} onConfigure={() => {}} onSetting={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    act(() => void vi.advanceTimersByTime(61_000));
    expect(screen.getByText('Short break')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Start' })).toBeTruthy();
    expect(screen.getByRole('timer').textContent).toBe('5:00');
  });

  it('changes the length a minute at a time without edit mode', () => {
    const onSetting = vi.fn();
    render(<PomodoroWidget widget={widget({})} onConfigure={() => {}} onSetting={onSetting} />);
    fireEvent.click(screen.getByRole('button', { name: 'A minute more' }));
    expect(onSetting).toHaveBeenCalledWith({ focus: 26 });
  });
});
