import { type SystemConfig, putJsonApi } from '../../api';
import { useConfirm } from '../../components/Dialog';
import { Card } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';

type Mode = SystemConfig['compute_mode'];

/** The host-wide accelerator for local AI, photo recognition and document reading (administrators only). */
export function ComputeCard() {
  const config = useApi<SystemConfig>('/api/v1/system/config');
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const modes: Mode[] = ['auto', 'cpu', 'nvidia', 'amd'];
  const select = async (mode: Mode) => {
    if (
      !(await confirm({
        title: `Use ${mode === 'auto' ? 'automatic' : mode.toUpperCase()} acceleration?`,
        description:
          'New installs use it straight away. Apps already installed keep their version until you press Switch on their page.',
      }))
    )
      return;
    await run('compute', () => putJsonApi('/api/v1/system/config', { compute_mode: mode }), 'Compute mode saved');
    void config.reload();
  };
  return (
    // Set once and rarely changed, so it waits folded.
    <Card
      title="AI acceleration"
      description={`Used by local AI models, photo recognition and document reading. Automatic currently uses ${config.data?.resolved_compute_mode?.toUpperCase() || '…'}.`}
      collapsible
      defaultOpen={false}
    >
      <Segmented
        label="Compute mode"
        className="segmented-touch"
        value={config.data?.compute_mode ?? 'auto'}
        disabled={Boolean(pending) || !config.data}
        options={modes.map((mode) => ({
          value: mode,
          label: mode === 'auto' ? 'Automatic' : mode.toUpperCase(),
          disabled: mode !== 'auto' && !config.data?.available_modes.includes(mode),
        }))}
        onChange={(mode) => void select(mode)}
      />
    </Card>
  );
}
