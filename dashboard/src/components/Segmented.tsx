import type { ReactNode } from 'react';
import { rovingKeys } from '../lib/roving';

/** Two to four choices side by side (more than that: Picker). One tab stop; arrows move and choose. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  className = '',
}: {
  label: string;
  value: T;
  options: { value: T; label: ReactNode; title?: string; disabled?: boolean }[];
  onChange: (value: T) => void;
  disabled?: boolean;
  className?: string;
}) {
  const stop = options.some((option) => option.value === value) ? value : options[0]?.value;
  return (
    <div
      className={`segmented${options.length > 3 ? ' segmented-many' : ''} ${className}`.trim()}
      role="radiogroup"
      aria-label={label}
      onKeyDown={rovingKeys}
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={option.value === value}
          tabIndex={option.value === stop ? 0 : -1}
          title={option.title}
          disabled={disabled || option.disabled}
          onClick={() => option.value !== value && onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
