"""Which media libraries are backed up: all of them, until an administrator leaves one out (Settings > Backups).

Films that can be downloaded again can fill the backups many times over; home videos in the same
kind of library can't be replaced. Only the household knows which it has, so it is a choice.
"""

from __future__ import annotations

from typing import Any

from ctl.drives import libraries
from ctl.host.runtime import RuntimePaths
from ctl.store import records

RECORD = ("backup", "media-left-out")
MEDIA = "media-"


def left_out(paths: RuntimePaths) -> set[str]:
    """The names of the libraries left out ("movies")."""
    return {str(name) for name in records.get(*RECORD, paths).get("names") or []}


def listed(paths: RuntimePaths) -> list[dict[str, Any]]:
    """Each media library an installed app has: its name, title, size and whether it is backed up."""
    skipped, sizes = left_out(paths), libraries.sizes(paths)
    return [
        {
            "name": (name := library.id.removeprefix(MEDIA)),
            "title": library.title,
            "bytes": sizes.get(library.id, 0),
            "backed_up": name not in skipped,
        }
        for library in libraries.catalog(paths)
        if library.id.startswith(MEDIA)
    ]


def choose(name: str, backed_up: bool, paths: RuntimePaths) -> None:
    """Back a library up from the next run on, or leave it out. LookupError: no installed app has it."""
    if f"{MEDIA}{name}" not in {library.id for library in libraries.catalog(paths)}:
        raise LookupError(name)
    names = left_out(paths) - {name} if backed_up else left_out(paths) | {name}
    records.put(*RECORD, {"names": sorted(names)}, paths)
