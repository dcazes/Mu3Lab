"""Persistent Mu3Lab workflow worker.

The web process queues reviewed jobs; this process claims durable leases from
SQLite. A job whose worker died is claimed again; restores and updates then
fail as interrupted and wait for the owner (``ctl.lifecycle.maintenance``).

Only one worker executes at a time (``resource_locks.WorkerLock``): a second
one, or a restarted one while a paused one still lives, waits. Each job holds
its resource's lock while it runs, and no job is claimed while a command an
earlier worker started is still running (``job_processes``).

Jobs run one at a time, in the order they were asked for, with two exceptions
(``_together``), up to ``SIDE_BY_SIDE`` at once:

- updates of catalog apps that have nothing to do with each other run side by side;
- beside a job that copies for hours (``_changing``: an import, a library or app
  move, the second backup copy), other apps can be started, stopped and
  restarted, and Kopia's backups get the database copies they wait for. Those
  copies also pass jobs waiting before them, since a backup is skipped when its
  copy comes too late.

What jobs share (the private ingress, sign-in, the backup repository, chat) is
locked step by step.
While updates wait or run, the upkeep that talks to apps waits too, and runs
once after the last one, instead of after each app.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from ctl import imports, machines, self_update
from ctl.ai import local_models
from ctl.ai.provider_ops import execute_claimed as execute_provider_claimed
from ctl.alerts import checks as alert_checks
from ctl.automations import engine as automation_engine
from ctl.backup import backup_location, backup_service, rebuild, second_copy
from ctl.catalog.registry import Registry, Service
from ctl.chat import chat_ops
from ctl.chat.chat_ops import sync_agents
from ctl.chat.mcp_ops import execute_claimed as execute_mcp_claimed
from ctl.drives import disk_cleanup, libraries, storage
from ctl.engine.core_setup import execute_claimed
from ctl.engine.install import run_periodic
from ctl.engine.service_ops import execute_claimed as execute_service_claimed
from ctl.engine.service_state import tailnet_dns_name, tailnet_ip
from ctl.host import job_guard, resource_locks
from ctl.household import access, departures, people
from ctl.machines import jobs as machine_jobs
from ctl.machines import registry as machine_registry
from ctl.machines import upkeep as machine_upkeep
from ctl.status import logs, reconciler, resource_usage, sign_in, signals
from ctl.store import records
from ctl.store import workflows as workflow_secrets
from ctl.store.control_state import ControlState
from ctl.tasks.job_processes import JobProcesses
from ctl.tasks.jobs import JobConflict, JobStore, job_params

ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 2  # while an earlier worker's command or the runtime layout is still settling
# With nothing to do the worker sleeps until the dashboard nudges it (``signals.nudge``), and at
# most this long, so upkeep keeps its pace and a missed nudge only delays work.
IDLE_SECONDS = 30.0
# Upkeep that talks to apps (each app's ``hooks.periodic``, the backup service's and the chat
# connectors') runs when something happened: a job finished, an app started or stopped outside
# Mu3Lab, the household or the backup settings changed, or the worker started. It runs at once,
# then each minute for a while so steps waiting on an app that is still starting are retried, and
# otherwise once an hour as a safety pass. A running backup keeps the backup upkeep each minute.
EVENT_FOLLOW_UP_SECONDS = 600
EVENT_RETRY_SECONDS = 60
SAFETY_PASS_SECONDS = 3600
log = logging.getLogger("mu3lab.worker")


_upstream_checking = threading.Event()


def _check_upstream() -> None:
    try:
        from ctl.catalog.registry import load as load_registry
        from ctl.lifecycle import upstream

        upstream.check_due(load_registry(), ROOT, log.info)
    except Exception as exc:
        log.warning(f"Mu3Lab's check for newer app releases deferred: {exc}")
    finally:
        _upstream_checking.clear()


def _running_apps() -> frozenset[str]:
    state = ControlState.runtime()
    return state.running_apps() if state else frozenset()


def _backup_changed_at() -> str:
    return str(records.get(*backup_service.SETTINGS).get("changed_at") or "")


def _backup_busy() -> bool:
    return bool(records.names(backup_service.HOLDS))


# Jobs that may run at once (see ``_together``).
SIDE_BY_SIDE = 3
# Apps whose update always runs alone: every chat app, and the backup service the others' backups use.
_ALONE_CAPABILITIES = frozenset({"chat", "backup_service"})


def _side_by_side(job: dict, registry: Registry) -> Service | None:
    """The app, when this job is an update that may run beside other updates."""
    if job.get("action") != "update" or job.get("kind") != "lifecycle":
        return None
    try:
        service = registry.get(str(job.get("service_id") or ""))
    except Exception:
        return None
    if service.stage != "optional" or set(service.manifest.capabilities) & _ALONE_CAPABILITIES:
        return None
    return service


def _related(one: Service, other: Service) -> bool:
    """Whether one app needs the other, or works with what the other offers."""
    if one.id in other.dependencies or other.id in one.dependencies:
        return True
    offers = set(one.manifest.capabilities), set(other.manifest.capabilities)
    wants = (
        {item.capability for item in one.manifest.integrates_with},
        {item.capability for item in other.manifest.integrates_with},
    )
    return bool(offers[0] & wants[1] or offers[1] & wants[0])


BACKUP_COPY = "backup_prepare"
_SWITCHES = frozenset({"start", "stop", "restart"})


def _changing(job: dict) -> set[str] | None:
    """The apps a job that copies for hours works on; None for every other job."""
    service_id, params = str(job.get("service_id") or ""), job_params(job)
    if service_id == imports.SERVICE_ID:
        files = imports.files_app()
        return {params["app"], *([files.id] if files else [])}
    if service_id == second_copy.SERVICE_ID:
        return set()
    if service_id == libraries.SERVICE_ID:
        return libraries.apps_of(params["library"])
    if service_id == machines.SERVICE_ID and job.get("action") == "move-app":
        return set(machine_jobs.moving(params))
    return None


def _needs(service: Service, registry: Registry) -> set[str]:
    """Every app this one needs, and what those need."""
    found: set[str] = set()
    waiting = list(service.dependencies)
    while waiting:
        app_id = waiting.pop()
        if app_id not in found and app_id in registry.catalog:
            found.add(app_id)
            waiting += registry.get(app_id).dependencies
    return found


def _apart(service: Service, others: set[str], registry: Registry) -> bool:
    """Whether ``service`` has nothing to do with any of ``others`` (project names; some are not apps)."""
    if others & {service.id, *_needs(service, registry)}:
        return False
    apps = [registry.get(app_id) for app_id in others if app_id in registry.catalog]
    return not any(service.id in _needs(app, registry) or _related(service, app) for app in apps)


def _beside_long(job: dict, other: dict, registry: Registry) -> bool:
    """Whether a start, stop, restart or backup copy may run beside ``other``."""
    service = registry.get(str(job.get("service_id") or ""))
    changing = _changing(other)
    if job.get("action") == BACKUP_COPY:
        if changing is None:
            return other.get("action") in _SWITCHES | {BACKUP_COPY}
        # The second copy reads the backups, so nothing may add to them meanwhile. An import adds to a
        # running app the way its people do, which backups allow for.
        if other.get("service_id") == second_copy.SERVICE_ID:
            return False
        return other.get("service_id") == imports.SERVICE_ID or service.id not in changing
    if service.stage != "optional" or set(service.manifest.capabilities) & _ALONE_CAPABILITIES:
        return False
    if changing is None:
        if other.get("action") == BACKUP_COPY:
            return True
        if other.get("action") not in _SWITCHES:
            return False
        changing = {str(other.get("service_id"))}
    return _apart(service, changing, registry)


def _together(job: dict, running: list[dict]) -> bool:
    """Whether ``job`` may start while ``running`` jobs run (see the module docstring), a few at once."""
    if not running or len(running) >= SIDE_BY_SIDE:
        return False
    from ctl.catalog.registry import load as load_registry

    try:
        registry = load_registry()
        if job.get("action") in _SWITCHES | {BACKUP_COPY}:
            return all(_beside_long(job, other, registry) for other in running)
    except Exception:  # unsure what it would touch: it waits its turn
        return False
    service = _side_by_side(job, registry)
    if service is None:
        return False
    for other in running:
        current = _side_by_side(other, registry)
        if current is None or current.id == service.id or _related(service, current):
            return False
    return True


def _updates_waiting(store: JobStore) -> bool:
    """An app update is waiting or running: upkeep that talks to apps waits until the last one."""
    return any(job.get("action") == "update" for job in store.active_jobs())


LEASE_SECONDS = 45  # JobStore's default lease
RENEW_SECONDS = 10


def _maintain_lease(
    store: JobStore,
    job: dict,
    worker_id: str,
    stop: threading.Event,
    lost: threading.Event,
    *,
    every: float = RENEW_SECONDS,
    clock=time.monotonic,
) -> None:
    """Renew the job's lease; set ``lost`` once another worker could have taken the job.

    A briefly locked database is retried: the lease still holds until it
    expires, so only an error lasting until then (less a renewal's margin)
    counts as lost. A renewal the store refuses means someone else owns the job.
    """
    renewed_at = clock()
    while not stop.wait(every):
        try:
            renewed = store.heartbeat(str(job["id"]), worker_id, step_id=str(job.get("step_id") or ""))
        except Exception:  # a locked or unreadable store: our lease may still hold
            if clock() - renewed_at < LEASE_SECONDS - 2 * every:
                continue
            renewed = False
        if not renewed:
            # Another worker may reclaim the job; stop this one at its next checkpoint.
            lost.set()
            return
        renewed_at = clock()


def _dispatch(store: JobStore, job: dict, worker_id: str) -> None:
    if job.get("service_id") == "core-suite":
        execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == self_update.SERVICE_ID:
        self_update.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == disk_cleanup.SERVICE_ID:
        disk_cleanup.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == backup_location.SERVICE_ID:
        backup_location.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == second_copy.SERVICE_ID:
        second_copy.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == storage.SERVICE_ID:
        storage.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == libraries.SERVICE_ID:
        libraries.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == imports.SERVICE_ID:
        imports.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == departures.SERVICE_ID:
        departures.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == local_models.SERVICE_ID:
        local_models.execute_claimed(store, job, worker_id, ROOT)
    elif job.get("service_id") == machines.SERVICE_ID:
        machine_jobs.execute_claimed(store, job, worker_id, ROOT)
    elif str(job.get("service_id") or "").startswith("mcp:"):
        execute_mcp_claimed(store, job, worker_id, ROOT)
    elif str(job.get("service_id") or "").startswith("provider:"):
        execute_provider_claimed(store, job, worker_id, ROOT)
    else:
        execute_service_claimed(store, job, worker_id, ROOT)


def resources(job: dict) -> tuple[str, ...]:
    """The lock keys a job holds while it runs: its app, connector, provider or the platform."""
    service_id = str(job.get("service_id") or "")
    if service_id in {self_update.SERVICE_ID, libraries.SERVICE_ID}:
        # A library move stops and starts several apps and rewrites their settings.
        return ("platform",)
    if service_id == machines.SERVICE_ID:
        return machine_jobs.resources(job)
    return (service_id if ":" in service_id else f"app:{service_id}",)


def run_job(store: JobStore, job: dict, worker_id: str) -> None:
    """Run one claimed job, stopping it cleanly if it is cancelled or its lease is lost."""
    job_id = str(job["id"])
    with job_guard.executing(store, job_id, worker_id) as execution:
        heartbeat_stop = threading.Event()
        heartbeat_thread = threading.Thread(
            target=_maintain_lease, args=(store, job, worker_id, heartbeat_stop, execution.lost), daemon=True
        )
        heartbeat_thread.start()
        try:
            with resource_locks.hold(*resources(job)):
                _dispatch(store, job, worker_id)
        except resource_locks.Busy as busy:
            store.transition(
                job_id,
                "failed",
                actor=worker_id,
                detail=f"Nothing was changed: {busy}. Try again once it has finished.",
                error_code="resource_busy",
            )
        except job_guard.JobInterrupted as interruption:
            if interruption.reason == job_guard.CANCELLED:
                store.acknowledge_cancel(job_id, worker_id)
                log.info(f"Mu3Lab job {job_id} stopped after cancellation.")
            else:
                log.warning(f"Mu3Lab job {job_id} stopped: this worker no longer holds its lease.")
        except Exception as exc:  # final containment for all future dispatchers
            log.exception(f"Mu3Lab job {job_id} failed in the worker")
            try:
                store.transition(
                    job_id,
                    "failed",
                    actor=worker_id,
                    detail=f"Worker stopped safely: {exc}",
                    error_code="worker_failure",
                )
            except (KeyError, ValueError, job_guard.JobInterrupted):
                pass
        finally:
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=2)
            signals.changed.set()


class Upkeep:
    """The regular work between jobs: what is due runs in turn, and one that fails never stops the others.

    At its usual pace while someone uses Mu3Lab (``signals.active``), and rarely while nobody does, so
    an idle Mu3Lab barely touches Authentik, Vaultwarden or Docker.
    """

    def __init__(self) -> None:
        self.last_run: dict[str, float] = {}
        # The worker starting counts as an event: after a boot, an update or a restart every
        # app's upkeep runs and then follows up.
        self.last_event = time.monotonic()
        self.seen: dict[str, object] = {}
        self.vault_sync_soon = 0.0
        self.vault_household_seen = 0.0  # the household change the last vault save already covered
        self.build_cache_due = False
        self.stopping: Callable[[], bool] = lambda: False

    def due(self, task: str, fast: float, slow: float) -> bool:
        now = time.monotonic()
        if task in self.last_run and now - self.last_run[task] < signals.every(fast, slow):
            return False
        self.last_run[task] = now
        return True

    def event_due(self, task: str, *, busy: bool = False) -> bool:
        """Upkeep that talks to apps: after an event, during its follow-up, while ``busy``, or hourly."""
        now = time.monotonic()
        last = self.last_run.get(task)
        following_up = busy or now - self.last_event < EVENT_FOLLOW_UP_SECONDS
        if (
            last is None
            or last < self.last_event
            or (following_up and now - last >= EVENT_RETRY_SECONDS)
            or now - last >= SAFETY_PASS_SECONDS
        ):
            self.last_run[task] = now
            return True
        return False

    def notice_events(self) -> None:
        """Record an event when an app started or stopped, or the household or backup settings changed."""
        try:
            now_seen = {
                "running": _running_apps(),
                "household": signals.household_changed_at(),
                "backup": _backup_changed_at(),
            }
        except Exception as exc:  # unreadable for a moment: treat it as a change, to be safe
            log.warning(f"Mu3Lab could not read app states for upkeep: {exc}")
            self.last_event = time.monotonic()
            return
        if self.seen and now_seen != self.seen:
            self.last_event = time.monotonic()
        self.seen.update(now_seen)

    def after_job(self, store: JobStore, job: dict) -> None:
        """What follows every job, once it ended."""
        # Installs, removals, updates, starts, stops and settings changes are the events
        # app upkeep follows (see EVENT_FOLLOW_UP_SECONDS).
        self.last_event = time.monotonic()
        # Once nothing else runs, clear what its builds left (see ctl/drives/disk_cleanup.py).
        self.build_cache_due = self.build_cache_due or disk_cleanup.builds(job)
        if resource_usage.touches_disk(job):
            resource_usage.disk_stale.set()
        # A finished install may have created logins; save them within a minute.
        self.vault_sync_soon = self.vault_sync_soon or time.monotonic() + 30
        try:
            from ctl.tasks.install_batches import InstallBatchStore

            batches = InstallBatchStore.runtime()
            if batches:
                batches.advance_for_job(str(job["id"]), store)
            workflow_secrets.cleanup()
        except Exception as exc:  # batch recovery will reconcile on next API/worker pass
            log.warning(f"Mu3Lab post-job reconciliation deferred safely: {exc}")

    def idle_seconds(self) -> float:
        """How long the worker may sleep with nothing to do."""
        if not self.vault_sync_soon:
            return IDLE_SECONDS
        return min(IDLE_SECONDS, max(0.0, self.vault_sync_soon - time.monotonic()))

    @staticmethod
    def attempt(what: str, work: Callable[[], object]) -> None:
        """Do one piece of upkeep; whatever goes wrong is logged and it waits for its next turn."""
        try:
            work()
        except Exception as exc:
            log.warning(f"Mu3Lab put off {what}: {exc}")

    def run(self, store: JobStore) -> None:
        """Every piece that is due now, in this order."""
        self.notice_events()
        try:
            # Updates still waiting: the upkeep that talks to apps runs once, after the last one.
            settled = not _updates_waiting(store)
        except Exception:
            settled = True
        for what, work, talks_to_apps in (
            ("app maintenance", self._apps, True),
            ("saving logins to the vault", self._vault, True),
            ("backup upkeep", self._backups, True),
            ("looking for newer app releases", self._releases, False),
            ("history clean-up", self._history, False),
            ("shared folders upkeep", self._storage, True),
            ("alerts upkeep", self._alerts, True),
            ("automations", self._automations, True),
            ("bringing people back", self._departures, True),
            ("connector upkeep", self._connectors, True),
            ("chat assistants upkeep", self._chat, True),
            ("the install list", self._batches, False),
            ("build cache clean-up", self._build_cache, True),
        ):
            if self.stopping():
                return
            if settled or not talks_to_apps:
                self.attempt(what, partial(work, store))

    def end_sharing(self) -> None:
        """People outside the household whose sharing time is up (ctl/sharing/outside_sharing.py).

        It reads Mu3Lab's own list; Tailscale and Nextcloud are called only for someone due.
        """
        if self.due("outside-sharing", 3600, 3600):
            from ctl.sharing import outside_sharing

            self.attempt("ending outside sharing", lambda: outside_sharing.expire(log.info))

    def _apps(self, store: JobStore) -> None:
        rules, app_upkeep = self.due("rules", 60, 900), self.event_due("app-upkeep")
        if rules or app_upkeep:
            run_periodic(store, ROOT, log.info, rules=rules, app_upkeep=app_upkeep, stopping=self.stopping)

    def _vault(self, _store: JobStore) -> None:
        # Logins are saved after each job, when the household changes, and while someone's logins
        # wait for their vault account; otherwise an hourly pass catches anything changed elsewhere.
        from ctl.household import vault_sync

        household_at = signals.household_changed_at()
        if (
            (self.vault_sync_soon and time.monotonic() >= self.vault_sync_soon)
            or household_at > self.vault_household_seen
            or self.due("vault", 300 if vault_sync.someone_waiting() else 3600, 3600)
        ):
            self.vault_sync_soon = 0.0
            self.vault_household_seen = household_at
            self.last_run["vault"] = time.monotonic()
            vault_sync.run(log.info, upkeep=True)

    def _backups(self, store: JobStore) -> None:
        try:
            busy = _backup_busy()
        except Exception:
            busy = True  # unsure: keep the backup upkeep each minute
        if not self.event_due("backup", busy=busy):
            return
        # Kopia's server runs the schedule; keep its folders, actions and policy in step.
        self.attempt("backup service upkeep", lambda: backup_service.reconcile(store, ROOT, log.info))
        self.attempt("the copy of the backups", lambda: self._second_copy(store))
        # After a rebuild on a new computer: start the apps that were running before.
        self.attempt("starting the restored apps", lambda: rebuild.resume(store, ROOT, log.info))

    @staticmethod
    def _second_copy(store: JobStore) -> None:
        """Once backups finished: copy them to the other machine chosen for it (Settings > Backups)."""
        if not second_copy.due():
            return
        try:
            store.create(
                kind="lifecycle",
                service_id=second_copy.SERVICE_ID,
                action=second_copy.ACTION,
                actor="mu3lab-backups",
                detail="Copying the backups to another machine.",
            )
        except JobConflict:
            pass  # a copy is already queued or running

    def _releases(self, _store: JobStore) -> None:
        # Newer releases from each installed app's makers, about once a day per app
        # (ctl/lifecycle/upstream.py). Read-only: it only decides what the Update button
        # offers. It reads GitHub and the registries, so it runs beside the job loop.
        if self.due("upstream-releases", 3600, 3600) and not _upstream_checking.is_set():
            _upstream_checking.set()
            threading.Thread(target=_check_upstream, name="upstream-releases", daemon=True).start()

    def _history(self, store: JobStore) -> None:
        if self.due("history", 24 * 3600, 24 * 3600):
            from ctl.tasks import history

            removed = history.prune(store.database)
            if any(removed.values()):
                log.info(f"Mu3Lab removed old history: {removed}")

    def _storage(self, store: JobStore) -> None:
        # Shared folders (ctl/drives/storage.py): drives that came or went, people new to Nextcloud,
        # files Kopia wrote since, and Nextcloud's folders after it (re)started.
        if not store.active_jobs() and self.event_due("storage"):
            storage.reconcile(ROOT, log.info, store=store)

    def _alerts(self, _store: JobStore) -> None:
        # Backups, free space, updates and the Tailscale key (ctl/alerts/checks.py): Mu3Lab's own
        # records, the drives and ``tailscale status``; Mu3Lab's own release is asked once a day.
        if self.event_due("alerts"):
            alert_checks.server()

    def _automations(self, _store: JobStore) -> None:
        # ctl/automations/engine.py: what is new in people's apps, after app events or hourly;
        # a time-of-day one (the morning brief) is looked for once a minute.
        if self.event_due("automations") or automation_engine.daily_due():
            automation_engine.run_due(log.info)

    def _departures(self, _store: JobStore) -> None:
        # Someone brought back from an export: each app's part goes back once their account there exists.
        if self.event_due("departures"):
            departures.upkeep(log.info)

    def _connectors(self, _store: JobStore) -> None:
        if self.event_due("mcp"):
            from ctl.chat.mcp_ops import reconcile_lifecycle

            reconcile_lifecycle(ROOT, log.info)

    def _chat(self, _store: JobStore) -> None:
        # App updates hold their chat syncs back (``chat_ops.deferred_sync``): one sync after the last.
        if chat_ops.sync_pending() or self.due("chat", 300, 3600):
            sync_agents(log.info)

    @staticmethod
    def _batches(store: JobStore) -> None:
        from ctl.tasks.install_batches import InstallBatchStore

        if batches := InstallBatchStore.runtime():
            batches.reconcile(store)

    def _build_cache(self, store: JobStore) -> None:
        from ctl.tasks.install_batches import InstallBatchStore

        if self.build_cache_due and not disk_cleanup.busy(store, InstallBatchStore.runtime()):
            self.build_cache_due = False
            if disk_cleanup.clear_build_cache(log.info):
                resource_usage.disk_stale.set()


def run() -> int:
    logs.configure()
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    stopping = False
    # Upkeep asks who the household is from many places at once; one reading answers them all.
    people.reuse_readings()
    waiting_for_runtime_reported = False
    upkeep = Upkeep()
    wakeup = signals.waiter()

    def stop(_signum, _frame) -> None:
        nonlocal stopping
        stopping = True
        signals.nudge()  # ends the idle sleep; a socket message is safe to send from a signal handler

    upkeep.stopping = lambda: stopping
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    downloads_stopping = threading.Event()
    status_thread: threading.Thread | None = None
    # Jobs that others may run beside, on their own threads (see ``_together``).
    running: dict[str, tuple[threading.Thread, dict]] = {}

    def beside(store: JobStore, job: dict) -> None:
        def body() -> None:
            try:
                run_job(store, job, worker_id)
            finally:
                signals.wake()  # the main loop reaps it and may start the next one

        thread = threading.Thread(target=body, name=f"mu3lab-job-{str(job['id'])[:8]}", daemon=True)
        running[str(job["id"])] = (thread, job)
        thread.start()

    lock = resource_locks.WorkerLock()
    waiting_for_lock_reported = False
    processes: JobProcesses | None = None
    leftovers_reported: list[str] = []
    settled = False
    survivors_since = 0.0
    while not stopping:
        # The unit can be installed before the privileged runtime-layout step
        # finishes.  That is an expected bootstrap state, not a crash: wait
        # quietly for the directory rather than creating a systemd restart
        # loop and falsely making the dashboard-service step look broken.
        store = JobStore.runtime()
        if store is None:
            if not waiting_for_runtime_reported:
                log.info("Mu3Lab worker is waiting for the runtime layout")
                waiting_for_runtime_reported = True
            time.sleep(POLL_SECONDS)
            continue
        waiting_for_runtime_reported = False
        if not lock.held:
            if not lock.try_acquire():
                if not waiting_for_lock_reported:
                    log.info("Another Mu3Lab worker is running; this one waits until it stops.")
                    waiting_for_lock_reported = True
                time.sleep(POLL_SECONDS)
                continue
            # Background work starts only once this is the one executing worker.
            from ctl.engine import download_manager

            processes = JobProcesses(store.database)
            processes.install()
            # Here rather than at the top of run(): on a fresh install the state folder only exists now.
            try:
                machine_registry.ensure_home(tailnet_ip=tailnet_ip(), dns_name=tailnet_dns_name())
            except (sqlite3.Error, OSError, ValueError, LookupError) as exc:
                log.warning(f"Mu3Lab could not record this computer as its home machine yet: {exc}")
            # Reading status, downloading images and revoking access never change a running app,
            # so they start at once. App images download in the background, several at once,
            # while setup jobs run one at a time below.
            signals.listen()
            download_manager.start(log.info, downloads_stopping)
            # After each full status check, apps that stopped by themselves become alerts.
            status_thread = reconciler.start(downloads_stopping, after_full=alert_checks.apps)
            machine_upkeep.start(downloads_stopping)
            resource_usage.start(downloads_stopping, ROOT, log.info)
            sign_in.start(downloads_stopping, log.info)
            access.start(downloads_stopping, log.info)
        from ctl.backup import backups

        assert processes is not None
        leftovers = processes.settle(log.info)
        if not settled:
            # Only at start: a one-off backup container of the previous worker may still be reading
            # an app's data. Later ones are this worker's own. Like the backups' own survivor check,
            # it gets a bounded wait, then is stopped (Kopia exits cleanly on SIGTERM).
            survivors = backups._running_backups()
            survivors_since = (survivors_since or time.monotonic()) if survivors else 0.0
            if survivors and time.monotonic() - survivors_since > backups.SURVIVOR_WAIT_SECONDS:
                for name in survivors:
                    log.info(f"Stopping backup container {name[:12]} left running by an earlier worker.")
                    backups._stop_container(name, log.info)
                survivors = backups._running_backups()
            leftovers += [f"backup container {name[:12]}" for name in survivors]
        if leftovers:
            # Never start, restart or reconfigure anything while an earlier worker's command may
            # still be changing things: no maintenance below, and no new jobs.
            if leftovers != leftovers_reported:
                log.info(f"Mu3Lab waits for an earlier worker's command to finish: {', '.join(leftovers)}")
                leftovers_reported = leftovers
            time.sleep(POLL_SECONDS)
            continue
        leftovers_reported = []
        if not settled:
            settled = True
            backups.start_verification(downloads_stopping, log.info)
        for job_id, (thread, done) in list(running.items()):
            if not thread.is_alive():
                thread.join()
                del running[job_id]
                upkeep.after_job(store, done)
        # Before the jobs below, so hours of copying never keep someone's access open.
        upkeep.end_sharing()
        if running:
            # Only a job that has nothing to do with these may start now.
            others = [job for _thread, job in running.values()]

            def accept(row: dict, others: list[dict] = others) -> bool:
                return _together(row, others)

            try:
                job = store.claim(worker_id, accept=accept, overtake=lambda row: row.get("action") == BACKUP_COPY)
            except Exception as exc:  # a locked store: try again shortly
                log.warning(f"Mu3Lab could not look for the next job yet: {exc}")
                job = None
            if job is not None:
                beside(store, job)
                continue
            wakeup.wait(POLL_SECONDS)
            wakeup.clear()
            continue
        upkeep.run(store)
        try:
            job = store.claim(worker_id)
        except Exception as exc:  # a locked store: try again shortly
            log.warning(f"Mu3Lab could not look for the next job yet: {exc}")
            time.sleep(POLL_SECONDS)
            continue
        if job is None:
            wakeup.wait(upkeep.idle_seconds())
            wakeup.clear()
            continue
        try:
            from ctl.catalog.registry import load as load_registry

            alongside = _side_by_side(job, load_registry()) is not None or _changing(job) is not None
        except Exception:
            alongside = False
        if alongside:
            # Jobs after it that have nothing to do with it may start beside it.
            beside(store, job)
            continue
        try:
            run_job(store, job, worker_id)
        finally:
            upkeep.after_job(store, job)
    # Updates already under way finish first: stopping one half-way is worse than waiting.
    for thread, _job in running.values():
        thread.join()
    downloads_stopping.set()
    signals.wake()
    if status_thread is not None:
        status_thread.join(timeout=2)
    lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
