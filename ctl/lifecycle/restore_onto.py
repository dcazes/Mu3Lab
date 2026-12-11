"""Restore an app whose machine was forgotten onto a machine chosen now (docs/multi-machine-plan.md, 15.1 and 15.4).

A lost app still has its place recorded against the forgotten machine, and its backups are in the
repository. Restoring it onto home or another machine that is on:

1. records the new placement and sends the app's project there (nothing runs on the old machine);
2. creates its containers and networks without starting them, so the link can join them;
3. lets the usual restore (``ctl.lifecycle.restore``, which runs on the app's machine) unpack the
   newest complete backup and start the app.

If the restore fails the app is lost again, as it was.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from ctl.backup import backups
from ctl.catalog.registry import Service
from ctl.engine import machine_layout
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control, compose_settings
from ctl.lifecycle.restore import RestoreFailed
from ctl.machines import agent_client, link, registry
from ctl.store.control_state import ControlState

Log = Callable[[str], None]


def is_lost(app_id: str, paths: RuntimePaths = RuntimePaths()) -> bool:
    state = ControlState.runtime(paths)
    return bool(state) and app_id in state.lost_apps()  # type: ignore[union-attr]


def newest_backup(app_id: str, log: Log, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any] | None:
    """The newest complete backup of the app from any machine, or None."""
    try:
        listing = backups.snapshots(app_id, log, paths)
    except backups.BackupError as exc:
        raise RestoreFailed(f"Nothing changed: {exc}") from exc
    return next((item for item in listing if item["complete"]), None)


def choices(app_id: str, paths: RuntimePaths = RuntimePaths()) -> list[dict[str, object]]:
    """Every machine with whether the app may be restored onto it now, and why not."""
    return machine_layout.machine_choices(app_id, machine_layout.gather(paths))


def refusal(app_id: str, machine_id: str, paths: RuntimePaths = RuntimePaths()) -> str:
    """Why the app can't be restored onto this machine now, as a sentence; empty when it can."""
    for choice in choices(app_id, paths):
        if choice["id"] == machine_id:
            return "" if choice["allowed"] else str(choice["reason"])
    return "There is no such machine."


def place(service: Service, machine_id: str, root: Path, log: Log, paths: RuntimePaths = RuntimePaths()) -> str:
    """Record the app on its new machine and make it reachable; returns the machine it was lost on.

    Raises ``RestoreFailed`` (with the placement undone) when the machine can't take it.
    """
    state = ControlState.runtime(paths)
    lost_on = (state.lost_apps() if state else {}).get(service.id, "")
    if not state or not lost_on:
        raise RestoreFailed(f"{service.name} isn't waiting to be restored onto a machine.", "not_lost")
    if why := refusal(service.id, machine_id, paths):
        raise RestoreFailed(f"Nothing changed: {why}", "machine_not_allowed")
    machine = registry.get(machine_id, paths)
    if machine.is_home:
        state.unplace_app(service.id)
    else:
        state.place_app(service.id, machine.id, None)
    try:
        if not machine.is_home:
            log(f"Sending {service.name} to {machine.name}.")
            agent_client.sync_project(service.id, paths)
            folder = app_control.project(service, root)
            env, extra = compose_settings.settings(service, folder)
            rc, output = actions.docker_cmd(actions.compose_argv(folder, extra, "create"), log, timeout=600, env=env)
            if rc:
                raise RestoreFailed(
                    f"{machine.name} couldn't prepare {service.name}: {output[-300:]}", "prepare_failed"
                )
            link.refresh_all(log, paths)
    except (RestoreFailed, agent_client.MachineUnreachable, agent_client.MachineAsleep, link.LinkError, OSError) as exc:
        undo(service.id, lost_on, log, paths)
        raise (
            exc if isinstance(exc, RestoreFailed) else RestoreFailed(f"Nothing changed: {exc}", "prepare_failed")
        ) from exc
    return lost_on


def undo(app_id: str, lost_on: str, log: Log, paths: RuntimePaths = RuntimePaths()) -> None:
    """Put the app back on the machine it was lost on, so it shows as lost again."""
    state = ControlState.runtime(paths)
    if state:
        state.place_app(app_id, lost_on, None)
    try:
        link.refresh_all(log, paths)
    except link.LinkError as exc:
        log(f"The links weren't refreshed: {exc}")
