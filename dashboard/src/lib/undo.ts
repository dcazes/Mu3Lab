import { toast } from 'sonner';

/**
 * A switch that saved at once says so, with Undo. Pass an ``id`` to keep one toast per setting;
 * ``undo`` puts the old value back (and reports its own failure, as the save did).
 */
export function toastUndo(message: string, undo: () => void, id?: string) {
  toast.success(message, { id, duration: 8000, action: { label: 'Undo', onClick: () => undo() } });
}
