import { Check, ChevronDown } from 'lucide-react';
import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from 'react';

export interface PickerOption<T extends string = string> {
  value: T;
  label: string;
  /** Muted words after the label. */
  detail?: ReactNode;
  /** A heading over this and the following options with the same one; keep them together. */
  group?: string;
  icon?: ReactNode;
  disabled?: boolean;
}

/**
 * Mu3Lab's drop-down for five choices or more, in place of the browser's ``<select>``: arrows, Home,
 * End, typing a first letter, Enter and Escape work as they do there. Models keep their ModelPicker.
 */
export function Picker<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  hideLabel = false,
  placeholder = 'Choose…',
}: {
  label: string;
  value: T;
  options: PickerOption<T>[];
  onChange: (value: T) => void;
  disabled?: boolean;
  /** The label is only for screen readers (the row around it already says what this is). */
  hideLabel?: boolean;
  placeholder?: string;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  const current = options.find((option) => option.value === value);
  const optionId = (index: number) => `${id}-${index}`;

  useEffect(() => {
    if (!open) return;
    list.current?.focus();
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);
  useEffect(() => {
    if (open) document.getElementById(`${id}-${active}`)?.scrollIntoView?.({ block: 'nearest' });
  }, [open, active, id]);

  const openList = () => {
    setActive(
      Math.max(
        0,
        options.findIndex((option) => option.value === value),
      ),
    );
    setOpen(true);
  };
  const pick = (option: PickerOption<T> | undefined) => {
    if (!option || option.disabled) return;
    setOpen(false);
    button.current?.focus();
    if (option.value !== value) onChange(option.value);
  };
  /** The next option that can be chosen, from ``from`` going by ``step``. */
  const seek = (from: number, step: number, matches = (_: PickerOption<T>) => true) => {
    for (let moved = 1; moved <= options.length; moved += 1) {
      const index = from + step * moved;
      const at = ((index % options.length) + options.length) % options.length;
      if (!options[at].disabled && matches(options[at])) return at;
    }
    return active;
  };
  const onKey = (event: KeyboardEvent) => {
    const { key } = event;
    if (key === 'Tab') return setOpen(false);
    if (key === 'ArrowDown') setActive(seek(active, 1));
    else if (key === 'ArrowUp') setActive(seek(active, -1));
    else if (key === 'Home') setActive(seek(-1, 1));
    else if (key === 'End') setActive(seek(options.length, -1));
    else if (key === 'Enter' || key === ' ') pick(options[active]);
    else if (key === 'Escape') {
      setOpen(false);
      button.current?.focus();
    } else if (key.length === 1 && !event.ctrlKey && !event.metaKey)
      setActive(seek(active, 1, (option) => option.label.toLowerCase().startsWith(key.toLowerCase())));
    else return;
    event.preventDefault();
  };

  const sections: { group: string; items: { option: PickerOption<T>; index: number }[] }[] = [];
  options.forEach((option, index) => {
    const group = option.group ?? '';
    if (sections[sections.length - 1]?.group !== group) sections.push({ group, items: [] });
    sections[sections.length - 1].items.push({ option, index });
  });

  return (
    <div className="picker" ref={root}>
      <span className={hideLabel ? 'sr-only' : 'picker-label'} id={`${id}-label`}>
        {label}
      </span>
      <button
        ref={button}
        type="button"
        className="picker-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-labelledby={`${id}-label ${id}-value`}
        disabled={disabled}
        onClick={() => (open ? setOpen(false) : openList())}
      >
        <span id={`${id}-value`}>
          {current?.icon}
          {current?.label ?? placeholder}
        </span>
        <ChevronDown aria-hidden="true" />
      </button>
      {open && (
        <ul
          ref={list}
          className="picker-list"
          role="listbox"
          tabIndex={-1}
          aria-labelledby={`${id}-label`}
          aria-activedescendant={optionId(active)}
          onKeyDown={onKey}
        >
          {sections.map((section) => (
            <li key={section.group} role="presentation">
              <ul role={section.group ? 'group' : 'presentation'} aria-label={section.group || undefined}>
                {section.group && (
                  <li role="presentation" className="picker-group">
                    {section.group}
                  </li>
                )}
                {section.items.map(({ option, index }) => (
                  <li
                    key={option.value}
                    id={optionId(index)}
                    role="option"
                    aria-selected={option.value === value}
                    aria-disabled={option.disabled || undefined}
                    className={`picker-option${index === active ? ' is-active' : ''}`}
                    onMouseMove={() => setActive(index)}
                    onClick={() => pick(option)}
                  >
                    {option.icon}
                    <span className="picker-option-text">
                      {option.label}
                      {option.detail && <small>{option.detail}</small>}
                    </span>
                    {option.value === value && <Check aria-hidden="true" />}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
