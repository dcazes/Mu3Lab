import { createContext, type ReactNode, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { type JobResponse, type MachineSummary, postApi, postJsonApi, type Service } from '../../api';
import { useConfirm } from '../../components/Dialog';
import { isRunning, launchTarget } from '../../lib/services';
import { useAction } from '../../lib/useAction';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';
import { displayName } from './machineText';

/** An app opens by itself when its machine is on; it is given up on after this long. */
const OPEN_FOR_MS = 10 * 60 * 1000;

type Wake = (machine: MachineSummary, app?: Service) => Promise<boolean>;
const WakeContext = createContext<Wake | null>(null);

type MachineAction = 'wake' | 'sleep' | 'test-wake';
type MachineJob = (machine: MachineSummary, action: MachineAction) => Promise<boolean>;
const MachineJobContext = createContext<MachineJob | null>(null);

/**
 * Waking a machine from wherever a person finds it asleep (a tile, the banner). An administrator
 * confirms, then follows the job; once its machine is on and the app runs, a toast offers to open it.
 * A member asks the administrators instead. Resolves true when the wake or the ask went out.
 */
export function WakeProvider({ children }: { children: ReactNode }) {
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();
  const { data, refresh } = useDashboard();
  const { run } = useAction();
  const [jobId, setJobId] = useState<string | null>(null);
  // The app to open once its machine is on; nothing is drawn for it, so it is not state.
  const opening = useRef<{ app: string; job: string; at: number } | null>(null);

  const wake = useCallback<Wake>(
    async (machine, app) => {
      if (machine.state === 'waking') {
        toast(`${displayName(machine.name)} is waking up. It will be ready in a moment.`);
        return false;
      }
      if (!isAdmin) {
        if (
          !(await confirm({
            title: `${displayName(machine.name)} ${machine.state === 'offline' ? 'isn’t answering' : 'is asleep'}. Ask an administrator to wake it?`,
            confirmLabel: 'Ask',
          }))
        )
          return false;
        const asked = await run(
          'ask',
          () => postJsonApi(`/api/v1/machines/${machine.id}/wake-requests`, { app: app?.id ?? '' }),
          "Asked. You'll get a notification when it's awake.",
        );
        return asked !== undefined;
      }
      const confirmed = await confirm({
        title: `Wake ${displayName(machine.name)}?`,
        description: app ? `${app.name} will open when it's ready.` : undefined,
        confirmLabel: 'Wake',
      });
      if (!confirmed) return false;
      const started = await run('wake', () => postApi<JobResponse>(`/api/v1/machines/${machine.id}/wake`));
      if (!started) return false;
      setJobId(started.job.id);
      if (app) opening.current = { app: app.id, job: started.job.id, at: Date.now() };
      return true;
    },
    [isAdmin, confirm, run],
  );

  // Starts a wake, sleep or test job and follows it in the job dialog; false when the server refused (a toast says why).
  const startJob = useCallback<MachineJob>(
    async (machine, action) => {
      const started = await run(action, () => postApi<JobResponse>(`/api/v1/machines/${machine.id}/${action}`));
      if (started) setJobId(started.job.id);
      return Boolean(started);
    },
    [run],
  );

  useEffect(() => {
    const waiting = opening.current;
    if (!waiting) return;
    const app = data.services.services.find((service) => service.id === waiting.app);
    const machine = data.machines?.find((item) => item.id === app?.machine);
    const failed = data.jobs.jobs.find((job) => job.id === waiting.job)?.state === 'failed';
    if (failed || Date.now() - waiting.at > OPEN_FOR_MS) opening.current = null;
    else if (app && machine?.state === 'on' && isRunning(app)) {
      opening.current = null;
      const target = launchTarget(app);
      // A toast's button, not window.open: a pop-up not started by a click is blocked.
      if (target)
        toast.success(`${app.name} is ready.`, {
          action: { label: 'Open', onClick: () => window.open(target.url, '_blank', 'noopener,noreferrer') },
          duration: 60_000,
        });
    }
  }, [data]);

  return (
    <WakeContext.Provider value={wake}>
      <MachineJobContext.Provider value={startJob}>{children}</MachineJobContext.Provider>
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          void refresh();
        }}
      />
    </WakeContext.Provider>
  );
}

export function useWake(): Wake {
  const wake = useContext(WakeContext);
  if (!wake) throw new Error('useWake must be used inside WakeProvider');
  return wake;
}

/** Start a sleep, test or wake job for a machine and follow it in the job dialog. */
export function useMachineJob(): MachineJob {
  const start = useContext(MachineJobContext);
  if (!start) throw new Error('useMachineJob must be used inside WakeProvider');
  return start;
}

/** Wake an app's machine (or ask), from a click on its asleep tile; false when the machine is not known. */
export function useWakeApp() {
  const wake = useWake();
  const { machines } = useDashboard().data;
  return useCallback(
    (app: Service) => {
      const machine = machines?.find((item) => item.id === app.machine);
      return machine ? wake(machine, app) : Promise.resolve(false);
    },
    [wake, machines],
  );
}
