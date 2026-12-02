"""The worker's jobs for machines (docs/multi-machine-plan.md, 8.7).

Each action is queued with the machine's id (``machine``) in its params. Only ``setup`` exists so
far; the others are named here so a job queued by a later phase fails with a clear sentence rather
than being skipped.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.machines import join, registry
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
    return (f"machine:{params.get('machine', '')}",)


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    job_id, action = str(job["id"]), str(job.get("action") or "")
    actor = str(job.get("actor") or worker_id)
    if action != "setup":
        detail = "Mu3Lab can't do that to a machine yet." if action in ACTIONS else "Mu3Lab doesn't know that job."
        store.transition(job_id, "running", actor=actor, detail="Starting.", step_id=action or "unknown")
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code="not_supported")
        return
    store.transition(job_id, "running", actor=actor, detail="Setting up the computer.", step_id="setup")
    try:
        machine = registry.get(job_params(job).get("machine", ""))
        join.setup(machine, lambda line: store.append_event(job_id, "log", redact(line)), RuntimePaths())
    except (join.SetupFailed, join.JoinRefused, LookupError, OSError) as exc:
        detail = redact(exc.message if isinstance(exc, join.JoinRefused) else str(exc))
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code="machine_setup_failed")
        return
    store.transition(job_id, "succeeded", actor=actor, detail="The computer is ready.", step_id="complete")
