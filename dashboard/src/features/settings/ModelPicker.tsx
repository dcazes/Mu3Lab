import { ChevronDown } from 'lucide-react';
import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from 'react';
import { Button } from '../../components/Button';
import { Badge } from '../../components/Status';
import { type ModelChoice, sizes } from './ModelChoices';

/** How well a model fits this computer: its group in the list, badge and meter colour. */
export const FITS: Record<string, { group: string; label: string; tone: 'green' | 'amber' | 'gray' }> = {
  good: { group: 'Runs well here', label: 'Runs well here', tone: 'green' },
  slow: { group: 'Slow here', label: 'Slow here', tone: 'amber' },
  too_big: { group: 'Too big for this computer now', label: 'Too big for this computer now', tone: 'gray' },
};
const GROUP_ORDER = ['Runs well here', 'Slow here', 'Too big for this computer now'];

type Fit = Partial<{ fit: string }>;

/**
 * One model setting as a drop-down: the chosen model on the button, and a short list to change it.
 * Models are grouped by how well they run here; only the highlighted row shows its long description.
 * Downloaded models nothing uses can be removed from the line below.
 */
export function ModelPicker<M extends ModelChoice & Fit>({
  label,
  models,
  value,
  onChange,
  disabled = false,
  locked = false,
  readOnly = false,
  badges,
  actions,
  below,
  remove,
  removing = '',
  note,
}: {
  label: string;
  models: M[];
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
  /** The choice cannot change, though unused downloads can still be removed. */
  locked?: boolean;
  readOnly?: boolean;
  badges?: (model: M) => ReactNode;
  /** Shown next to the chosen model, such as Try it. */
  actions?: (model: M) => ReactNode;
  below?: (model: M) => ReactNode;
  remove?: (model: M) => void;
  removing?: string;
  note?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  // Grouped by fit when the models carry one; otherwise one flat list in the given order.
  const grouped = models.some((model) => model.fit);
  const sections = (grouped ? GROUP_ORDER.concat('') : ['']).map((title) => ({
    title,
    members: models.filter((model) => (grouped ? (FITS[model.fit ?? '']?.group ?? '') === title : true)),
  }));
  const flat = sections.flatMap((section) => section.members);
  const current = models.find((model) => model.id === value);
  const maxMemory = Math.max(1, ...models.map((model) => model.memory_gb));
  const inert = disabled || readOnly || locked;
  const optionId = (model: M) => `${id}-${model.id}`;
  const highlighted = flat[active];

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', close);
    return () => document.removeEventListener('mousedown', close);
  }, [open]);
  useEffect(() => {
    if (open) list.current?.focus();
  }, [open]);

  const openList = () => {
    setActive(
      Math.max(
        0,
        flat.findIndex((model) => model.id === value),
      ),
    );
    setOpen(true);
  };
  const pick = (model: M) => {
    onChange(model.id);
    setOpen(false);
    button.current?.focus();
  };
  const onKey = (event: KeyboardEvent) => {
    const last = flat.length - 1;
    if (event.key === 'ArrowDown') setActive((index) => Math.min(last, index + 1));
    else if (event.key === 'ArrowUp') setActive((index) => Math.max(0, index - 1));
    else if (event.key === 'Home') setActive(0);
    else if (event.key === 'End') setActive(last);
    else if (event.key === 'Enter' || event.key === ' ') {
      if (highlighted) pick(highlighted);
    } else if (event.key === 'Escape' || event.key === 'Tab') {
      setOpen(false);
      if (event.key === 'Escape') button.current?.focus();
      return;
    } else return;
    event.preventDefault();
  };

  const removable = remove && !readOnly ? models.filter((model) => model.downloaded && !model.in_use) : [];
  const fit = FITS[current?.fit ?? ''];
  return (
    <div className="model-picker" ref={root}>
      <span className="model-picker-label" id={`${id}-label`}>
        {label}
      </span>
      <div className="model-picker-line">
        <button
          ref={button}
          type="button"
          className="model-picker-button"
          aria-haspopup="listbox"
          aria-expanded={open}
          aria-labelledby={`${id}-label ${id}-value`}
          disabled={inert}
          onClick={() => (open ? setOpen(false) : openList())}
        >
          <span className="model-picker-value" id={`${id}-value`}>
            <strong>{current?.name ?? 'Choose a model'}</strong>
            {current?.downloaded && <Badge>Downloaded</Badge>}
            {fit && <Badge tone={fit.tone}>{fit.label}</Badge>}
          </span>
          <ChevronDown aria-hidden="true" />
        </button>
        {current && actions?.(current)}
      </div>
      {open && (
        <div className="model-picker-pop">
          {/* What the bars measure: free memory isn't known here, so they compare the models with each other. */}
          {grouped && <p className="model-picker-scale">Bars: memory each needs; a full bar is {maxMemory} GB.</p>}
          <ul
            ref={list}
            className="model-picker-list"
            role="listbox"
            tabIndex={0}
            aria-labelledby={`${id}-label`}
            aria-activedescendant={highlighted ? optionId(highlighted) : undefined}
            onKeyDown={onKey}
          >
            {sections
              .filter((section) => section.members.length)
              .map((section) => (
                <li key={section.title} role="presentation">
                  <ul role={section.title ? 'group' : 'presentation'} aria-label={section.title || undefined}>
                    {section.title && (
                      <li role="presentation" className="model-picker-group">
                        {section.title}
                      </li>
                    )}
                    {section.members.map((model) => {
                      const modelFit = FITS[model.fit ?? ''];
                      return (
                        <li
                          key={model.id}
                          id={optionId(model)}
                          role="option"
                          aria-selected={model.id === value}
                          className={`model-picker-option${model === highlighted ? ' is-active' : ''}`}
                          onMouseMove={() => setActive(flat.indexOf(model))}
                          onClick={() => pick(model)}
                        >
                          <strong>{model.name}</strong>
                          {model.fit && (
                            <span
                              className={`model-picker-meter tone-${modelFit?.tone ?? 'gray'}`}
                              role="img"
                              aria-label={`Needs about ${model.memory_gb} GB of memory, of ${maxMemory} GB for the largest`}
                              title={`Needs about ${model.memory_gb} GB of memory, of ${maxMemory} GB for the largest`}
                            >
                              <i style={{ width: `${Math.max(6, (model.memory_gb / maxMemory) * 100)}%` }} />
                            </span>
                          )}
                          <span className="model-picker-size">
                            {model.download_gb} GB download · needs {model.memory_gb} GB memory
                          </span>
                          {model.downloaded && <Badge>Downloaded</Badge>}
                          {badges?.(model)}
                        </li>
                      );
                    })}
                  </ul>
                </li>
              ))}
          </ul>
          {highlighted && (
            <p className="model-picker-detail">
              {highlighted.note} {sizes(highlighted)}
            </p>
          )}
        </div>
      )}
      {current && below?.(current)}
      {note}
      {removable.length > 0 && (
        <details className="model-picker-remove">
          <summary>
            {removable.length} downloaded {removable.length === 1 ? 'model' : 'models'} you can remove
          </summary>
          <ul>
            {removable.map((model) => (
              <li key={model.id}>
                <span>
                  {model.name} <small className="muted">{model.download_gb} GB</small>
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  loading={removing === model.id}
                  aria-label={`Remove ${model.name}`}
                  onClick={() => remove?.(model)}
                >
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
