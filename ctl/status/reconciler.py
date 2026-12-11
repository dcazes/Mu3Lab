"""Observe services on a worker thread, independently of long-running jobs."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from ctl.catalog.registry import load
from ctl.engine.core_setup import plan as core_plan
from ctl.engine.service_ops import project_path
from ctl.engine.service_state import compose_snapshot, status, tailnet_dns_name, tailnet_serve_status
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry as machine_registry
from ctl.status import signals, snapshots
from ctl.status.host import observe_system
from ctl.store import db, records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore, job_params, redact

ROOT = Path(__file__).resolve().parents[2]
INTERVAL = 60  # a page showing app statuses asked: checked again at most once a minute
IDLE_INTERVAL = 300  # nobody is looking: Docker, Tailscale and every route are checked rarely
BUSY_INTERVAL = 5  # an app is installing, starting, stopping or updating: only that app, often
SETTLING_SECONDS = 120  # after its action ends, an app keeps the quick checks while it comes up
IDLE_WAIT = 60  # the longest sleep between looks; a queued job or an opened status page wakes it sooner
# Actions that change whether an app runs. "core-suite" stands for every core app at once.
BUSY_KINDS = frozenset({"lifecycle", "update", "restore"})
EVERY_APP = "core-suite"


def _machines(paths: RuntimePaths) -> list[machine_registry.Machine]:
    """Every machine; none before the state folder exists."""
    try:
        return machine_registry.all_machines(paths)
    except LookupError:
        return []


def _answering(machine: machine_registry.Machine) -> bool:
    """Whether to ask the machine about its containers: home always, another machine only while on.

    Asleep, waking, not answering, joining, updating or being removed: anything asked of it would
    come back empty and make its apps look uninstalled, so its apps keep their last observation.
    """
    return machine.is_home or machine.state == "on"


def _placements(paths: RuntimePaths) -> dict[str, str]:
    """The machine id of every app placed on another machine; none before the state folder exists."""
    state = ControlState.runtime(paths)
    return state.placements() if state else {}


def _compose_projects(
    machines: list[machine_registry.Machine], paths: RuntimePaths
) -> tuple[dict[str, str], dict[str, list[dict[str, str]]]]:
    """Compose states and containers by project folder, each read from the machine it runs on.

    With one machine (or none recorded yet) that is a single Docker call, as before Mu3Lab knew
    about machines. Otherwise every machine that answers is asked, and a folder counts only from the
    machine the registry places it on: a moved app's old copy left on its old machine has the same
    folder, and must never be taken for the app. Folders the registry doesn't place are home's.
    """
    if len(machines) <= 1:
        return compose_snapshot()
    owners: dict[str, str] = {}
    states: dict[str, str] = {}
    containers: dict[str, list[dict[str, str]]] = {}
    for machine in machines:
        if not _answering(machine):
            continue
        seen_states, seen_containers = compose_snapshot(context=machine.context)
        for folder, state in seen_states.items():
            if folder not in owners:
                try:
                    owners[folder] = machine_registry.context_for_project(Path(folder), paths)
                except LookupError:
                    owners[folder] = ""  # a link or relay folder of a machine that is gone belongs to no one
            if owners[folder] == machine.context:
                states[folder] = state
                containers[folder] = seen_containers.get(folder, [])
    return states, containers


def reconcile(paths: RuntimePaths = RuntimePaths(), only: set[str] | None = None) -> None:
    """Check every app, or just the ``only`` ones (an action is under way for them).

    Apps on another machine that isn't on (asleep, waking, not answering...) aren't checked: their
    last observation stays as it was.
    """
    registry = load()
    machines = _machines(paths)
    away = {machine.id for machine in machines if not _answering(machine)}
    state = ControlState.runtime(paths)
    lost = set(state.lost_apps()) if state else set()  # their machine was forgotten: nothing to look at
    services = [
        service
        for service in registry.services
        if (only is None or service.id in only)
        and service.id not in lost
        and not (away and machine_registry.machine_of(service.id, paths).id in away)
    ]
    if not services:
        return
    dns_name = tailnet_dns_name()
    serve = tailnet_serve_status()
    ports = {int(port) for port in serve["ports"]} if isinstance(serve["ports"], list) else set()
    states, containers = _compose_projects(machines, paths)
    # Route history (last success, consecutive misses) carries across cycles.
    previous = snapshots.read(paths)

    placed = _placements(paths)
    homes = [machine for machine in machines if machine.is_home]
    by_id = {machine.id: machine for machine in machines}

    def observe(service):
        return status(
            service,
            dns_name,
            ROOT,
            ports,
            states,
            serve_readable=serve["state"] == "available",
            previous=previous.get(service.id),
            machine=by_id.get(placed.get(service.id, ""), homes[0] if homes else None),
        )

    with ThreadPoolExecutor(max_workers=min(4, len(services))) as pool:
        projections = list(pool.map(observe, services))
    for service, projection in zip(services, projections, strict=True):
        projection["containers"] = containers.get(str(project_path(service, ROOT).resolve()), [])
    observed_at = datetime.now(UTC).isoformat(timespec="seconds")
    if only is not None:
        snapshots.write(projections, observed_at, paths)
        return
    core = core_plan(ROOT)
    system = observe_system(registry, ROOT)
    with db.connect(db.database(paths)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        snapshots.write(projections, observed_at, paths)
        records.put("status", "network", {"dns_name": dns_name}, paths)
        records.put("status", "core", core, paths)
        records.put("status", "system", system | {"observed_at": observed_at}, paths)


def busy_apps(paths: RuntimePaths = RuntimePaths()) -> set[str]:
    """Apps with an install, start, stop, update or restore under way."""
    store = JobStore.runtime(paths)
    try:
        jobs = store.active_jobs() if store else []
    except sqlite3.Error:
        return set()  # the regular checks go on; quick ones resume once the job list reads again
    busy: set[str] = set()
    for job in jobs:
        if job["kind"] in BUSY_KINDS:
            # A machine job (moving apps, restoring one onto another machine) names its apps in its params.
            params = job_params(job)
            busy.update(filter(None, (str(job["service_id"]), params.get("app"), *params.get("apps", "").split(","))))
    return busy


def full_check_due(last_full: float | None, wanted_at: float, now: float) -> bool:
    """Every 5 minutes, or sooner when a page showing statuses asked and the last check is a minute old."""
    if last_full is None:
        return True
    age = now - last_full
    return age >= IDLE_INTERVAL or (wanted_at > last_full and age >= INTERVAL)


def next_look(last_full: float | None, last_busy: float, settling: bool, now: float) -> float:
    """Seconds to sleep before looking again, unless woken: the next quick check while an app is
    changing, else the next full check (sooner once a status page asked), at most ``IDLE_WAIT``."""
    if settling:
        pause = BUSY_INTERVAL - (now - last_busy)
    elif last_full is None:
        pause = 0.0
    else:
        age = now - last_full
        pause = (INTERVAL if signals.status_wanted_at() > last_full else IDLE_INTERVAL) - age
    return min(IDLE_WAIT, max(1.0, pause))


def start(stopping: threading.Event, after_full: Callable[[], None] | None = None) -> threading.Thread:
    """Watch every app on its own thread; ``after_full`` runs after each check of every app."""

    def observe() -> None:
        log = logging.getLogger(__name__)
        last_full: float | None = None
        last_busy = 0.0
        # App -> when its quick checks end; renewed while its action runs.
        settling: dict[str, float] = {}
        while not stopping.is_set():
            # A job moved on (``changed``): its app is looked at at once rather than on the next tick.
            moved = signals.changed.is_set()
            signals.changed.clear()
            now = time.time()
            if RuntimePaths().state.is_dir():
                try:
                    for app in busy_apps():
                        settling[app] = now + SETTLING_SECONDS
                    settling = {app: until for app, until in settling.items() if until > now}
                    quick = moved or now - last_busy >= BUSY_INTERVAL
                    if full_check_due(last_full, signals.status_wanted_at(), now) or (EVERY_APP in settling and quick):
                        last_full = last_busy = now
                        reconcile()
                        if after_full is not None:
                            try:
                                after_full()
                            except Exception as exc:  # never stops the status checks
                                log.warning("After the status check: %s", redact(str(exc)))
                    elif settling and quick:
                        last_busy = now
                        reconcile(only=set(settling))
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.warning("Status observation deferred: %s", redact(str(exc)))
            signals.changed.wait(timeout=next_look(last_full, last_busy, bool(settling), time.time()))

    thread = threading.Thread(target=observe, name="mu3lab-status", daemon=True)
    thread.start()
    return thread
