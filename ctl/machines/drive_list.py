"""A machine's drives, as its agent reports them (docs/multi-machine-plan.md, 10.5 and 11.3).

Used by the move (where a library may go) and Settings > Storage (the drives of the machine selected).
Home's own drives come from ``ctl.drives.storage``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ctl.backup import backup_location
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, placement
from ctl.machines.registry import Machine


def of_machine(machine: Machine, paths: RuntimePaths, *, live: bool) -> list[placement.Drive]:
    """Another machine's drives: asked of its agent now when ``live`` (``MachineUnreachable`` if it can't answer),
    otherwise what it reported when it joined."""
    drives = list(machine.facts.drives)
    if live:
        drives = list(agent_client.AgentClient(machine, paths).facts().get("drives") or [])
    return reported(machine, [drive for drive in drives if isinstance(drive, dict)], paths)


def as_storage(drives: list[placement.Drive]) -> list[dict[str, Any]]:
    """The drives in the shape Settings > Storage lists them (``StorageDrive``)."""
    return [
        {
            "id": drive.id,
            "name": drive.name,
            "detail": drive.fstype,
            "mount": drive.mount,
            "path": drive.path,
            "size_bytes": drive.size_bytes,
            "free_bytes": drive.free_bytes or 0,
            "state": "problem" if drive.problem else "ok",
            "problem": drive.problem,
            "new": False,
        }
        for drive in drives
    ]


def reported(target: Machine, reported: list[dict[str, Any]], paths: RuntimePaths) -> list[placement.Drive]:
    """The drives a machine reported, as the placement rules see them (the one holding the data folder first).

    An agent that doesn't say which drive holds the data folder is read by where that folder is mounted.
    A drive's name is its mount folder's name ("Main drive" for the main one).
    """
    reported = [drive for drive in reported if str(drive.get("mount") or "").startswith("/")]
    if not any("main" in drive for drive in reported):
        data = str(paths.data)
        holder = max(
            (
                drive
                for drive in reported
                if data == drive["mount"] or data.startswith(str(drive["mount"]).rstrip("/") + "/")
            ),
            key=lambda drive: len(str(drive["mount"])),
            default=None,
        )
        reported = [{**drive, "main": drive is holder} for drive in reported]
    found: list[placement.Drive] = []
    for drive in reported:
        mount = str(drive["mount"])
        if mount.startswith(("/boot", "/snap", "/var/snap")) and not drive.get("main"):
            continue
        free = drive.get("free_bytes")
        free = (
            int(free) if isinstance(free, int) else max(0, int(drive.get("total") or 0) - int(drive.get("used") or 0))
        )
        fstype = str(drive.get("fstype") or "")
        if mount.startswith(("/media/", "/run/media/")):
            problem = f"{mount} is connected only while someone is signed in to the desktop on {target.name}."
        elif drive.get("writable") is False and not drive.get("main"):
            # The main drive takes libraries in Mu3Lab's own data folder, not at its top (/), which no user can write.
            problem = f"Mu3Lab can't write to {mount} on {target.name}."
        elif fstype and fstype not in backup_location.FILESYSTEMS:
            problem = f"{mount} on {target.name} isn't formatted for Linux (a Windows drive can't hold a library)."
        else:
            problem = ""
        main = bool(drive.get("main"))
        found.append(
            placement.Drive(
                placement.MAIN if main else mount,
                "Main drive" if main else Path(mount).name or mount,
                "" if main else mount,
                free,
                problem,
                mount,
                int(drive.get("total") or 0),
                fstype,
            )
        )
    if not any(drive.id == placement.MAIN for drive in found):
        # A machine that reported no drive holding the data folder: its free space isn't known.
        found.append(placement.Drive(placement.MAIN, "Main drive", "", None, "", "/"))
    found.sort(key=lambda drive: drive.id != placement.MAIN)
    return found
