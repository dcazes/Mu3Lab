"""The worker's jobs for machines (docs/multi-machine-plan.md, 8.7).

Each action is queued with the machine's id (``machine``) in its params. ``setup`` and
``remove`` (of a computer still joining, or a joined one: ``ctl.machines.leaving``), ``forget``, ``update-agent``
(``ctl.machines.versions``), ``move-app``, ``delete-old-copy`` and ``delete-previous-home`` (``ctl.machines.moves``), ``clear-old-copies``
(``ctl.machines.old_copies``), ``wake``, ``sleep`` and
``test-wake`` (``ctl.machines.power``) exist so far; ``make-home`` runs as its own unit, and a job named for a
phase that isn't built fails with a clear sentence rather than being skipped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ctl.alerts import checks as alert_checks
from ctl.drives import transfer
from ctl.host.runtime import RuntimePaths
from ctl.machines import join, leaving, moves, old_copies, power, readdress, registry, standby, turn_off, versions
from ctl.machines.agent_client import MachineUnreachable
from ctl.status import resource_usage
from ctl.tasks.jobs import JobStore, job_params, redact

ACTIONS = frozenset(
    {
        "setup",
        "wake",
        "sleep",
        "test-wake",
        "move-app",
        "delete-old-copy",
        "delete-previous-home",
        old_copies.ACTION,
        "make-home",
        "remove",
        "forget",
        "update-agent",
        "stand-in-setup",
        "stand-in-copy",
        "stand-in-off",
        "readdress",
        "start-mu3lab",
        "stop-mu3lab",
    }
)


STANDBY_WORDS = {
    "start-mu3lab": "Starting Mu3Lab on the computer",
    "stop-mu3lab": "Stopping Mu3Lab on the computer",
    "readdress": "Setting the apps up for the home's address",
    "stand-in-setup": "Setting the computer up to stand in",
    "stand-in-copy": "Copying the core",
    "stand-in-off": "Switching standing in off",
}
POWER_WORDS = {
    "wake": "Waking the computer",
    "sleep": "Putting the computer to sleep",
    "test-wake": "Testing sleep and wake",
}


def moving(params: dict[str, str]) -> list[str]:
    """The apps a ``move-app`` job moves."""
    return [item for item in params.get("apps", params.get("app", "")).split(",") if item]


def resources(job: dict[str, Any]) -> tuple[str, ...]:
    """The lock keys a machine job holds while it runs (plan 8.7)."""
    params = job_params(job)
    action = str(job.get("action") or "")
    if action in {"make-home", old_copies.ACTION}:
        return ("platform",)
    if action == "move-app":
        return (
            *(f"app:{app}" for app in moving(params)),
            f"machine:{params.get('target', '')}",
            f"machine:{params.get('source', '')}",
        )
    if action == "delete-old-copy":
        return (f"app:{params.get('app', '')}", f"machine:{params.get('machine', '')}")
    return (f"machine:{params.get('machine', '')}",)


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    job_id, action = str(job["id"]), str(job.get("action") or "")
    actor = str(job.get("actor") or worker_id)
    if action in {"move-app", "delete-old-copy", "delete-previous-home"}:
        moves.execute_claimed(store, job, worker_id, root)
        return
    if action == old_copies.ACTION:
        _clear_old_copies(store, job_id, actor)
        return
    if action in {"wake", "sleep", "test-wake"}:
        _power(store, job, action, actor)
        return
    if action in STANDBY_WORDS:
        _standby(store, job, action, actor)
        return
    if action in {"forget", "update-agent"} or (action == "remove" and not _joining(job)):
        _leave_or_update(store, job, action, actor)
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


def _clear_old_copies(store: JobStore, job_id: str, actor: str) -> None:
    """Run the ``clear-old-copies`` job the daily clean-up queues (``ctl.machines.old_copies``)."""
    store.transition(job_id, "running", actor=actor, detail="Clearing old copies.", step_id="delete_old_copy")
    try:
        done = old_copies.clear(lambda line: store.append_event(job_id, "log", redact(line)))
    except (moves.MoveFailed, LookupError, OSError) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="old_copy_delete_failed")
        return
    resource_usage.disk_stale.set()  # only after a success: a failure waits for tomorrow's clean-up
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")


def _joining(job: dict[str, Any]) -> bool:
    """Whether a ``remove`` job is for a computer that never finished joining (or no longer exists)."""
    try:
        return registry.get(job_params(job).get("machine", "")).state == "joining"
    except LookupError:
        return True


def _leave_or_update(store: JobStore, job: dict[str, Any], action: str, actor: str) -> None:
    """Run a ``remove`` (of a machine that finished joining), ``forget`` or ``update-agent`` job."""
    job_id = str(job["id"])
    words = {
        "remove": "Removing the computer.",
        "forget": "Forgetting the computer.",
        "update-agent": "Updating the computer.",
    }
    store.transition(job_id, "running", actor=actor, detail=words[action], step_id=action)

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    machine_id = name = job_params(job).get("machine", "")
    try:
        machine = registry.get(machine_id)
        name = machine.name
        if action == "update-agent":
            versions.update_agent(machine, log, RuntimePaths())
            done = f"{machine.name} runs the same Mu3Lab as this computer."
        elif action == "remove":
            leaving.remove(machine, log, RuntimePaths())
            done = f"{machine.name} was removed."
        else:
            leaving.forget(machine, log, RuntimePaths())
            done = f"{machine.name} was forgotten."
    except (leaving.Refused, versions.UpdateFailed, LookupError, OSError) as exc:
        if action == "update-agent" and isinstance(exc, versions.UpdateFailed):
            alert_checks.machine_trouble("version", machine_id, name, RuntimePaths())
        code = {"remove": "machine_remove_failed", "forget": "machine_forget_failed"}.get(
            action, "machine_update_failed"
        )
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code=code)
        return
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


def _standby(store: JobStore, job: dict[str, Any], action: str, actor: str) -> None:
    """Run a ``stand-in-setup``, ``stand-in-copy`` or ``stand-in-off`` job (``ctl.machines.standby``)."""
    job_id = str(job["id"])
    store.transition(job_id, "running", actor=actor, detail=f"{STANDBY_WORDS[action]}.", step_id=action)

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    try:
        machine = registry.get(job_params(job).get("machine", ""))
        if action in {"start-mu3lab", "stop-mu3lab"}:
            counted = (turn_off.start_mu3lab if action == "start-mu3lab" else turn_off.stop_mu3lab)(machine, log)
            done = f"{'Started' if action == 'start-mu3lab' else 'Stopped'} {counted} part{'s' if counted != 1 else ''} of Mu3Lab on {machine.name}."
        elif action == "readdress":
            restarted = readdress.run(log)
            done = f"{len(restarted)} app{'s' if len(restarted) != 1 else ''} set up for the new address."
        elif action == "stand-in-setup":
            standby.setup(machine, log)
            done = f"{machine.name} can stand in for the home machine."
        elif action == "stand-in-copy":
            standby.copy(machine, log)
            done = f"{machine.name}'s copy of the core is up to date."
        else:
            standby.switch_off(machine, log)
            done = f"{machine.name} no longer stands in."
    except (standby.StandbyError, transfer.TransferError, LookupError, OSError, MachineUnreachable) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="standby_failed")
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
