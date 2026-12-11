import type { ReactNode } from 'react';
import { Button } from './Button';

/**
 * The one place a form with several fields saves, pinned to the bottom of the page while something
 * is unsaved. Render it last inside the form (or the page); without ``onSave`` its button submits.
 */
export function SaveBar({
  show,
  note = 'Not saved yet: nothing changes until you save.',
  label = 'Save',
  saving = false,
  disabled = false,
  onSave,
  onCancel,
}: {
  show: boolean;
  note?: ReactNode;
  label?: string;
  saving?: boolean;
  disabled?: boolean;
  onSave?: () => void;
  onCancel: () => void;
}) {
  if (!show) return null;
  return (
    <div className="save-bar" role="region" aria-label="Unsaved changes">
      <span>{note}</span>
      <Button onClick={onCancel} disabled={saving}>
        Cancel
      </Button>
      <Button
        type={onSave ? 'button' : 'submit'}
        variant="primary"
        loading={saving}
        disabled={disabled}
        onClick={onSave}
      >
        {label}
      </Button>
    </div>
  );
}
