"""Taking a machine out of Mu3Lab: remove it while it answers, forget it when it is gone for good.

(docs/multi-machine-plan.md, 15.4.) Both stop home's dealings with the machine: its link, relay and
backup client, its backup sign-in, its secrets, Docker context and SSH settings. Removing also asks
the machine to let go of home and takes its projects down first, so it must be on and hold no apps
or media libraries. Old copies of moved apps on it are deleted first, as a step of the job.
Forgetting never contacts it: the apps it held become lost (``needs_attention``), to be restored from
their backups onto another machine (``ctl.machines.restoring``). Its media libraries go back to home's
own folders, empty and marked, to be restored from the machine's media backups (``ctl.drives.libraries``).

The row stays, with ``forgotten_at`` set: ``app_machines`` points at it by a foreign key, and a lost
app still says which machine it ran on.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from ctl.alerts import checks as alert_checks
from ctl.backup import remote
from ctl.drives import libraries, transfer
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import join, link, moves, registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.machines.registry import Machine
from ctl.manifest.catalog import cached
from ctl.store import records
from ctl.store.control_state import ControlState

Log = Callable[[str], None]


class Refused(Exception):
    """The machine can't be removed or forgotten now; the message is a sentence for the person."""


def _state(paths: RuntimePaths) -> ControlState:
    state = ControlState.runtime(paths)
    if state is None:
        raise Refused("Mu3Lab isn't set up on this computer yet.")
    return state


def _names(app_ids: list[str]) -> str:
    catalog = cached()
    known = {app.id: app.manifest.name for app in catalog.apps}
    names = sorted({known.get(app_id, app_id) for app_id in app_ids})
    return ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else names[0]


def apps_on(machine: Machine, paths: RuntimePaths = RuntimePaths()) -> list[str]:
    """The apps placed on a machine, installed or not."""
    return sorted(app for app, where in _state(paths).placements().items() if where == machine.id)


def old_copies_on(machine: Machine, paths: RuntimePaths = RuntimePaths()) -> list[str]:
    """The apps that left an old copy of their data on this machine."""
    return sorted(app for app, copy in _state(paths).old_copies().items() if copy.get("machine") == machine.id)


def library_copies_on(machine: Machine, paths: RuntimePaths = RuntimePaths()) -> list[tuple[str, str]]:
    """The old copies media libraries left on this machine when they moved: (library id, folder)."""
    return sorted(
        (library_id, str(item["path"]))
        for library_id, place in libraries.locations(paths).items()
        for item in place.get("old", [])
        if item.get("machine") == machine.id and item.get("path")
    )


def removal_deletes(machine: Machine, paths: RuntimePaths = RuntimePaths()) -> list[str]:
    """The names of the apps and libraries whose old copy Remove deletes from this machine, for the dialog."""
    known = {app.id: app.manifest.name for app in cached().apps}
    titles = {library.id: library.title for library in libraries.catalog(paths)}
    return sorted(known.get(app, app) for app in old_copies_on(machine, paths)) + [
        f"{titles.get(library_id, library_id)} library" for library_id, _path in library_copies_on(machine, paths)
    ]


def remove_refusal(machine: Machine, paths: RuntimePaths = RuntimePaths()) -> str:
    """Why this machine can't be removed now, as a sentence; empty when it can."""
    if machine.is_home:
        return "The home machine can't be removed."
    if machine.state != "on":
        return f"{machine.name} isn't on. Wake it first, or forget it if it is gone for good."
    if apps := apps_on(machine, paths):
        return f"Move {_names(apps)} off {machine.name} first."
    if libraries := remote.libraries_on(machine, paths):
        return f"Move its media libraries ({', '.join(name.removeprefix('media-') for name in libraries)}) off {machine.name} first."
    return ""


def forget_refusal(machine: Machine) -> str:
    """Why this machine can't be forgotten now; only a machine that isn't answering can."""
    if machine.is_home:
        return "The home machine can't be forgotten."
    if machine.state != "offline":
        return f"{machine.name} is answering or asleep, so it can be removed properly instead of forgotten."
    return ""


def _clean(machine: Machine, log: Log, paths: RuntimePaths) -> None:
    """What both ways do at home: end the machine's backup sign-in, drop its files and secrets, mark its row."""
    state = _state(paths)
    try:
        remote.remove_machine_user(machine.id, log, paths)
    except remote.RemoteBackupError as exc:
        log(f"{machine.name}'s backup sign-in could not be ended ({exc}). Its backups stay safe.")
    records.delete(*remote.client_key(machine.id), paths)
    join.drop(machine, paths, log)
    for app, copy in state.old_copies().items():
        if copy.get("machine") == machine.id:
            state.clear_old_copy(app)  # forgotten data on a computer that is no longer ours
    places = libraries.locations(paths)
    for place in places.values():
        if kept := [item for item in place.pop("old", []) if item.get("machine") != machine.id]:
            place["old"] = kept
    libraries.save({key: place for key, place in places.items() if any(place.values())}, paths)
    state.forget_machine(machine.id, now=registry.now())
    alert_checks.machine_gone(machine.id, paths)
    try:
        link.refresh_all(log, paths)  # the other machines stop reaching it
    except link.LinkError as exc:
        log(f"The other computers' links weren't refreshed: {exc}")


def _placeholders(folder: Path) -> dict[str, str]:
    """Stand-ins for a project's required settings: Compose won't read the file without them, even to stop it."""
    try:
        text = (folder / "docker-compose.yml").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {name: "-" for name in re.findall(r"\$\{(\w+):\?", text)}


def remove(
    machine: Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[Machine, RuntimePaths], AgentClient] = AgentClient,
) -> None:
    """Remove a machine that is on and holds nothing (a worker job); raises ``Refused``.

    Its link, relay and backup client come down and their folders go, then it is told to let go of
    home (its SSH key and settings), then home forgets it. Mu3Lab itself stays on that computer:
    ``./uninstall.sh`` there removes it.
    """
    if why := remove_refusal(machine, paths):
        raise Refused(why)
    state = _state(paths)
    for app in old_copies_on(machine, paths):
        try:
            log(moves.delete_old_copy(app, log, paths))
        except (moves.MoveFailed, transfer.TransferError, MachineUnreachable, OSError) as exc:
            raise Refused(f"The old copy of {_names([app])} on {machine.name} couldn't be deleted: {exc}") from exc
    for library_id, copy in library_copies_on(machine, paths):
        try:
            libraries.delete_old(library_id, copy, log, paths)
        except (transfer.TransferError, OSError) as exc:
            raise Refused(f"The old copy of a library in {copy} on {machine.name} couldn't be deleted: {exc}") from exc
    agent = client(machine, paths)
    state.set_machine_state(machine.id, "leaving", now=registry.now())
    try:
        for prefix in registry.PER_MACHINE_PREFIXES:
            folder = paths.projects / f"{prefix}{machine.id}"
            if folder.is_dir():
                log(f"Stopping {folder.name} on {machine.name}.")
                code, output = actions.compose_down(folder, log, env=_placeholders(folder))
                if code:
                    raise Refused(f"{machine.name}'s {prefix.rstrip('-')} wouldn't stop: {output[-200:]}")
                agent.delete_project(folder.name)
    except (MachineUnreachable, OSError) as exc:
        state.set_machine_state(machine.id, "on", now=registry.now())
        raise Refused(str(exc)) from exc
    except Refused:
        state.set_machine_state(machine.id, "on", now=registry.now())
        raise
    try:
        agent.forget_home()
    except MachineUnreachable as exc:
        log(
            f"{machine.name} didn't answer ({exc.detail}). It keeps trusting this computer until Mu3Lab is removed from it."
        )
    _clean(machine, log, paths)
    log(f"{machine.name} was removed. To remove Mu3Lab from the computer itself, run ./uninstall.sh there.")


def forget(machine: Machine, log: Log, paths: RuntimePaths = RuntimePaths()) -> None:
    """Forget a machine that isn't answering (a worker job); its apps become lost. Never contacts it."""
    if why := forget_refusal(machine):
        raise Refused(why)
    lost = apps_on(machine, paths)
    libraries.send_home(machine.id, log, paths)
    _clean(machine, log, paths)
    log(
        f"{machine.name} was forgotten."
        + (f" {_names(lost)} can be restored from a backup onto another computer." if lost else "")
    )
