"""Make another machine the home machine: what it would take (docs/multi-machine-plan.md, section 14).

Only the core moves: Mu3Lab's state and the apps that never leave home (``AppManifest.home_only``).
Every other app stays where it is, keeps running through the pause, and becomes an app on another
machine that the person can move afterwards (owner, 2026-12-03). ``plan`` says what moves with its
size, what stays, where the backups can go and what stops it, in sentences safe to show. The job
that does it is built on ``core_move``, ``home_address`` and ``become_home``.

The decisions are small functions of plain data (``blockers``, ``stale_sources``, ``address_choices``,
``stays``) so they can be tested without a machine; ``plan`` gathers the data and measures.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ctl import __version__
from ctl.backup import backup_location, backup_service, backups
from ctl.catalog.registry import ROOT, Service, load
from ctl.drives import transfer
from ctl.engine import machine_layout
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle.uninstall import data_directories
from ctl.machines import agent_client, core_move, drive_list, home_address, placement
from ctl.machines.registry import Machine
from ctl.sharing import tailscale_share
from ctl.tasks.jobs import JobStore

Log = Callable[[str], None]
BACKUP_MAX_AGE = timedelta(hours=24)
HEADROOM = placement.HEADROOM
BACKUP_CHOICES = ("copy", "new")
ADDRESS_CHOICES = home_address.CHOICES
_PAUSE_SECONDS = 300  # stopping, starting and the checks around the last copy
_CHECK_BYTES_PER_SECOND = 300 * 1000**2  # the byte-for-byte check reads both copies at about this speed


@dataclass(frozen=True)
class MoveItem:
    """One thing that moves to the new home, with its size."""

    kind: str  # "state", "folder", "volume", "project" or "repository"
    label: str
    app_id: str  # "" for Mu3Lab's own state and the backups
    bytes: int


@dataclass(frozen=True)
class StayingApp:
    id: str
    name: str


@dataclass(frozen=True)
class TargetDrive:
    """A drive on the new home, with its room (None while it couldn't be asked)."""

    id: str
    name: str
    mount: str
    free_bytes: int | None
    problem: str  # why the backups can't go there; empty when they can


@dataclass(frozen=True)
class BackupInfo:
    """Where the backups are now, and the choice when they are on a drive of their own."""

    installed: bool  # a backup server is set up
    folder: str  # the folder that holds the repository now
    drive_name: str  # the drive it is on; "" for the main drive
    separate: bool  # on a drive of its own: it isn't moved unless the person picks "copy"
    bytes: int
    choice: str  # "", "copy" (to ``drive`` on the new home) or "new" (start new backups there)
    drive: str  # the target drive picked for "copy"


@dataclass(frozen=True)
class AddressChoice:
    id: str  # "keep" or "target"
    title: str
    detail: str
    problem: str = ""  # why it can't be chosen now; empty when it can


@dataclass(frozen=True)
class MakeHomePlan:
    target: str
    target_name: str
    old_home: str
    old_name: str
    moves: tuple[MoveItem, ...]
    total_bytes: int
    stays: tuple[StayingApp, ...]
    drives: tuple[TargetDrive, ...]
    target_free_bytes: int  # the free room on the drive that holds Mu3Lab's data there; 0 when not asked
    backup: BackupInfo
    addresses: tuple[AddressChoice, ...]
    address: str  # the choice this plan was made for
    keep_name_default: str  # what the old home is called if the name is kept: the new home's own name now
    can_rename: bool  # Mu3Lab may rename machines in Tailscale itself; otherwise the person is walked through it
    blockers: tuple[str, ...]  # sentences; non-empty means it can't start
    backup_stale: bool  # a blocker that "Back up now" fixes
    downtime_seconds: int


# ---------------------------------------------------------------- the decisions


def stays(installed: Iterable[str], services: Iterable[Service], on_home: Callable[[str], bool]) -> list[StayingApp]:
    """Every installed app that isn't part of the core and runs on the old home, by name."""
    wanted = set(installed)
    return [
        StayingApp(service.id, service.name)
        for service in services
        if service.id in wanted and not service.manifest.home_only and on_home(service.id)
    ]


def stale_sources(completed: Mapping[str, str], now: datetime) -> list[str]:
    """The backup sources (Mu3Lab itself, each app) with no successful backup in the last 24 hours."""
    late = []
    for source, saved in sorted(completed.items()):
        try:
            when = datetime.fromisoformat(saved.replace("Z", "+00:00"))
        except ValueError:
            late.append(source)
            continue
        if now - (when if when.tzinfo else when.replace(tzinfo=UTC)) > BACKUP_MAX_AGE:
            late.append(source)
    return late


def address_choices(old: Machine, target: Machine, clash: str = "") -> tuple[AddressChoice, ...]:
    """The two ways to handle the address, with the names involved; ``clash`` is why keeping it can't work."""
    label = home_address.label_of(old.dns_name) or old.name
    theirs = home_address.label_of(target.dns_name) or target.name
    return (
        AddressChoice(
            "keep",
            "Keep the same address (recommended)",
            f"{target.name} takes the name {label} and {old.name} is renamed, so bookmarks, phone apps and "
            "sign-ins keep working. Nothing to change on anyone's devices.",
            clash,
        ),
        AddressChoice(
            "target",
            f"Use {target.name}'s address",
            f"Everything opens at {theirs} from now on. Phone apps, Bitwarden's server address and bookmarks "
            "need changing by hand, and Mu3Lab shows the new address.",
        ),
    )


def _gigabytes(value: int) -> str:
    return placement._size(value)


def blockers(
    *,
    old: Machine,
    target: Machine,
    old_version: str,
    target_version: str,
    jobs: int,
    stale: list[str],
    need_bytes: int,
    free_bytes: int | None,
    backup: BackupInfo,
    drives: Iterable[TargetDrive],
    names: Iterable[str],
    address: str,
    asked: str = "",
) -> list[str]:
    """Why making ``target`` home can't start now, as sentences (empty: it can).

    ``asked`` is a sentence about a machine that couldn't be asked (its room is then not checked).
    """
    found: list[str] = []
    if target.is_home:
        return [f"{target.name} is the home machine already."]
    found += placement._not_on(target)
    if target.power != "always_on":
        found.append(f"{target.name} sleeps when idle. Set it to Always on first: the home machine can't sleep.")
    if target_version != old_version:
        found.append(f"{target.name} needs updating first.")
    if jobs:
        found.append(f"{jobs} task{'s are' if jobs != 1 else ' is'} still running. Wait for them to finish first.")
    if stale:
        found.append("Mu3Lab hasn't been completely backed up in the last 24 hours. Back it up first.")
    if asked:
        found.append(asked)
    elif free_bytes is not None and need_bytes + HEADROOM > free_bytes:
        found.append(
            f"{target.name} has {_gigabytes(free_bytes)} free; this needs {_gigabytes(need_bytes + HEADROOM)}."
        )
    if backup.installed and backup.separate:
        if backup.choice not in BACKUP_CHOICES:
            found.append("Choose where the backups go.")
        elif backup.choice == "copy":
            picked = next((drive for drive in drives if drive.id == backup.drive), None)
            if picked is None:
                found.append(f"Pick a drive on {target.name} for the backups.")
            elif picked.problem:
                found.append(picked.problem)
            elif picked.free_bytes is not None and backup.bytes + HEADROOM > picked.free_bytes:
                found.append(
                    f"{picked.name} on {target.name} has {_gigabytes(picked.free_bytes)} free; "
                    f"the backups need {_gigabytes(backup.bytes + HEADROOM)}."
                )
    if address == "keep" and (clash := name_clash(old, names)):
        found.append(clash)
    return found


def name_clash(old: Machine, names: Iterable[str]) -> str:
    """Why the old home can't step aside to ``<name>-old``: another machine already has that name; "" when free."""
    aside = f"{home_address.label_of(old.dns_name)}-old"
    if aside not in {name.lower() for name in names}:
        return ""
    return (
        f"A machine is already called {aside} in Tailscale, which the old home would be renamed to. "
        "Rename or remove that one first, or use the new home's own address."
    )


# ---------------------------------------------------------------- gathering


def _backup_times(paths: RuntimePaths, services: Iterable[Service], installed: set[str], root: Path) -> dict[str, str]:
    """When each backup source (Mu3Lab itself and every installed app with data) last finished."""
    done = {backups.PLATFORM_SOURCE: str(backups.protection(backups.PLATFORM_SOURCE, paths).get("completed_at") or "")}
    for service in services:
        if service.id in installed and service.manifest.backup.include and data_directories(service, root, paths=paths):
            done[service.id] = str(backups.protection(service.id, paths).get("completed_at") or "")
    return done


def _target_drives(target: Machine, paths: RuntimePaths, live: bool) -> list[TargetDrive]:
    return [
        TargetDrive(drive.id, drive.name, drive.mount or drive.path, drive.free_bytes, drive.problem)
        for drive in drive_list.of_machine(target, paths, live=live)
    ]


def _repository(paths: RuntimePaths, choice: str, drive: str, drives: list[TargetDrive]) -> tuple[Path, Path] | None:
    """The backup folder here and where it goes on the new home; None when it stays put."""
    here = backup_location.folder(paths)
    if backup_location.drive(paths) is None:
        return here, here  # on the main drive: it moves with the rest, to the same place
    if choice == "copy":
        picked = next((item for item in drives if item.id == drive and item.mount), None)
        if picked:
            return here, Path(picked.mount) / backup_location.FOLDER
    return None


def plan(
    target_id: str,
    *,
    backup: str = "",
    backup_drive: str = "",
    address: str = "keep",
    paths: RuntimePaths | None = None,
    root: Path = ROOT,
    layout: placement.Layout | None = None,
    measure: bool = True,
    log: Log = lambda _line: None,
    size: Callable[..., int | None] = transfer.size,
    items: Callable[..., list[core_move.CoreItem]] = core_move.core_items,
    store: JobStore | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    backup_times: Callable[[], dict[str, str]] | None = None,
    can_rename: Callable[[], bool] = tailscale_share.can_rename_devices,
) -> MakeHomePlan:
    """What making the machine the home machine would move, leave and need.

    ``measure=False`` skips counting bytes and asking the machine for its room (a quick check when
    the job is queued; the job measures again). LookupError: no such machine.
    """
    paths = paths or RuntimePaths()
    layout = layout or machine_layout.gather(paths)
    target, old = layout.machine(target_id), layout.home
    registry_ = load()
    drives: list[TargetDrive] = []
    asked = ""
    try:
        drives = _target_drives(target, paths, live=measure and target.state == "on")
    except agent_client.MachineUnreachable as exc:
        asked = str(exc)
    separate = backup_location.drive(paths)
    server = backup_service.installed(paths)
    repository = _repository(paths, backup, backup_drive, drives) if server else None
    chosen_items = [
        item
        for item in items(
            paths,
            registry_.services,
            layout.installed,
            root=root,
            log=log,
            repository=repository,
        )
    ]
    moves = []
    for item in chosen_items:
        if item.kind == "databases":
            continue  # counted with the state folder
        held = (size(item.source, log) or 0) if measure else 0
        moves.append(MoveItem(item.kind, item.label, item.app_id, held))
    total = sum(item.bytes for item in moves)
    repository_bytes = (size(backup_location.folder(paths), log) or 0) if measure and server and separate else 0
    info = BackupInfo(
        installed=server,
        folder=str(backup_location.folder(paths)),
        drive_name=separate["name"] if separate else "",
        separate=separate is not None,
        bytes=repository_bytes,
        choice=backup if backup in BACKUP_CHOICES else "",
        drive=backup_drive,
    )
    main = next((drive for drive in drives if drive.id == placement.MAIN), None)
    free = main.free_bytes if measure and main else None
    held_in_main = total - sum(item.bytes for item in moves if item.kind == "repository" and separate)
    others = [machine.name for machine in layout.machines] + [
        home_address.label_of(machine.dns_name) for machine in layout.machines
    ]
    problems = blockers(
        old=old,
        target=target,
        old_version=layout.versions.get(old.id, __version__),
        target_version=layout.versions.get(target.id, ""),
        jobs=len(store.active_jobs()) if store is not None else _active_jobs(paths),
        stale=stale_sources(
            (backup_times or (lambda: _backup_times(paths, registry_.services, set(layout.installed), root)))(), now()
        )
        if measure
        else [],
        need_bytes=held_in_main,
        free_bytes=free,
        backup=info,
        drives=drives,
        names=others,
        address=address,
        asked=asked,
    )
    return MakeHomePlan(
        target=target.id,
        target_name=target.name,
        old_home=old.id,
        old_name=old.name,
        moves=tuple(moves),
        total_bytes=total,
        stays=tuple(stays(layout.installed, registry_.services, lambda app: layout.where(app).is_home)),
        drives=tuple(drives),
        target_free_bytes=free or 0,
        backup=info,
        addresses=address_choices(old, target, name_clash(old, others)),
        address=address,
        keep_name_default=home_address.label_of(target.dns_name),
        can_rename=can_rename(),
        blockers=tuple(problems),
        backup_stale=any("completely backed up" in line for line in problems),
        downtime_seconds=_PAUSE_SECONDS + total // _CHECK_BYTES_PER_SECOND,
    )


def _active_jobs(paths: RuntimePaths) -> int:
    found = JobStore.runtime(paths)
    return len(found.active_jobs()) if found else 0
