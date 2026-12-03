"""Background image downloads for install batches and for the app updates someone asked for.

Runs inside the worker next to the job loop. Each running batch downloads up
to its ``parallel_downloads`` apps at once, in the owner's order; when an
app's images are present it becomes ready and the batch sets it up (one setup
at a time, through the ordinary job queue). Pausing stops a download but
keeps its finished ranges, so resuming continues where it left off.

Queued app updates download here too, a few at once, before their turn
(``ctl.engine.update_downloads``); nothing is downloaded for an update nobody asked for.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from ctl.catalog.registry import ROOT, RegistryError
from ctl.catalog.registry import load as load_registry
from ctl.engine import image_fetch, update_downloads
from ctl.engine.image_downloads import ImageDownloadStore
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.status import signals
from ctl.tasks.install_batches import InstallBatchStore
from ctl.tasks.jobs import JobStore

Log = Callable[[str], None]
TICK_SECONDS = 30.0  # the longest sleep: a queued, paused or finished download wakes the manager at once
SIZES_EVERY = 600.0  # while someone uses Mu3Lab
SIZES_EVERY_IDLE = 6 * 3600.0


def declared_images(compose_file: Path) -> list[str]:
    """Registry images a curated Compose file names literally.

    Locally built services and images chosen through variables are left to
    the setup step, which resolves the full runtime project first.
    """
    definition = yaml.safe_load(compose_file.read_text(encoding="utf-8")) or {}
    images = []
    for service in (definition.get("services") or {}).values():
        if not isinstance(service, dict) or service.get("build"):
            continue
        image = str(service.get("image") or "")
        if image and "$" not in image:
            images.append(image)
    return list(dict.fromkeys(images))


def service_images(service_id: str) -> list[str]:
    try:
        return declared_images(load_registry().get(service_id).compose_path(ROOT) / "docker-compose.yml")
    except (RegistryError, OSError, yaml.YAMLError):
        return []


def update_images(service_id: str) -> tuple[str, ...]:
    """The images an app's approved release runs: what its update downloads."""
    from ctl.lifecycle.update import target_images

    return target_images(load_registry().get(service_id), ROOT)


def progress_key(batch_id: str, ordinal: int) -> str:
    return f"prefetch:{batch_id}:{ordinal}"


class DownloadManager:
    def __init__(
        self,
        batches: InstallBatchStore,
        jobs: JobStore,
        downloads: ImageDownloadStore | None,
        cache: Path,
        log: Log,
        *,
        images_for: Callable[[str], list[str]] = service_images,
        fetch: Callable[..., Any] = image_fetch.fetch_images,
    ) -> None:
        self.batches = batches
        self.jobs = jobs
        self.downloads = downloads
        self.cache = cache
        self.log = log
        self.images_for = images_for
        self.fetch = fetch
        self.active: dict[tuple[str, int], tuple[threading.Thread, threading.Event]] = {}
        # Set when downloads change what this server holds, so sizes are re-measured.
        self.sizes_stale = threading.Event()
        self.sizes_stale.set()
        self.wakeup = signals.waiter()

    @classmethod
    def runtime(cls, log: Log) -> DownloadManager | None:
        batches, jobs = InstallBatchStore.runtime(), JobStore.runtime()
        if batches is None or jobs is None:
            return None
        return cls(batches, jobs, ImageDownloadStore.runtime(), RuntimePaths().runtime / "image-cache", log)

    def tick(self) -> None:
        try:
            update_downloads.tick(self.jobs, update_images, self.log)
        except Exception as exc:  # each update downloads its own images when its turn comes
            self.log(f"Mu3Lab update downloads deferred: {exc}")
        queue = self.batches.download_queue()
        wanted = {(str(item["batch_id"]), int(item["ordinal"])): item for item in queue}
        for key, (thread, stop) in list(self.active.items()):
            if not thread.is_alive():
                del self.active[key]
            elif key not in wanted or wanted[key]["download_state"] == "paused":
                stop.set()
        running: dict[str, int] = {}
        for batch_id, _ordinal in self.active:
            running[batch_id] = running.get(batch_id, 0) + 1
        for key, item in wanted.items():
            batch_id = key[0]
            if key in self.active or item["download_state"] == "paused":
                continue
            if running.get(batch_id, 0) >= int(item["parallel_downloads"]):
                continue
            stop = threading.Event()
            thread = threading.Thread(target=self._download_then_wake, args=(item, stop), daemon=True)
            self.active[key] = (thread, stop)
            running[batch_id] = running.get(batch_id, 0) + 1
            thread.start()

    def _download_then_wake(self, item: dict[str, Any], stop: threading.Event) -> None:
        try:
            self._download(item, stop)
        finally:
            self.wakeup.set()  # its place in the queue is free for the next download

    def _download(self, item: dict[str, Any], stop: threading.Event) -> None:
        batch_id, ordinal, service_id = str(item["batch_id"]), int(item["ordinal"]), str(item["service_id"])
        workdir = self.cache / f"{batch_id}-{ordinal}"
        self.batches.set_download_state(batch_id, ordinal, "downloading")

        def report(snapshot: dict[str, Any]) -> None:
            if self.downloads:
                self.downloads.update(service_id, progress_key(batch_id, ordinal), snapshot)

        def log(line: str) -> None:
            self.log(f"[{service_id}] {line}")

        try:
            context = self._context(item, service_id)
            self.fetch(self.images_for(service_id), workdir, log, report=report, stop=stop, context=context)
            self.batches.set_download_state(batch_id, ordinal, "ready")
        except image_fetch.Paused:
            if self.batches.download_state(batch_id, ordinal) != "paused":
                shutil.rmtree(workdir, ignore_errors=True)  # cancelled: nothing to resume
            return
        except Exception as exc:  # the setup step retries with Docker's own pull
            log(f"Download will be retried during setup: {exc}")
            self.batches.set_download_state(batch_id, ordinal, "ready", error=str(exc))
        shutil.rmtree(workdir, ignore_errors=True)
        self.sizes_stale.set()
        self.batches.continue_batch(batch_id, self.jobs)

    @staticmethod
    def _context(item: dict[str, Any], service_id: str) -> str | None:
        """The Docker context to download into: the machine the batch chose for the app, else the app's own.

        The app has no placement yet while it waits for its turn, so the batch's choice decides.
        """
        if item.get("machine"):
            return registry.get(str(item["machine"])).context
        return actions.project_context(RuntimePaths().projects / service_id)

    def measure_sizes(self) -> None:
        """Re-measure app sizes for the Apps page (network only; never blocks downloads)."""
        from ctl.engine import app_sizes

        store = app_sizes.AppSizeStore(self.batches.database)
        try:
            registry = load_registry()
            services = {
                service.id: self.images_for(service.id) for service in registry.services if service.stage == "optional"
            }
            app_sizes.refresh(services, store, self.cache / "sizes", self.log)
        except Exception as exc:  # sizes are informational; try again later
            self.log(f"Mu3Lab app size check deferred: {exc}")

    def run(self, stopping: threading.Event) -> None:
        sizes: threading.Thread | None = None
        last_sizes: float | None = None
        while not stopping.is_set():
            try:
                self.tick()
            except Exception as exc:  # keep the manager alive; the next tick retries
                self.log(f"Mu3Lab download manager deferred: {exc}")
            idle = sizes is None or not sizes.is_alive()
            every = signals.every(SIZES_EVERY, SIZES_EVERY_IDLE)
            if idle and (self.sizes_stale.is_set() or last_sizes is None or time.monotonic() - last_sizes >= every):
                self.sizes_stale.clear()
                last_sizes = time.monotonic()
                sizes = threading.Thread(target=self.measure_sizes, name="mu3lab-sizes", daemon=True)
                sizes.start()
            if stopping.is_set():
                break
            self.wakeup.wait(TICK_SECONDS)
            self.wakeup.clear()
        for _thread, stop in self.active.values():
            stop.set()


def start(log: Log, stopping: threading.Event) -> threading.Thread | None:
    """Start the manager once the runtime exists; returns its thread."""

    def loop() -> None:
        manager = None
        while manager is None and not stopping.is_set():
            manager = DownloadManager.runtime(log)
            if manager is None:
                time.sleep(2)
        if manager:
            manager.run(stopping)

    thread = threading.Thread(target=loop, name="mu3lab-downloads", daemon=True)
    thread.start()
    return thread
