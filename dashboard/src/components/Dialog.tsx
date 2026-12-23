import { X } from 'lucide-react';
import { createContext, type ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { Button } from './Button';

export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  footer,
  icon,
  size = 'md',
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  /** Shown before the title, such as the app's icon. */
  icon?: ReactNode;
  /**
   * `drawer` slides in from the right at full height; `sheet` is a floating panel only as tall as
   * its content, at the right. Both rise from the bottom on phones. `gallery` takes most of the window.
   */
  size?: 'md' | 'lg' | 'drawer' | 'sheet' | 'gallery';
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const focused = useRef<Element | null>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!open || !dialog) return;
    // The dialog leaves the page when it closes, so the browser cannot give focus back by itself.
    const opener = document.activeElement as HTMLElement | null;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    // React's autoFocus runs while the dialog is still closed, and showModal()
    // then focuses the first button (Close). Focus the intended control instead,
    // so typing and pressing Enter submits the form rather than closing it.
    dialog.querySelector<HTMLElement>('[data-autofocus]')?.focus();
    return () => {
      if (typeof dialog.close === 'function') dialog.close();
      else dialog.removeAttribute('open');
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);
  // A step that replaces the dialog's contents removes what had focus; move on to the new step's control.
  useEffect(() => {
    if (open && focused.current && !focused.current.isConnected)
      ref.current?.querySelector<HTMLElement>('[data-autofocus], input, button')?.focus();
  });
  if (!open) return null;
  return (
    <dialog
      ref={ref}
      className={`dialog dialog-${size}`}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onFocus={(event) => {
        focused.current = event.target;
      }}
      onMouseDown={(event) => {
        // A stray click beside a form must not throw away what was typed (Escape and Close still do).
        if (event.target === event.currentTarget && !event.currentTarget.querySelector('form, input, textarea, select'))
          onClose();
      }}
    >
      <div className="dialog-panel">
        <header className={`dialog-header${icon ? ' has-icon' : ''}`}>
          {icon}
          <div className="dialog-heading">
            <h2>{title}</h2>
            {description && <p>{description}</p>}
          </div>
          <Button variant="ghost" size="sm" icon={X} aria-label="Close" onClick={onClose} />
        </header>
        {children && <div className="dialog-body">{children}</div>}
        {footer && <footer className="dialog-footer">{footer}</footer>}
      </div>
    </dialog>
  );
}

export interface ConfirmOptions {
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  tone?: 'primary' | 'danger';
}

type Confirm = (options: ConfirmOptions) => Promise<boolean>;
const ConfirmContext = createContext<Confirm | null>(null);

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<(ConfirmOptions & { resolve: (value: boolean) => void }) | null>(null);
  const confirm = useCallback<Confirm>(
    (options) => new Promise<boolean>((resolve) => setRequest({ ...options, resolve })),
    [],
  );
  const settle = (value: boolean) => {
    request?.resolve(value);
    setRequest(null);
  };
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Dialog
        open={Boolean(request)}
        onClose={() => settle(false)}
        title={request?.title || ''}
        description={request?.description}
        footer={
          <>
            {/* A destructive confirmation starts on Cancel, so a stray Enter loses nothing. */}
            <Button onClick={() => settle(false)} data-autofocus={request?.tone === 'danger' || undefined}>
              Cancel
            </Button>
            <Button
              variant={request?.tone === 'danger' ? 'danger' : 'primary'}
              onClick={() => settle(true)}
              data-autofocus={request?.tone !== 'danger' || undefined}
            >
              {request?.confirmLabel || 'Continue'}
            </Button>
          </>
        }
      />
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): Confirm {
  const confirm = useContext(ConfirmContext);
  if (!confirm) throw new Error('useConfirm must be used inside ConfirmProvider');
  return confirm;
}
