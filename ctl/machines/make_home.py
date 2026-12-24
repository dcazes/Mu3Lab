"""Make another machine the home machine: what it would take (docs/multi-machine-plan.md, section 14).

Only the core moves: Mu3Lab's state and the apps that never leave home (``AppManifest.home_only``).
Every other app stays where it is, keeps running through the pause, and becomes an app on another
machine that the person can move afterwards (owner, 2026-12-03). ``plan`` says what moves with its
size, what stays, where the backups can go and what stops it, in sentences safe to show. The job
that does it is built on ``core_move``, ``home_address`` and ``become_home``.

``request`` checks a choice against a fresh plan, writes ``state/make-home.json`` and starts the job
as its own systemd user unit (it stops the dashboard that asked for it); ``status`` reads the record.
``run`` is the job: each step is a function of a ``Job``, everything that reaches outside the state
folder is an ``Effects`` field, so the order of the steps and of the rollback is tested with fakes.

The decisions are small functions of plain data (``blockers``, ``stale_sources``, ``address_choices``,
``stays``) so they can be tested without a machine; ``plan`` gathers the data and measures.
"""

from __future__ import annotations

import contextlib
import functools
import json
import math
import secrets
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ctl import __version__, power
from ctl.backup import backup_location, backup_service, backups
from ctl.catalog.registry import ROOT, Service, load
from ctl.drives import transfer
from ctl.engine import machine_layout, service_state
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle.uninstall import data_directories
from ctl.machines import (
    AGENT_PORT,
    PREVIOUS_HOME,
    agent_client,
    core_move,
    drive_list,
    home_address,
    home_guard,
    own_version,
    placement,
    registry,
    turn_off,
)
from ctl.machines.registry import Machine
from ctl.sharing import tailscale_share
from ctl.store import records
from ctl.store.secret_file import write_atomic
from ctl.tasks.jobs import JobStore

Log = Callable[[str], None]
BACKUP_MAX_AGE = timedelta(hours=24)
HEADROOM = placement.HEADROOM
BACKUP_CHOICES = ("copy", "new")
ADDRESS_CHOICES = home_address.CHOICES
_PAUSE_SECONDS = 300  # stopping, starting and the checks around the last copy
_CHECK_BYTES_PER_SECOND = 300 * 1000**2  # the byte-for-byte check reads both copies at about this speed
RECORD = "make-home.json"  # in state/; the wake page (ctl/power_wake.py) reads it too
UNIT = "mu3lab-make-home"
HANDOVER_UNIT = "mu3lab-agent-handover"  # the old home's agent while its own state/ is still home's
HELPER = "state.helper"  # the old home's state as an ordinary machine: swapped in at the end
PREVIOUS = PREVIOUS_HOME  # home's own state, kept until an administrator deletes it (the machine's Old copies card)
AGENT_UNIT = "mu3lab-agent.service"
WAKE_PAGE_WAIT = 60  # seconds the moving page gets to start answering
PREPARE_WAIT = 60 * 60  # seconds the new home gets to get ready (a build and the downloads)
START_WAIT = 30 * 60  # seconds it gets to start Mu3Lab
ABORT_WAIT = 10 * 60
POLL_SECONDS = 3
UNREACHABLE_GRACE = 180  # seconds the new home's agent may stay silent before the job gives up on it
PUBLIC_KEYS = (
    "state",
    "step",
    "detail",
    "target",
    "target_name",
    "old_name",
    "error",
    "address",
    "steps",
    "minutes",
    "started_at",
    "updated_at",
)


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
    if target_version != old_version:
        found.append(f"{target.name} needs updating first.")
    if jobs:
        found.append(f"{jobs} task{'s are' if jobs != 1 else ' is'} still running. Wait for them to finish first.")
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


def moving_services(services: Iterable[Service], usual: bool) -> list[Service]:
    """The catalogue a move takes its core apps from: all of them for good, without Kopia for a while."""
    if usual:
        return list(services)
    kopia = backup_service.service_id()
    return [service for service in services if service.id != kopia]


def plan(
    target_id: str,
    *,
    backup: str = "",
    backup_drive: str = "",
    address: str = "keep",
    usual: bool = True,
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
    # A move for a while leaves Kopia and its repository where they are (plan 16.6).
    server = backup_service.installed(paths) and usual
    repository = _repository(paths, backup, backup_drive, drives) if server else None
    chosen_items = [
        item
        for item in items(
            paths,
            moving_services(registry_.services, usual),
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


# ================================================================ asking for it, and the record


class MakeHomeError(RuntimeError):
    """The move can't go ahead, or stopped; the message is safe to show."""

    def __init__(self, message: str, code: str = "make_home_refused") -> None:
        super().__init__(message)
        self.code = code


class Uncertain(MakeHomeError):
    """The new home didn't say whether it finished: nothing is undone, because it may have."""


SAFE = (MakeHomeError, home_address.AddressError, agent_client.MachineUnreachable)  # their messages are for people


@dataclass(frozen=True)
class Choices:
    """What the person chose in the dialog."""

    address: str = "keep"
    keep_name: str = ""  # what the old home is called when the address is kept
    backup: str = ""
    backup_drive: str = ""
    # For good: it becomes the usual home, and the backups may move with it. Otherwise the move is for a
    # while: Kopia stays (stopped) with its repository and backups wait until home is back (plan 16.6).
    usual: bool = False


def read_record(paths: RuntimePaths) -> dict[str, Any]:
    try:
        value = json.loads((paths.state / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_record(paths: RuntimePaths, **changes: Any) -> None:
    """Merge into ``state/make-home.json`` (never half-written)."""
    record = read_record(paths) | changes | {"updated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    write_atomic(paths.state / RECORD, json.dumps(record, indent=2).encode())


def status(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """What the dashboard and the moving page may show of the job: no choices, no ports."""
    record = read_record(paths or RuntimePaths())
    return {key: record[key] for key in PUBLIC_KEYS if key in record}


def _unit_active() -> bool:
    result = subprocess.run(["systemctl", "--user", "is-active", f"{UNIT}.service"], capture_output=True, text=True)
    return result.returncode == 0


def launch_argv(paths: RuntimePaths) -> list[str]:
    """The job as its own user unit, which outlives the dashboard that asked for it (as ``ctl/power.py`` does)."""
    return [
        "systemd-run",
        "--user",
        "--collect",
        f"--unit={UNIT}",
        f"--working-directory={ROOT}",
        f"--setenv=MU3LAB_RUNTIME_ROOT={paths.root}",
        str(ROOT / ".venv" / "bin" / "python"),
        "-m",
        "ctl.machines.make_home",
        "run",
    ]


def _launch(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


def request(
    target_id: str,
    choices: Choices,
    actor: str,
    *,
    paths: RuntimePaths | None = None,
    launch: Callable[[list[str]], subprocess.CompletedProcess[str]] = _launch,
    active: Callable[[], bool] = _unit_active,
    can_rename: Callable[[], bool] = tailscale_share.can_rename_devices,
) -> dict[str, Any]:
    """Check what was chosen against a fresh plan, write the record and start the job; returns ``status()``.

    ``MakeHomeError`` (a sentence and a code) when it can't start: a blocker of the plan, a name that
    can't be used, another machine that isn't on (it couldn't be told where the new home is), or a
    move already running. Nothing is written then.
    """
    paths = paths or RuntimePaths()
    if active():
        raise MakeHomeError("Mu3Lab is already moving its home.", "make_home_busy")
    try:
        # Names swap only when Mu3Lab may rename machines itself; nobody is asked to rename by hand (plan 16.8).
        if choices.address == "keep" and not can_rename():
            choices = Choices("target", "", choices.backup, choices.backup_drive, choices.usual)
        if choices.address == "keep" and not choices.keep_name:
            choices = Choices(
                "keep",
                home_address.label_of(registry.get(target_id, paths).dns_name),
                choices.backup,
                choices.backup_drive,
                choices.usual,
            )
        found = plan(
            target_id,
            backup=choices.backup,
            backup_drive=choices.backup_drive,
            address=choices.address,
            usual=choices.usual,
            paths=paths,
        )
    except LookupError:
        raise MakeHomeError("There is no such machine.", "machine_not_found") from None
    if found.blockers:
        raise MakeHomeError(found.blockers[0], "make_home_blocked")
    target, old = registry.get(target_id, paths), registry.home(paths)
    if choices.address == "keep":
        try:
            home_address.rename_plan(
                home_address.device_of(old), home_address.device_of(target), choices.keep_name, can_rename()
            )
        except ValueError as exc:
            raise MakeHomeError(str(exc), "invalid_name") from exc
    asleep = [m.name for m in registry.all_machines(paths) if not m.is_home and m.id != target.id and m.state != "on"]
    if asleep:
        raise MakeHomeError(
            f"{', '.join(asleep)} must be on first: every machine has to be told where the new home is. "
            "Wake them, then try again.",
            "make_home_blocked",
        )
    # Backups only have a choice when they sit on a drive of their own; otherwise they come along.
    separate = found.backup.installed and found.backup.separate
    chosen = Choices(
        choices.address,
        choices.keep_name if choices.address == "keep" else "",
        choices.backup if separate else "",
        choices.backup_drive if separate and choices.backup == "copy" else "",
        choices.usual,
    )
    dns_name = (old if choices.address == "keep" else target).dns_name.strip(".")
    write_atomic(paths.state / RECORD, b"{}")  # a fresh record: nothing of an earlier move shows
    write_record(
        paths,
        state="running",
        step="queued",
        detail="Getting ready to move.",
        error="",
        target=target.id,
        target_name=target.name,
        old_name=old.name,
        choices=chosen.__dict__,
        address=home_address.dashboard_url(dns_name),
        steps=[],
        minutes=max(1, math.ceil(found.downtime_seconds / 60)),
        paused=False,
        ports=[],
        actor=actor,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    try:
        result = launch(launch_argv(paths))
    except (OSError, subprocess.SubprocessError) as exc:
        problem = f"Mu3Lab couldn't start the move: {exc}"
    else:
        output = (result.stdout + result.stderr).strip()[-200:]
        problem = f"Mu3Lab couldn't start the move: {output}" if result.returncode else ""
    if problem:
        write_record(paths, state="failed", detail="", error=problem)
        raise MakeHomeError(problem, "make_home_failed")
    return status(paths)


# ================================================================ the old home's side of the handover


def helper_paths(paths: RuntimePaths) -> RuntimePaths:
    """Paths whose ``state`` is ``state.helper``: where the old home's agent reads its settings until the swap."""
    from ctl.machines.agent import _PathsWithState

    return _PathsWithState(paths.root, paths.root / HELPER)


def write_helper(paths: RuntimePaths, machine_id: str, target_ip: str, target_dns: str) -> str:
    """Make ``state.helper/`` (0700): ``agent.json`` naming the new home, and a fresh ``agent.token`` (0600). Returns the token.

    Home's own ``state/`` is not touched: the old home keeps running as home until the very end.
    """
    from ctl.install import join as install_join

    folder = paths.root / HELPER
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(mode=0o700)
    helper = helper_paths(paths)
    install_join.write_settings(helper, home_tailnet_ip=target_ip, home_dns_name=target_dns, machine_id=machine_id)
    return install_join.ensure_token(helper)


def remove_helper(paths: RuntimePaths) -> None:
    shutil.rmtree(paths.root / HELPER, ignore_errors=True)


def authorize_key(paths: RuntimePaths, target_ip: str, ssh_dir: Path | None = None, key: str | None = None) -> None:
    """Let the new home (and only it) reach Docker here with home's key: the restricted line every other machine has."""
    from ctl.install import join as install_join
    from ctl.machines import join as home_join

    install_join.install_home_key(key or home_join.home_key(paths), target_ip, ssh_dir)


def remove_key(paths: RuntimePaths, ssh_dir: Path | None = None) -> None:
    from ctl.machines.agent import Agent

    Agent(helper_paths(paths), ssh_dir).remove_key()


def handover_argv(paths: RuntimePaths) -> list[str]:
    """The old home's agent for the handover: its own unit, reading ``state.helper``."""
    return [
        "systemd-run",
        "--user",
        "--collect",
        f"--unit={HANDOVER_UNIT}",
        "--property=Restart=on-failure",
        f"--working-directory={ROOT}",
        f"--setenv=MU3LAB_RUNTIME_ROOT={paths.root}",
        str(ROOT / ".venv" / "bin" / "python"),
        "-m",
        "ctl.machines.agent",
        "--state",
        str(paths.root / HELPER),
    ]


def _systemctl(*argv: str, log: Log) -> bool:
    return power._systemctl(*argv, log=log)


def _listening(address: str, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((address, AGENT_PORT), timeout=2):
                return True
        except OSError:
            time.sleep(1)
    return False


def _start_handover(paths: RuntimePaths, address: str, log: Log) -> None:
    result = subprocess.run(handover_argv(paths), capture_output=True, text=True, timeout=60)
    if result.returncode:
        said = (result.stdout + result.stderr).strip()[-200:]
        raise MakeHomeError(f"This machine couldn't start answering the new home: {said}")
    if not _listening(address or service_state.tailnet_ip(), 60):
        raise MakeHomeError("This machine started answering the new home, but nothing listens yet.")
    log("This machine answers the new home.")


def _stop_handover(log: Log) -> None:
    _systemctl("stop", f"{HANDOVER_UNIT}.service", log=log)


def _tell_home(machine: Machine, address: str, paths: RuntimePaths) -> None:
    agent_client.AgentClient(machine, paths).set_home(address)


def _swap_state(paths: RuntimePaths) -> None:
    """``state/`` is kept as ``state.previous-home/`` (0700) and ``state.helper/`` takes its place."""
    previous = paths.root / PREVIOUS
    if previous.exists():
        raise MakeHomeError(f"A folder called {PREVIOUS} is left from an earlier move. Move it away first.")
    paths.state.rename(previous)
    previous.chmod(0o700)
    (paths.root / HELPER).rename(paths.state)
    paths.state.chmod(0o700)


def _finish_here(paths: RuntimePaths, log: Log) -> None:
    """This machine is an ordinary machine now: its agent answers (and starts after a restart), and it runs no dashboard, no wake page and no Tailscale Serve."""
    from ctl.install import join as install_join
    from ctl.machines import become_home

    _stop_handover(log)
    # Its agent's settings from before it was home: replaced now, and in the way if it becomes home again.
    core_move.discard(paths.root / become_home.PREVIOUS, log)
    result = install_join.fix_agent_service({}, {"log_fn": lambda _name: log, "root": ROOT})
    if not result.get("ok"):
        raise MakeHomeError(f"The agent couldn't be set up here: {result.get('error', '')}")
    _systemctl("disable", "--now", power.WAKE_UNIT, log=log)
    _systemctl("disable", "--now", *power.DASHBOARD_UNITS, log=log)
    subprocess.run(["tailscale", "serve", "reset"], capture_output=True, timeout=60, check=False)


def _combine(target: Machine, paths: RuntimePaths, log: Log) -> bool:
    from ctl.machines import sync

    try:
        return sync.combine(target, paths, log)
    except sync.SyncError as exc:
        raise MakeHomeError(str(exc)) from exc


def _next_generation(paths: RuntimePaths) -> int:
    from ctl.store.control_state import ControlState

    state = ControlState.runtime(paths)
    return int(state.home_epoch()["generation"]) + 1 if state else 0


def _ready_stand_in(paths: RuntimePaths) -> None:
    """This machine is about to stand in for the new home: its page's passphrase hash goes with its agent's settings."""
    from ctl.machines import passphrase, standby

    secret = standby.saved_passphrase(paths)
    if secret:
        write_atomic(paths.root / HELPER / passphrase.FILE, (passphrase.hash_text(secret) + "\n").encode())


def _dump(paths: RuntimePaths, log: Log) -> bool:
    """Save the stopped core's databases where standing in looks for them; False when that failed."""
    try:
        own_version.write_dumps(paths, log)
    except Exception as exc:  # whatever it was: the new home serves already, so this one must finish
        log(f"This machine can stand in only once it has a fresh copy: {exc}")
        return False
    return True


def _keep_copy(paths: RuntimePaths, address: str, generation: int, log: Log) -> None:
    """The core this machine served until now is its standby copy: ``state.previous-home`` waits as Move home's
    ``state.incoming`` does, and the core apps' folders stay where they are (plan 16.6).

    It can take over from it at once, as a copy of the new home at ``address``: this machine may be turned off
    before that home sends one. With no ``address`` it isn't taken over from (its databases weren't saved).
    """
    from ctl.machines.agent import _PathsWithState

    previous, incoming = paths.root / PREVIOUS, paths.root / core_move.INCOMING
    if not previous.is_dir():
        return
    if address:
        try:
            own_version.become_copy(paths, previous, address, generation)
            # Home may have moved to turn this machine off: the new home does that, never this one later.
            records.delete(*turn_off.PENDING, _PathsWithState(paths.root, previous))
        except Exception as exc:  # half changed, it must not be taken over from; the new home has all of it
            log(f"This machine can stand in only once it has a fresh copy: {exc}")
            core_move.discard(previous, log)
            return
    # A copy still there is older than the state this machine served with.
    core_move.discard(incoming, log)
    previous.rename(incoming)


def _old_facts(paths: RuntimePaths) -> dict[str, Any]:
    """What this machine tells the new home about itself, as an agent would: its facts, node ID and version."""
    from ctl.machines import join as home_join
    from ctl.machines.agent import Agent

    return {
        "facts": Agent(paths).facts(),
        "node_id": service_state.tailnet_node_id(),
        "version": home_join.release(ROOT) or __version__,
    }


def _items(
    target: Machine, choices: Choices, paths: RuntimePaths, log: Log
) -> tuple[list[core_move.CoreItem], dict[str, str], list[str]]:
    """Everything that moves, the backup choice for the new home, and the apps that stay (their ids)."""
    layout = machine_layout.gather(paths)
    found = load()
    drives = _target_drives(target, paths, live=True)
    repository = (
        _repository(paths, choices.backup, choices.backup_drive, drives)
        if backup_service.installed(paths) and choices.usual
        else None
    )
    items = core_move.core_items(
        paths,
        moving_services(found.services, choices.usual),
        layout.installed,
        root=ROOT,
        log=log,
        repository=repository,
    )
    backup: dict[str, str] = {}
    if choices.backup == "new":
        backup = {"choice": "new"}
    elif choices.backup == "copy" and repository:
        picked = next(item for item in drives if item.id == choices.backup_drive)
        backup = {"choice": "copy", "path": str(repository[1]), "drive_name": picked.name}
    staying = [app.id for app in stays(layout.installed, found.services, lambda app: layout.where(app).is_home)]
    return items, backup, staying


def _prepare_wake(paths: RuntimePaths, log: Log) -> None:
    """Install the wake page's unit for this checkout before anything stops. It is never enabled: a restart mid-move shows nothing."""
    from ctl.install import services as install_services

    if install_services.write_unit(ROOT, power.WAKE_UNIT, log) or not _systemctl("daemon-reload", log=log):
        raise MakeHomeError("The page that says Mu3Lab is moving couldn't be set up, so nothing was paused.")


def _wake_start(log: Log) -> None:
    _systemctl("restart", power.WAKE_UNIT, log=log)


def _wake_stop(log: Log) -> None:
    _systemctl("stop", power.WAKE_UNIT, log=log)


def _ready_ssh(log: Log) -> None:
    """The new home reaches Docker here over SSH, so a home without an SSH server gets one first."""
    from ctl.install import join as install_join

    if why := install_join.ready_ssh_server(log):
        raise MakeHomeError(why)


def _agent(machine: Machine, action: str, body: dict[str, Any] | None, paths: RuntimePaths) -> None:
    agent_client.AgentClient(machine, paths).become_home(action, body)


def _agent_record(machine: Machine, paths: RuntimePaths) -> dict[str, Any]:
    return agent_client.AgentClient(machine, paths).become_home_record()


@dataclass
class Effects:
    """Everything that reaches outside the state folder, so the order of the steps can be tested with fakes."""

    items: Callable[
        [Machine, Choices, RuntimePaths, Log], tuple[list[core_move.CoreItem], dict[str, str], list[str]]
    ] = _items
    ready_ssh: Callable[[Log], None] = _ready_ssh
    open_root: Callable[..., None] = core_move.open_root
    agent: Callable[[Machine, str, dict[str, Any] | None, RuntimePaths], None] = _agent
    agent_record: Callable[[Machine, RuntimePaths], dict[str, Any]] = _agent_record
    combine: Callable[[Machine, RuntimePaths, Log], bool] = _combine
    copy_core: Callable[..., None] = core_move.copy_core
    compare_core: Callable[..., list[str]] = core_move.compare_core
    receiving: Callable[..., contextlib.AbstractContextManager[None]] = core_move.receiving
    stop_core: Callable[..., None] = core_move.stop_core
    start_core: Callable[..., None] = core_move.start_core
    jobs_busy: Callable[[RuntimePaths], int] = _active_jobs
    prepare_wake: Callable[[RuntimePaths, Log], None] = _prepare_wake
    ports: Callable[[RuntimePaths], list[int]] = power._caddy_ports
    wake_start: Callable[[Log], None] = _wake_start
    wake_answers: Callable[[], bool] = power._wake_answers
    wake_stop: Callable[[Log], None] = _wake_stop
    write_helper: Callable[[RuntimePaths, str, str, str], str] = write_helper
    authorize_key: Callable[[RuntimePaths, str], None] = authorize_key
    remove_key: Callable[[RuntimePaths], None] = remove_key
    start_handover: Callable[[RuntimePaths, str, Log], None] = _start_handover
    stop_handover: Callable[[Log], None] = _stop_handover
    remove_helper: Callable[[RuntimePaths], None] = remove_helper
    tell_home: Callable[[Machine, str, RuntimePaths], None] = _tell_home
    can_rename: Callable[[], bool] = tailscale_share.can_rename_devices
    node_id: Callable[[], str] = service_state.tailnet_node_id
    move_address: Callable[..., home_address.AddressChange] = home_address.move_address
    undo_address: Callable[..., None] = home_address.undo_address
    old_facts: Callable[[RuntimePaths], dict[str, Any]] = _old_facts
    swap_state: Callable[[RuntimePaths], None] = _swap_state
    finish_here: Callable[[RuntimePaths, Log], None] = _finish_here
    next_generation: Callable[[RuntimePaths], int] = _next_generation
    ready_stand_in: Callable[[RuntimePaths], None] = _ready_stand_in
    dump: Callable[[RuntimePaths, Log], bool] = _dump
    keep_copy: Callable[[RuntimePaths, str, int, Log], None] = _keep_copy
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic


# ================================================================ the job


@dataclass
class Job:
    paths: RuntimePaths
    log: Log
    fx: Effects
    old: Machine
    target: Machine
    choices: Choices
    items: list[core_move.CoreItem] = field(default_factory=list)
    backup: dict[str, str] = field(default_factory=dict)
    staying: list[str] = field(default_factory=list)
    token: str = ""
    told: list[Machine] = field(default_factory=list)
    change: home_address.AddressChange | None = None
    did: set[str] = field(default_factory=set)  # what has been done, so a rollback undoes only that
    target_is_home: bool = False
    generation: int = 0
    old_stands_in: bool = False

    def say(self, step: str, detail: str) -> None:
        self.log(detail)
        write_record(self.paths, state="running", step=step, detail=detail)

    @property
    def others(self) -> list[Machine]:
        return [m for m in registry.all_machines(self.paths) if not m.is_home and m.id != self.target.id]


def _follow(job: Job, action: str, body: dict[str, Any] | None, seconds: float, *, uncertain: bool = False) -> None:
    """Ask the new home's agent to run ``action`` and watch its record until it says done or failed.

    ``uncertain``: running out of time doesn't prove failure (the machine may still finish), so it
    raises ``Uncertain``, which nothing is rolled back for.
    """
    fx, target = job.fx, job.target
    before = fx.agent_record(target, job.paths).get("updated_at")
    fx.agent(target, action, body, job.paths)
    started, silent_since, shown = fx.clock(), None, ""
    while True:
        try:
            record = fx.agent_record(target, job.paths)
        except agent_client.MachineUnreachable:
            silent_since = fx.clock() if silent_since is None else silent_since
            if fx.clock() - silent_since > UNREACHABLE_GRACE:
                raise
        else:
            silent_since = None
            if record.get("action") == action and record.get("updated_at") != before:
                if record.get("state") == "done":
                    return
                if record.get("state") == "failed":
                    why = record.get("error") or "it gave no reason"
                    raise MakeHomeError(f"{target.name} couldn't finish: {why}")
                if (detail := str(record.get("detail") or "")) and detail != shown:
                    shown = detail
                    write_record(job.paths, detail=f"{target.name}: {detail}")
        if fx.clock() - started > seconds:
            words = f"{target.name} didn't finish in {int(seconds // 60)} minutes."
            raise (Uncertain if uncertain else MakeHomeError)(words)
        fx.sleep(POLL_SECONDS)


def prepare(job: Job) -> None:
    if (job.paths.root / PREVIOUS).exists():  # in the way of the last step, when the other machine is home already
        raise MakeHomeError(f"A folder called {PREVIOUS} is left from an earlier move. Move it away first.")
    job.fx.ready_ssh(job.log)
    job.fx.open_root(job.paths, (job.old, job.target), job.log)
    _follow(job, "prepare", None, PREPARE_WAIT)


def first_copy(job: Job) -> None:
    job.fx.combine(job.target, job.paths, job.log)  # the copy replaces what the target holds
    job.items, job.backup, job.staying = job.fx.items(job.target, job.choices, job.paths, job.log)
    job.fx.copy_core(job.items, job.target, job.log, final=False)


def pause(job: Job) -> None:
    """The moving page takes Caddy's addresses, then the core, the dashboard and the worker stop; the apps that stay keep running."""
    fx = job.fx
    if busy := fx.jobs_busy(job.paths):
        plural = "s" if busy != 1 else ""
        raise MakeHomeError(f"{busy} task{plural} started while Mu3Lab got ready. Nothing was paused.")
    fx.prepare_wake(job.paths, job.log)
    job.did.add("paused")
    write_record(job.paths, paused=True, ports=fx.ports(job.paths))
    job.did.add("stopped")
    fx.stop_core(job.log, job.paths)
    fx.wake_start(job.log)
    deadline = fx.clock() + WAKE_PAGE_WAIT
    while not fx.wake_answers():
        if fx.clock() > deadline:
            raise MakeHomeError("The page that says Mu3Lab is moving didn't start.")
        fx.sleep(1)


def final_copy(job: Job) -> None:
    with job.fx.receiving(job.items, job.target, job.log):
        job.fx.copy_core(job.items, job.target, job.log, final=True)
        differences = job.fx.compare_core(job.items, job.target, job.log)
    if differences:
        raise MakeHomeError(f"What was copied to {job.target.name} doesn't match the original: {differences[0]}")


def helper(job: Job) -> None:
    """This machine gets ready to be an ordinary machine: its agent answers the new home, which is let in, and every other machine is told."""
    fx, ip = job.fx, job.target.tailnet_ip
    job.did.add("helper")
    job.token = fx.write_helper(job.paths, job.old.id, ip, job.target.dns_name)
    job.did.add("key")
    fx.authorize_key(job.paths, ip)
    job.did.add("handover")
    fx.start_handover(job.paths, job.old.tailnet_ip, job.log)
    for machine in job.others:
        job.told.append(machine)
        job.log(f"Telling {machine.name} where the new home is.")
        fx.tell_home(machine, ip, job.paths)


def address(job: Job) -> None:
    fx = job.fx
    if job.choices.address == "keep":
        steps = home_address.rename_plan(
            home_address.device_of(job.old), home_address.device_of(job.target), job.choices.keep_name, fx.can_rename()
        )
        if steps.manual:  # the person does the renames; the page shows how while the job waits
            write_record(
                job.paths, steps=list(steps.steps), detail="Waiting for you to rename the machines in Tailscale."
            )
    try:
        change = fx.move_address(
            job.old,
            job.target,
            job.choices.address,
            job.log,
            keep_name_for_old=job.choices.keep_name,
            own_node_id=fx.node_id(),
        )
    except home_address.AddressError as exc:
        job.change = exc.change
        raise
    job.change = change
    write_record(job.paths, steps=[], address=home_address.dashboard_url(change.new_dns_name))


def start_input(
    old: Machine,
    report: dict[str, Any],
    *,
    token: str,
    link_token: str,
    staying: list[str],
    change: home_address.AddressChange,
    backup: dict[str, str],
    generation: int = 0,
    usual: bool = False,
    old_stands_in: bool = False,
) -> dict[str, Any]:
    """What only the old home knows, for the new home's ``start`` (it holds tokens: sent once, never logged)."""
    facts = report["facts"]
    lan = facts.get("lan") or {}
    host_key = " ".join(str(facts.get("ssh_host_key") or "").split()[:2])
    if not host_key:
        raise MakeHomeError("This machine's SSH key couldn't be read, so the new home couldn't connect to it.")
    stored = {key: value for key, value in facts.items() if key != "ssh_host_key"}
    return {
        "old_home": {
            "id": old.id,
            "fields": {
                "node_id": report.get("node_id", ""),
                "tailnet_ip": facts.get("tailnet_ip") or old.tailnet_ip,
                "dns_name": old.dns_name or facts.get("dns_name", ""),
                "ssh_user": facts.get("ssh_user", ""),
                "lan_ip": lan.get("ip", ""),
                "lan_mac": lan.get("mac", ""),
                "lan_iface": lan.get("iface", ""),
                "lan_cidr": lan.get("cidr", ""),
                "facts_json": json.dumps(stored, sort_keys=True),
                "agent_version": report.get("version", ""),
            },
            "agent_token": token,
            "ssh_host_key": host_key,
            "link_token": link_token,
        },
        "stayed": staying,
        "address": {"choice": change.choice, "old_dns_name": change.old_dns_name, "new_dns_name": change.new_dns_name},
        "backup": backup,
        # Home follows the power (plan 16.6): the next generation, whether the target becomes the usual
        # home, and whether the old home now stands in for it.
        "generation": generation,
        "usual": usual,
        "old_stands_in": old_stands_in,
    }


def start(job: Job) -> None:
    if job.change is None:
        raise MakeHomeError("The address wasn't settled.")
    job.generation = job.fx.next_generation(job.paths)
    # The two swap places when either stood in for the other (a move to the stand-in, or home handed back).
    job.old_stands_in = job.target.can_stand_in or job.old.can_stand_in
    body = start_input(
        job.old,
        job.fx.old_facts(job.paths),
        token=job.token,
        link_token=secrets.token_hex(32),
        staying=job.staying,
        change=job.change,
        backup=job.backup,
        generation=job.generation,
        usual=job.choices.usual,
        old_stands_in=job.old_stands_in,
    )
    job.did.add("target_started")  # even if the answer is lost, the request may have landed
    _follow(job, "start", body, START_WAIT, uncertain=True)
    job.target_is_home = True


def finish(job: Job) -> None:
    """The old home's own state is kept, its helper state takes its place, and it stops being a home in every way that matters."""
    fx, paths = job.fx, job.paths
    shutil.copy2(
        paths.state / RECORD, paths.root / HELPER / RECORD
    )  # the record goes on in the state that replaces this one
    dumped = False
    if job.old_stands_in:
        # The two swap places: this one stands in for the new home now.
        fx.ready_stand_in(paths)
        dumped = fx.dump(paths, job.log)
    fx.swap_state(paths)
    if job.generation:
        home_guard.write(paths.state, job.generation)
    fx.finish_here(paths, job.log)
    if job.old_stands_in:
        fx.keep_copy(paths, job.target.tailnet_ip if dumped else "", job.generation, job.log)


def _sentence(exc: Exception) -> str:
    """The sentence to show for a failure: ours are safe; anything else says where its log is."""
    return str(exc) if isinstance(exc, SAFE) else f"Something went wrong. Its log: journalctl --user -u {UNIT}"


STEPS: tuple[tuple[str, str, Callable[[Job], None]], ...] = (
    ("prepare", "Getting {target} ready", prepare),
    ("copy", "Copying Mu3Lab's data to {target} while everything keeps running", first_copy),
    ("pause", "Pausing Mu3Lab for the last copy", pause),
    ("final_copy", "Copying what changed and checking every file", final_copy),
    ("helper", "Getting {old} ready to be another machine", helper),
    ("address", "Moving the address", address),
    ("start", "Starting Mu3Lab on {target}", start),
    ("finish", "Finishing on {old}", finish),
)


def rollback(job: Job, reason: str) -> None:
    """Put everything back, newest first, undoing only what was done; the old home carries on as home.

    A step that can't be undone doesn't stop the others: what is left is named in the record.
    """
    fx, paths = job.fx, job.paths
    problems: list[str] = []

    def attempt(what: str, undo: Callable[[], None]) -> None:
        try:
            undo()
        except Exception as exc:
            job.log(f"{what} failed: {type(exc).__name__}: {exc}")
            problems.append(f"{what}: {_sentence(exc)}")

    write_record(paths, state="running", step="rollback", detail=f"Putting {job.old.name} back as it was.")
    if "target_started" in job.did:
        attempt(f"Putting {job.target.name} back", lambda: _follow(job, "abort", None, ABORT_WAIT))
    if job.change is not None:
        change = job.change
        attempt("Putting the machines' names back", lambda: fx.undo_address(change, job.log))
    for machine in reversed(job.told):
        back = functools.partial(fx.tell_home, machine, job.old.tailnet_ip, paths)
        attempt(f"Telling {machine.name} the home is back", back)
    if "handover" in job.did:
        attempt("Stopping the agent here", lambda: fx.stop_handover(job.log))
    if "key" in job.did:
        attempt("Removing the key", lambda: fx.remove_key(paths))
    if "helper" in job.did:
        attempt("Removing the settings made for the handover", lambda: fx.remove_helper(paths))
    if "stopped" in job.did:
        attempt(
            "Starting Mu3Lab here again",
            lambda: fx.start_core(job.log, paths, before_proxy=lambda: fx.wake_stop(job.log)),
        )
    if "paused" in job.did:
        attempt("Stopping the moving page", lambda: fx.wake_stop(job.log))
    core_move.clean_scratch(paths)
    message = f"Mu3Lab stayed on {job.old.name}: {reason}"
    if problems:
        message += " Some things couldn't be put back: " + "; ".join(problems)
    write_record(
        paths,
        state="rolled_back",
        step="rolled_back",
        detail=f"Mu3Lab stayed on {job.old.name}.",
        error=message,
        paused=False,
        steps=[],
    )


def run(paths: RuntimePaths | None = None, log: Log = lambda _line: None, fx: Effects | None = None) -> None:
    """The job: every step in turn. A failure before the new home started is rolled back; one after is reported."""
    paths, fx = paths or RuntimePaths(), fx or Effects()
    record = read_record(paths)
    try:
        job = Job(
            paths, log, fx, registry.home(paths), registry.get(record["target"], paths), Choices(**record["choices"])
        )
    except (KeyError, TypeError, LookupError):
        write_record(paths, state="failed", error="Mu3Lab doesn't know which machine to make home.")
        return
    words = {"target": job.target.name, "old": job.old.name}
    for step_id, label, function in STEPS:
        job.say(step_id, label.format(**words))
        try:
            function(job)
        except Uncertain as exc:
            write_record(
                paths,
                state="failed",
                error=f"{exc} Nothing was undone: {job.old.name} is still paused. Open {job.target.name}'s dashboard "
                f"to see whether it started; if it didn't, run ./start.sh on {job.old.name}.",
            )
            return
        except Exception as exc:
            if not isinstance(exc, SAFE):
                log(f"{step_id} failed: {type(exc).__name__}: {exc}")
            if job.target_is_home:
                write_record(
                    paths,
                    state="failed",
                    error=f"{job.target.name} is the home machine now, but finishing on {job.old.name} failed: "
                    f"{_sentence(exc)} On {job.old.name}, run: systemctl --user disable --now mu3lab-ctl "
                    "mu3lab-worker mu3lab-wake; tailscale serve reset.",
                )
            else:
                rollback(job, _sentence(exc))
            return
    core_move.clean_scratch(paths)
    write_record(
        paths,
        state="done",
        step="done",
        detail=f"{job.target.name} is the home machine now.",
        error="",
        paused=False,
    )


def main(argv: list[str]) -> int:
    if argv[:1] != ["run"]:
        print("usage: python -m ctl.machines.make_home run", file=sys.stderr)
        return 2
    from ctl.status import logs

    logs.configure()
    run(log=lambda line: print(line, file=sys.stderr, flush=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
