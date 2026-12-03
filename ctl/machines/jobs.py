"""The worker's jobs for machines (docs/multi-machine-plan.md, 8.7).

Each action is queued with the machine's id (``machine``) in its params. ``setup`` and
``remove`` (of a computer still joining), ``move-app`` and ``delete-old-copy`` (``ctl.machines.moves``)
``wake``, ``sleep`` and ``test-wake`` (``ctl.machines.power``) exist so far; the others are named here so a job queued by a later phase fails with a clear
sentence rather than being skipped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.machines import join, moves, power, registry
from ctl.machines.agent_client import MachineUnreachable
from ctl.tasks.jobs import JobStore, job_params, redact

ACTIONS = frozenset(
    {
        "setup",
        "wake",
        "sleep",
        "test-wake",
        "move-app",
        "delete-old-copy",
        "make-home",
        "remove",
        "forget",
        "update-agent",
    }
)


POWER_WORDS = {
    "wake": "Waking the computer",
    "sleep": "Putting the computer to sleep",
    "test-wake": "Testing sleep and wake",
}


def resources(job: dict[str, Any]) -> tuple[str, ...]:
    """The lock keys a machine job holds while it runs (plan 8.7)."""
    params = job_params(job)
    action = str(job.get("action") or "")
    if action == "make-home":
        return ("platform",)
    if action == "move-app":
        apps = [item for item in params.get("apps", params.get("app", "")).split(",") if item]
        return (
            *(f"app:{app}" for app in apps),
            f"machine:{params.get('target', '')}",
            f"machine:{params.get('source', '')}",
        )
    if action == "delete-old-copy":
        return (f"app:{params.get('app', '')}", f"machine:{params.get('machine', '')}")
    return (f"machine:{params.get('machine', '')}",)


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    job_id, action = str(job["id"]), str(job.get("action") or "")
    actor = str(job.get("actor") or worker_id)
    if action in {"move-app", "delete-old-copy"}:
        moves.execute_claimed(store, job, worker_id, root)
        return
    if action in {"wake", "sleep", "test-wake"}:
        _power(store, job, action, actor)
        return
    if action not in {"setup", "remove"}:
        detail = "Mu3Lab can't do that to a machine yet." if action in ACTIONS else "Mu3Lab doesn't know that job."
        store.transition(job_id, "running", actor=actor, detail="Starting.", step_id=action or "unknown")
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code="not_supported")
        return
    removing = action == "remove"
    store.transition(
        job_id,
        "running",
        actor=actor,
        detail="Removing the computer." if removing else "Setting up the computer.",
        step_id=action,
    )

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    try:
        machine = registry.get(job_params(job).get("machine", ""))
        (join.remove if removing else join.setup)(machine, log, RuntimePaths())
    except (join.SetupFailed, join.JoinRefused, LookupError, OSError) as exc:
        detail = redact(exc.message if isinstance(exc, join.JoinRefused) else str(exc))
        code = "machine_remove_failed" if removing else "machine_setup_failed"
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code=code)
        return
    done = "The computer was removed." if removing else "The computer is ready."
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")


def _power(store: JobStore, job: dict[str, Any], action: str, actor: str) -> None:
    """Run a ``wake``, ``sleep`` or ``test-wake`` job (``ctl.machines.power``)."""
    job_id = str(job["id"])
    store.transition(job_id, "running", actor=actor, detail=f"{POWER_WORDS[action]}.", step_id=action)

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    try:
        machine = registry.get(job_params(job).get("machine", ""))
        if action == "sleep":
            power.sleep(machine, log)
            done = f"{machine.name} is asleep."
        elif action == "wake":
            done = (
                f"{machine.name} is already on."
                if machine.state == "on"
                else f"{machine.name} woke in {power.wake(machine, log):g} s."
            )
        else:
            done = power.test_wake(machine, log)
    except (power.PowerError, LookupError, OSError, MachineUnreachable) as exc:
        code = exc.code if isinstance(exc, power.PowerError) else "power_failed"
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code=code)
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
