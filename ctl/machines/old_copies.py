"""Clears the copies moves left behind, two weeks after the move and only once the data is backed up again.

A move keeps the original (an app's data, a library, Mu3Lab's own settings after Make home), so
nothing is lost if something looks wrong. ``due`` names the ones nobody needs any more: old enough,
with the machine that holds the data now and the one that holds the copy both on, and with a
complete backup made from the new place since the move that passed Kopia's check. The backup is
looked up in Kopia itself: Mu3Lab's own note of the newest one doesn't say whether it is complete.
The backups are on home, so data that lives on home needs them copied to another machine too
(``ctl.backup.second_copy``): until then the old copy may be all there is outside this computer.

The daily clean-up (``ctl.status.resource_usage``) queues one job for all of them, so Activity shows
what was deleted. Data that is never backed up (downloaded AI models) stays until a person deletes it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple

from ctl.backup import backups, second_copy
from ctl.drives import libraries, transfer
from ctl.host.runtime import RuntimePaths
from ctl.machines import SERVICE_ID, moves, registry
from ctl.manifest.catalog import cached
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobConflict, JobStore

ACTION = "clear-old-copies"
KEPT_DAYS = 14
MEDIA = "media-"
Log = Callable[[str], None]


class Proof(NamedTuple):
    """A backup that must exist: of ``source``, made on ``machine``, holding ``folder`` ("" for all of it)."""

    source: str
    machine: str
    folder: str = ""


class Copy(NamedTuple):
    kind: Literal["app", "library", "home"]
    id: str  # the app, the library, or the machine that was home
    place: str  # a library's folder
    moved_at: datetime
    proofs: tuple[Proof, ...]


def _library_proof(library_id: str, owners: dict[str, str], paths: RuntimePaths) -> Proof | None:
    """The backup that holds a library where it is now; None when no installed app has it any more."""
    machine = libraries.record_machine(libraries.locations(paths).get(library_id) or {}, paths)
    if library_id.startswith(MEDIA):
        return Proof(backups.MEDIA_SOURCE, machine, library_id.removeprefix(MEDIA))
    return Proof(owners[library_id], machine) if library_id in owners else None


def aged(paths: RuntimePaths, *, now: datetime | None = None) -> list[Copy]:
    """The old copies kept long enough whose machines are on, with the backups each one needs first."""
    state = ControlState.runtime(paths)
    if state is None:
        return []
    home = registry.home(paths).id
    on = {machine.id for machine in registry.all_machines(paths) if machine.state == "on"}
    before = (now or datetime.now(UTC)) - timedelta(days=KEPT_DAYS)
    never_saved = {app.id for app in cached().apps if not app.manifest.backup.include}
    owners = {library.id: library.apps[0] for library in libraries.catalog(paths)}
    placed = state.placements()
    found: list[Copy] = []
    with_an_app: set[tuple[str, str]] = set()

    def add(kind: Any, name: str, place: str, stamp: Any, where: set[str], proofs: list[Proof | None]) -> None:
        moved_at = _moment(stamp)
        known = [proof for proof in proofs if proof is not None]
        if moved_at and moved_at <= before and where <= on and len(known) == len(proofs):
            found.append(Copy(kind, name, place, moved_at, tuple(known)))

    for app, copy in state.old_copies().items():
        items = copy.get("paths") or []
        with_an_app |= {(str(item["library"]), str(item["place"])) for item in items if item["kind"] == "library"}
        here = placed.get(app, home)
        if here == copy["machine"] or (items and app in never_saved):
            continue
        own = [Proof(app, here)] if items else []
        shared = [
            _library_proof(str(item["library"]), owners, paths)
            for item in items
            if item["kind"] == "library" and str(item["library"]).startswith(MEDIA)
        ]
        add("app", app, "", copy.get("moved_at"), {here, str(copy["machine"])}, [*own, *shared])
    for library_id, record in libraries.locations(paths).items():
        for item in record.get("old", []):
            if (library_id, str(item.get("path"))) not in with_an_app:
                machines = {libraries.record_machine(record, paths), libraries.record_machine(item, paths)}
                proof = _library_proof(library_id, owners, paths)
                add("library", library_id, str(item.get("path")), item.get("moved_at"), machines, [proof])
    for machine in registry.all_machines(paths):
        if (record := registry.previous_home_record(machine.id, paths)) and not machine.is_home:
            proof = Proof(backups.PLATFORM_SOURCE, home)
            add("home", machine.id, "", record.get("moved_at"), {machine.id}, [proof])
    return found


def _moment(stamp: Any) -> datetime | None:
    """A recorded time; None when it can't be read, so a garbled record never makes a copy look old."""
    try:
        moment = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _saved(copy: Copy, listed: dict[str, list[dict]], paths: RuntimePaths, log: Log) -> bool:
    """Whether every backup this copy needs exists: complete, checked, and newer than the move."""
    home = registry.home(paths).id
    repository = records.get("backup", "repository", paths)
    checked = _moment(repository.get("structure_checked_at")) if repository.get("ok") else None
    if checked is None:
        return not copy.proofs
    copied = _moment(second_copy.settings(paths).get("newest")) if second_copy.off_device(paths) else None

    def exists(proof: Proof) -> bool:
        if proof.source not in listed:
            listed[proof.source] = backups.snapshots(proof.source, paths=paths)
        made_on = "" if proof.machine == home else proof.machine  # home backs up under its own name
        for snapshot in listed[proof.source]:
            made = _moment(snapshot["time"])
            elsewhere = proof.machine != home or bool(made and copied and made <= copied)
            fits = snapshot["complete"] and snapshot["machine_id"] == made_on and elsewhere
            if made and fits and copy.moved_at < made <= checked:
                return not proof.folder or proof.folder in backups.folders_in(snapshot["id"], log, paths)
        return False

    return all(exists(proof) for proof in copy.proofs)


def due(paths: RuntimePaths, log: Log, *, now: datetime | None = None) -> list[Copy]:
    """The old copies that can go now. Without an answer from the backups, none that needs one."""
    listed: dict[str, list[dict]] = {}
    found = []
    for copy in aged(paths, now=now):
        try:
            if _saved(copy, listed, paths, log):
                found.append(copy)
        except (backups.BackupError, OSError) as exc:
            log(f"The old copy of {copy.id} stays for now: its backup couldn't be checked ({exc}).")
    return found


def queue(store: JobStore, paths: RuntimePaths, log: Log) -> None:
    """Queue the job that clears them, when there is something to clear."""
    if not (found := due(paths, log)):
        return
    try:
        store.create(
            kind="lifecycle",
            service_id=SERVICE_ID,
            action=ACTION,
            actor="Mu3Lab",
            detail=f"Clearing {len(found)} old {'copy' if len(found) == 1 else 'copies'} left by moves.",
        )
    except JobConflict:
        log("Old copies wait for the next clean-up: another computer's job is running.")


def clear(log: Log, paths: RuntimePaths | None = None) -> str:
    """Delete what is due now (looked up again: something may have moved since the job was queued)."""
    paths = paths or RuntimePaths()
    done, failed = 0, []
    for copy in due(paths, log):
        try:
            if copy.kind == "app":
                log(moves.delete_old_copy(copy.id, log, paths))
            elif copy.kind == "library":
                libraries.delete_old(copy.id, copy.place, log, paths)
            else:
                log(moves.delete_previous_home(copy.id, log, paths))
            done += 1
        except (moves.MoveFailed, transfer.TransferError, LookupError, OSError) as exc:
            failed.append(f"{copy.id}: {exc}")
    if failed:
        raise moves.MoveFailed(f"Cleared {done}, but not {'; '.join(failed)}")
    return f"Cleared {done} old {'copy' if done == 1 else 'copies'} left by moves." if done else "Nothing to clear."
