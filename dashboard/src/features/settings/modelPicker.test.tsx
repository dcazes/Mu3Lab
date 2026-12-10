import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { ModelPicker } from './ModelPicker';

afterEach(cleanup);

const model = (id: string, name: string, fit: string) => ({
  id,
  name,
  note: `${name} note.`,
  precision: 'Q4',
  download_gb: 2,
  memory_gb: 4,
  downloaded: false,
  fit,
});

function Harness() {
  const [value, setValue] = useState('a');
  return (
    <>
      <ModelPicker
        label="Chat model"
        models={[model('a', 'Alpha', 'good'), model('b', 'Beta', 'slow'), model('c', 'Gamma', 'slow')]}
        value={value}
        onChange={setValue}
      />
      <output>{value}</output>
    </>
  );
}

describe('ModelPicker', () => {
  it('picks a model with the arrow keys and Enter, and Escape closes without changing', () => {
    render(<Harness />);
    const button = screen.getByRole('button', { name: /Chat model/ });
    expect(button).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(button);
    const list = screen.getByRole('listbox');
    expect(button).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('group', { name: 'Slow here' })).toBeInTheDocument();
    // Only the highlighted row's description is shown.
    expect(screen.getByText(/Alpha note\./)).toBeInTheDocument();
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    fireEvent.keyDown(list, { key: 'ArrowDown' });
    expect(list.getAttribute('aria-activedescendant')).toBe(screen.getByRole('option', { name: /Gamma/ }).id);
    expect(screen.queryByText(/Alpha note\./)).not.toBeInTheDocument();
    fireEvent.keyDown(list, { key: 'Escape' });
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('a');
    fireEvent.click(button);
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'End' });
    fireEvent.keyDown(screen.getByRole('listbox'), { key: 'Enter' });
    expect(screen.getByRole('status')).toHaveTextContent('c');
    expect(button).toHaveTextContent('Gamma');
  });
});
