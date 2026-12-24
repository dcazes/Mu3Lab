"""The pieces that move Mu3Lab's core to another machine (docs/multi-machine-plan.md, 14.6).

The core is Mu3Lab's own state (``state/``) and the apps that never leave the home machine
(``AppManifest.home_only``: Caddy, Authentik, Vaultwarden, Kopia). Making another machine home
copies them while they run, stops only them, copies what changed and compares every file, so these
steps are kept apart from the job that uses them: a later phase (home following the power) moves the
core the same way.

Home's ``state/`` goes to ``state.incoming/`` on the target and never over the target's own
``state/``, which holds what its agent needs (``agent.json``, ``agent.token``). The databases are
never copied as files while Mu3Lab may be writing them: each is saved with SQLite's backup API into
a scratch folder, and that folder is what is sent.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import shlex
import shutil
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from ctl import machines, power
from ctl.catalog.registry import ROOT, Service
from ctl.drives import transfer
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control
from ctl.lifecycle.uninstall import data_directories
from ctl.machines import moves
from ctl.machines.registry import Machine
from ctl.store.secret_file import write_atomic

Log = Callable[[str], None]
INCOMING = machines.INCOMING
SCRATCH = "state.copy"  # on home: the databases, saved safely, ready to send
STOPPED = "core-stopped.json"  # in state/: what stop_core stopped, so start_core can start exactly that
# Left out of a state copy: sockets and locks of this machine's processes, a job's record, and the
# files that make another machine's agent answer. Databases are named by ``databases`` instead.
VOLATILE = (
    "worker.sock",
    "*.lock",
    "*-wal",
    "*-shm",
    "*.tmp",
    "*.damaged*",
    "make-home.json",
    "become-home.json",
    "agent.json",
    "agent.token",
    "helper-kit",  # this home's own way back to being an ordinary machine (standby.write_kit)
    "split-base",  # what this home and another both started from, before they are combined (own_version)
    "takeover.hash",  # a stand-in's own passphrase hash
    STOPPED,
)
# Kopia's cache and logs in the state folder: gigabytes that it makes again by itself.
CACHES = ("/kopia/cache", "/kopia/logs", "/kopia-server/*")
_SQLITE_HEADER = b"SQLite format 3\x00"
Kind = Literal["state", "databases", "folder", "volume", "project", "repository"]


@dataclass(frozen=True)
class CoreItem:
    """One thing that moves: a folder or named volume on this machine, and where it goes on the target."""

    kind: Kind
    app_id: str  # "" for Mu3Lab's own state
    label: str  # for the log and the plan
    source: Path | str
    destination: Path | str
    exclude: tuple[str, ...] = ()


# ---------------------------------------------------------------- what moves


def core_services(services: Iterable[Service]) -> list[Service]:
    """The apps that move with the home machine, in start order (foundation first)."""
    return [service for service in services if service.manifest.home_only]


def databases(state: Path) -> list[str]:
    """The SQLite databases directly in ``state/``, found by their header (a damaged copy is not one)."""
    found = []
    for path in sorted(state.iterdir()) if state.is_dir() else []:
        if not path.is_file() or fnmatch.fnmatch(path.name, "*.damaged*"):
            continue
        with contextlib.suppress(OSError), path.open("rb") as handle:
            if handle.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER:
                found.append(path.name)
    return found


def _glob(name: str) -> str:
    """A file name as an rsync pattern anchored at the top: its wildcard characters taken literally."""
    return "/" + "".join(f"\\{c}" if c in "*?[]\\" else c for c in name)


def core_items(
    paths: RuntimePaths,
    services: Iterable[Service],
    installed: Iterable[str],
    *,
    root: Path = ROOT,
    log: Log = lambda _line: None,
    volumes: Callable[..., list[str]] = moves.volumes,
    repository: tuple[Path, Path] | None = None,
) -> list[CoreItem]:
    """Everything that moves, state first: Mu3Lab's state, then each core app's data, volumes and project.

    ``repository`` is the Kopia repository's folder here and where it goes on the target; it is only
    given when the person chose to copy it (it sits on a drive of its own, and is large).
    """
    names = databases(paths.state)
    volatile = tuple(_glob(name) for name in names) + tuple(f"/{pattern}" for pattern in VOLATILE) + CACHES
    destination = paths.root / INCOMING
    items = [
        CoreItem("state", "", "Mu3Lab's settings and accounts", paths.state, destination, volatile),
        CoreItem("databases", "", "Mu3Lab's databases", paths.state, destination),
    ]
    wanted = set(installed)
    for service in core_services(services):
        if service.id not in wanted:
            continue
        for folder in data_directories(service, root, paths=paths):
            items.append(CoreItem("folder", service.id, f"{service.name}'s files", folder, folder))
        # Foundation apps run from the checkout's Compose file; their runtime folder holds only settings.
        for name in volumes(service, app_control.project(service, root), paths, log):
            items.append(CoreItem("volume", service.id, f"{service.name}'s stored data", name, name))
        project = paths.projects / service.id
        if project.is_dir():
            items.append(CoreItem("project", service.id, f"{service.name}'s settings", project, project))
    if repository:
        items.append(CoreItem("repository", "", "The backups", repository[0], repository[1]))
    return items


# ---------------------------------------------------------------- the runtime folder


def open_root(paths: RuntimePaths, machines: Iterable[Machine], log: Log) -> None:
    """Let Mu3Lab's user add and rename folders in the runtime folder on each machine.

    Home's state is copied, set aside and swapped beside ``state/``. Installs before 2026-12-16 made
    the runtime folder writable by root only; the file mover's root puts that right without a password.
    """
    for machine in machines:
        transfer.mover(
            ["chmod g+w /runtime"],
            [(paths.root, "/runtime", False)],
            log,
            shell=True,
            context=transfer.context_of(machine),
        )


def discard(folder: Path, log: Log) -> None:
    """Get rid of a leftover state folder: out of the way at once, then deleted.

    Some of what is in it belongs to root (an app's container wrote it), so what this user can't delete, the
    file mover does. A folder that still can't be deleted is in nobody's way under its new name.
    """
    if not folder.exists():
        return
    aside = folder.with_name(f"{folder.name}.old-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S-%f')}")
    folder.rename(aside)
    shutil.rmtree(aside, ignore_errors=True)
    if aside.exists():
        try:
            command = f"rm -rf -- /runtime/{shlex.quote(aside.name)}"
            transfer.mover([command], [(aside.parent, "/runtime", False)], log, shell=True)
        except (transfer.TransferError, OSError) as exc:
            log(f"{aside.name} couldn't be deleted: {exc}")


# ---------------------------------------------------------------- the databases


def copy_state(state: Path, scratch: Path) -> list[str]:
    """Save each database in ``state/`` into ``scratch`` with SQLite's backup API; returns their names.

    A live database (with its write-ahead log) is read as one consistent whole this way, which
    copying the file never guarantees. The scratch folder is private and starts empty.
    """
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(mode=0o700)
    names = databases(state)
    for name in names:
        target = scratch / name
        target.touch(mode=0o600)
        with sqlite3.connect(f"file:{state / name}?mode=ro", uri=True) as live, sqlite3.connect(target) as saved:
            live.backup(saved)
        target.chmod(0o600)
    return names


def clean_scratch(paths: RuntimePaths) -> None:
    shutil.rmtree(paths.root / SCRATCH, ignore_errors=True)


def _protect(state: Path, names: list[str]) -> tuple[str, ...]:
    """Patterns that keep a copy of the databases alone from deleting the state files already sent."""
    others = [entry.name for entry in state.iterdir() if entry.name not in names]
    return tuple(_glob(name) for name in others)


# ---------------------------------------------------------------- copying and comparing


def _scratch_of(item: CoreItem) -> Path:
    return item.source.parent / SCRATCH  # type: ignore[union-attr]  # a databases item's source is a folder


def copy_core(items: list[CoreItem], target: Machine, log: Log, *, final: bool) -> None:
    """Copy every item to the target; the first time while everything runs, the last once it is stopped."""
    for item in items:
        log(f"{item.label}.")
        if item.kind == "databases":
            names = copy_state(Path(item.source), _scratch_of(item))
            source, exclude = transfer.Endpoint(None, _scratch_of(item)), _protect(Path(item.source), names)
        else:
            source, exclude = transfer.Endpoint(None, item.source), item.exclude
        transfer.copy(source, transfer.Endpoint(target, item.destination), log, final=final, exclude=exclude)


def receiving(items: list[CoreItem], target: Machine, log: Log) -> contextlib.AbstractContextManager[None]:
    """One receiver on the target for every item's last copy and comparison, so the pause stays short."""
    return transfer.receiving(None, [transfer.Endpoint(target, item.destination) for item in items], log)


def compare_core(items: list[CoreItem], target: Machine, log: Log) -> list[str]:
    """Every difference between what was copied and the original, as sentences (empty: identical).

    The databases are compared as the last copy saved them: ``copy_core`` leaves its scratch folder
    in place for this, so a live database is never read twice.
    """
    differences: list[str] = []
    for item in items:
        if item.kind == "databases":
            scratch = _scratch_of(item)
            if not scratch.is_dir():
                differences.append(f"{item.label} were not copied.")
                continue
            source = transfer.Endpoint(None, scratch)
            exclude = _protect(Path(item.source), databases(Path(item.source)))
        else:
            source, exclude = transfer.Endpoint(None, item.source), item.exclude
        found = transfer.compare(source, transfer.Endpoint(target, item.destination), log, exclude=exclude)
        differences.extend(f"{item.label}: {line}" for line in found)
    return differences


# ---------------------------------------------------------------- stopping and starting


def _record(paths: RuntimePaths) -> Path:
    return paths.state / STOPPED


def stop_core(log: Log, paths: RuntimePaths | None = None, *, services: Iterable[Service] | None = None) -> None:
    """Stop the core apps, then Mu3Lab's own dashboard and worker and the front door, in turning-off order.

    Only the core and its chat connectors: every other app keeps running. What was stopped is written down first, so
    ``start_core`` starts exactly that, even after a crash.
    """
    from ctl.catalog.registry import load
    from ctl.chat.mcp_catalog import load as load_connectors

    paths = paths or RuntimePaths()
    apps = {service.id for service in core_services(services or load().services)}
    core = {f"{power.PREFIX}{app}" for app in apps}
    core |= {
        f"{power.PREFIX}mcp-{connector.id}" for connector in load_connectors(load()) if connector.service_id in apps
    }
    containers = [item for item in power.running_containers() if item["project"] in core]
    write_atomic(_record(paths), json.dumps({"containers": containers}).encode())
    log("Stopping the background worker")
    power._systemctl("stop", power.WORKER_UNIT, log=log)
    stopped = False

    def before(rank: int, _names: list[str]) -> None:
        nonlocal stopped
        if rank >= power.IDENTITY and not stopped:
            log("Stopping the dashboard")
            power._systemctl("disable", "--now", *power.DASHBOARD_UNITS, log=log)
            stopped = True

    power.stop_batches(containers, log, before=before)
    if not stopped:
        power._systemctl("disable", "--now", *power.DASHBOARD_UNITS, log=log)


def start_core(
    log: Log,
    paths: RuntimePaths | None = None,
    *,
    services: Iterable[Service] | None = None,
    before_proxy: Callable[[], None] | None = None,
) -> None:
    """Start what ``stop_core`` stopped: sign-in and the core apps, the dashboard and worker, then the front door.

    ``before_proxy`` runs just before the front door starts: a page that answers on its addresses
    (the wake page) lets go of them there.
    """
    from ctl.catalog.registry import load

    paths = paths or RuntimePaths()
    try:
        stopped = json.loads(_record(paths).read_text(encoding="utf-8"))["containers"]
    except (OSError, ValueError, KeyError):
        log("Nothing was stopped, so there is nothing to start.")
        return
    containers: list[dict[str, Any]] = list(reversed(stopped))
    by_name = {f"{power.PREFIX}{service.id}": service for service in (services or load().services)}
    core = [item for item in containers if power.CORE <= item["rank"] < power.PROXY]
    log("Starting sign-in and the core apps")
    power.start_levels(core, log)
    power.wait_core_healthy(core, by_name, log)
    for rank in (power.APPS, power.CONNECTORS):
        power.start_levels([item for item in containers if item["rank"] == rank], log)
    log("Starting the dashboard")
    power._systemctl("enable", *power.DASHBOARD_UNITS, log=log)
    power._systemctl("start", *power.DASHBOARD_UNITS, log=log)
    if not power._wait_until(lambda: power._answers(power.DASHBOARD_HEALTH), 120):
        log("The dashboard is not answering yet; carrying on.")
    if before_proxy:
        before_proxy()
    power.start_levels([item for item in containers if item["rank"] == power.PROXY], log)
    _record(paths).unlink(missing_ok=True)
