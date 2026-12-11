import { useConfirm } from '../../components/Dialog';
import { useAction } from '../../lib/useAction';

/** What every model list shows: a local model (Ollama) or a speech model (Speaches). */
export type ModelChoice = {
  id: string;
  name: string;
  note: string;
  precision: string;
  download_gb: number;
  memory_gb: number;
  downloaded: boolean;
  in_use?: boolean;
  // Chat models only: the size group it is listed under (``groups``).
  size_group?: string;
};

/** Its size and the memory it needs while loaded, at the precision it is stored in. */
export function sizes(model: ModelChoice): string {
  const precision = model.precision ? `${model.precision}: ` : '';
  return `${precision}${model.download_gb} GB download, about ${model.memory_gb} GB memory.`;
}

/** Remove a downloaded model after the person confirms; ``request`` deletes it on the server. */
export function useRemoveModel(request: (model: ModelChoice) => Promise<unknown>, removed: () => void) {
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const remove = async (model: ModelChoice) => {
    if (
      !(await confirm({
        title: `Remove ${model.name}?`,
        description: `This frees ${model.download_gb} GB of disk space. Choosing it again downloads it again.`,
        confirmLabel: 'Remove',
        tone: 'danger',
      }))
    )
      return;
    if (await run(`remove-${model.id}`, () => request(model), `${model.name} removed`)) removed();
  };
  return { remove, removing: pending?.startsWith('remove-') ? pending.slice('remove-'.length) : '' };
}
