import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { accentTokens, ACCENTS, contrast, surfaceTokens, THEMES } from '../lib/themes';
import { ConfirmProvider, useConfirm } from './Dialog';
import { Picker } from './Picker';
import { SaveBar } from './SaveBar';
import { Segmented } from './Segmented';
import { ShowMore } from './ShowMore';

afterEach(cleanup);

describe('Segmented', () => {
  it('is one tab stop, and arrows move and choose, skipping nothing but the disabled', () => {
    const onChange = vi.fn();
    function Choice() {
      const [value, setValue] = useState('a');
      return (
        <Segmented
          label="Choice"
          value={value}
          options={['a', 'b', 'c'].map((v) => ({ value: v, label: v, disabled: v === 'b' }))}
          onChange={(next) => {
            setValue(next);
            onChange(next);
          }}
        />
      );
    }
    render(<Choice />);
    const first = screen.getByRole('radio', { name: 'a' });
    expect(screen.getAllByRole('radio').map((radio) => radio.tabIndex)).toEqual([0, -1, -1]);
    first.focus();
    fireEvent.keyDown(first, { key: 'ArrowRight' });
    expect(onChange).toHaveBeenCalledWith('c');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'c' }));
  });
});

describe('Picker', () => {
  it('works from the keyboard and gives focus back to its button', () => {
    const onChange = vi.fn();
    render(
      <Picker
        label="Copy every"
        value="1"
        options={[
          { value: '1', label: 'Hour' },
          { value: '2', label: 'Day', disabled: true },
          { value: '3', label: 'Week' },
        ]}
        onChange={onChange}
      />,
    );
    const button = screen.getByRole('button', { name: 'Copy every Hour' });
    fireEvent.click(button);
    const list = screen.getByRole('listbox');
    expect(document.activeElement).toBe(list);
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    fireEvent.keyDown(list, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith('3');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(document.activeElement).toBe(button);
  });
});

describe('SaveBar and ShowMore', () => {
  it('shows the bar only while unsaved, and folds rows until asked', () => {
    const onSave = vi.fn();
    const { rerender } = render(<SaveBar show={false} onSave={onSave} onCancel={vi.fn()} />);
    expect(screen.queryByRole('button')).toBeNull();
    rerender(<SaveBar show onSave={onSave} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(onSave).toHaveBeenCalled();

    rerender(
      <ShowMore count={2}>
        <p>hidden row</p>
      </ShowMore>,
    );
    expect(screen.queryByText('hidden row')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '2 more' }));
    expect(screen.getByText('hidden row')).toBeInTheDocument();
  });
});

describe('confirmations', () => {
  function Ask({ tone }: { tone?: 'danger' }) {
    const confirm = useConfirm();
    return <button onClick={() => void confirm({ title: 'Sure?', confirmLabel: 'Yes', tone })}>Ask</button>;
  }
  it.each([
    ['danger' as const, 'Cancel'],
    [undefined, 'Yes'],
  ])('starts a %s confirmation on %s and gives focus back after', async (tone, expected) => {
    render(
      <ConfirmProvider>
        <Ask tone={tone} />
      </ConfirmProvider>,
    );
    const opener = screen.getByRole('button', { name: 'Ask' });
    opener.focus();
    fireEvent.click(opener);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: expected }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });
});

describe('accent colours', () => {
  it.each(ACCENTS)('%s keeps button words and accent text readable', (accent) => {
    for (const dark of [false, true]) {
      const tokens = accentTokens(accent, dark);
      expect(contrast(tokens['--on-accent'], tokens['--accent'])).toBeGreaterThanOrEqual(4.5);
      for (const surface of Object.values(surfaceTokens(accent, dark)).filter((_, index) => index < 3))
        expect(contrast(tokens['--accent-text'], surface)).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('page colours', () => {
  // The words' colours are fixed; the page and cards behind them are tinted with the accent.
  const css = readFileSync('src/styles/tokens.css', 'utf8');
  const [light, dark] = css.split(":root[data-theme='dark'] {");
  const word = (sheet: string, name: string) => sheet.match(new RegExp(`${name}: (#[0-9a-f]{6});`))![1];
  it.each([...new Set([...ACCENTS, ...THEMES.map((theme) => theme.accent)])])(
    '%s leaves every shade of text readable on the page, cards and a hovered row',
    (accent) => {
      for (const [sheet, isDark] of [
        [light, false],
        [dark, true],
      ] as const)
        for (const surface of Object.values(surfaceTokens(accent, isDark)))
          for (const name of ['--text', '--text-2', '--text-3'])
            expect(contrast(word(sheet, name), surface)).toBeGreaterThanOrEqual(4.5);
    },
  );
});
