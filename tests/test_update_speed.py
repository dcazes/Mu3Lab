"""Faster app updates: side by side when unrelated, downloads before their turn, and cancellable."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl import worker
from ctl.catalog.registry import load as load_registry
from ctl.engine import image_fetch, update_downloads
from ctl.host import job_guard
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import builds, update
from ctl.tasks.jobs import JobStore


def _job(service_id: str, action: str = "update") -> dict:
    return {"id": f"job-{service_id}", "kind": "lifecycle", "service_id": service_id, "action": action}


class SideBySideTests(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()

    def together(self, candidate: dict, running: list[dict]) -> bool:
        with patch("ctl.catalog.registry.load", return_value=self.registry):
            return worker._together(candidate, running)

    def test_unrelated_catalog_apps_update_side_by_side(self):
        self.assertTrue(self.together(_job("mealie"), [_job("wallos")]))
        self.assertTrue(self.together(_job("outline"), [_job("wallos"), _job("mealie")]))

    def test_no_more_than_three_at_once(self):
        running = [_job("wallos"), _job("mealie"), _job("outline")]
        self.assertFalse(self.together(_job("homebox"), running))

    def test_apps_that_work_together_take_turns(self):
        # Sonarr needs qBittorrent; Seerr works with Jellyfin's videos.
        self.assertFalse(self.together(_job("sonarr"), [_job("qbittorrent")]))
        self.assertFalse(self.together(_job("seerr"), [_job("jellyfin")]))

    def test_core_chat_and_backup_apps_update_alone(self):
        for alone in ("litellm", "librechat", "kopia-ui"):
            with self.subTest(alone):
                self.assertFalse(self.together(_job(alone), [_job("wallos")]))
                self.assertFalse(self.together(_job("wallos"), [_job(alone)]))

    def test_anything_but_an_update_waits_for_the_running_ones(self):
        self.assertFalse(self.together(_job("mealie", "restart"), [_job("wallos")]))
        self.assertFalse(self.together(_job("mealie"), [_job("wallos", "install")]))


class BesideLongCopiesTests(unittest.TestCase):
    """Hours of copying never hold up a backup, or a tap on an app that has nothing to do with it."""

    def setUp(self):
        self.registry = load_registry()
        self.photos = _job("system:imports", "import") | {"params_json": '{"app": "immich"}'}
        self.moving = _job("system:machines", "move-app") | {"params_json": '{"app": "qbittorrent"}'}
        self.library = _job("system:libraries", "move") | {"params_json": '{"library": "movies"}'}
        self.copying = _job("system:backup-copy", "copy") | {"service_id": worker.second_copy.SERVICE_ID}

    def together(self, candidate: dict, *running: dict) -> bool:
        with (
            patch("ctl.catalog.registry.load", return_value=self.registry),
            patch.object(worker.libraries, "apps_of", return_value={"jellyfin", "radarr", "mu3lab-link-x"}),
        ):
            return worker._together(candidate, list(running))

    def test_unrelated_apps_start_and_stop_beside_a_long_copy(self):
        for long in (self.photos, self.moving, self.library, self.copying):
            for action in ("start", "stop", "restart"):
                with self.subTest(long["service_id"], action=action):
                    self.assertTrue(self.together(_job("wallos", action), long))
        self.assertTrue(self.together(_job("mealie", "start"), self.photos, _job("wallos", "stop")))

    def test_apps_the_copy_works_on_wait_and_so_do_apps_that_need_them(self):
        self.assertFalse(self.together(_job("immich", "stop"), self.photos))
        self.assertFalse(self.together(_job("nextcloud", "restart"), self.photos))  # the export is read from it
        self.assertFalse(self.together(_job("jellyfin", "start"), self.library))
        self.assertFalse(self.together(_job("seerr", "start"), self.library))  # works with Jellyfin
        self.assertFalse(self.together(_job("sonarr", "start"), self.moving))  # would start qBittorrent

    def test_a_backup_is_prepared_beside_everything_but_a_change_to_its_app(self):
        for app in ("wallos", "immich", "nextcloud", "librechat"):
            self.assertTrue(self.together(_job(app, "backup_prepare"), self.photos), app)
        self.assertTrue(self.together(_job("wallos", "backup_prepare"), self.library))
        self.assertFalse(self.together(_job("jellyfin", "backup_prepare"), self.library))
        self.assertFalse(self.together(_job("qbittorrent", "backup_prepare"), self.moving))
        # The second copy must not read backups that are being added to.
        self.assertFalse(self.together(_job("wallos", "backup_prepare"), self.copying))

    def test_anything_bigger_still_waits(self):
        for action in ("install", "update", "uninstall", "restore"):
            self.assertFalse(self.together(_job("wallos", action), self.photos), action)
        self.assertFalse(self.together(_job("litellm", "restart"), self.photos))
        self.assertFalse(self.together(self.library, self.photos))
        self.assertFalse(self.together(_job("wallos", "backup_prepare"), _job("mealie", "restore")))
        unknown = self.photos | {"params_json": "{}"}
        self.assertFalse(self.together(_job("wallos", "stop"), unknown))


class ClaimOrderTests(unittest.TestCase):
    def test_only_a_job_allowed_to_overtake_passes_the_ones_before_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            for app, action in (("mealie", "install"), ("outline", "stop"), ("wallos", "backup_prepare")):
                store.create(kind="lifecycle", service_id=app, action=action, actor="owner")
            claimed = store.claim(
                "worker",
                accept=lambda row: row["action"] != "install",
                overtake=lambda row: row["action"] == "backup_prepare",
            )
        self.assertEqual(claimed["service_id"], "wallos")

    def test_a_job_that_may_not_run_beside_others_holds_the_ones_behind_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            first = store.create(kind="lifecycle", service_id="mealie", action="restart", actor="owner")
            store.create(kind="lifecycle", service_id="wallos", action="update", actor="owner")
            self.assertIsNone(store.claim("worker", accept=lambda row: row["action"] == "update"))
            claimed = store.claim("worker")
        self.assertEqual(claimed["id"], first["id"])


class CancelTests(unittest.TestCase):
    def store(self, tmp: str) -> JobStore:
        return JobStore(Path(tmp) / "db.sqlite3")

    def test_waiting_and_downloading_updates_can_be_cancelled_but_switching_ones_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            job = store.create(kind="lifecycle", service_id="mealie", action="update", actor="owner")
            self.assertTrue(update.cancellable(store, store.get(job["id"])))
            store.claim("worker")
            self.assertTrue(update.cancellable(store, store.get(job["id"])))
            store.append_event(job["id"], "stage", "download_images: Downloading Mealie v3.")
            self.assertTrue(update.cancellable(store, store.get(job["id"])))
            store.append_event(job["id"], "stage", "backup: Stopping Mealie and saving a backup.")
            self.assertFalse(update.cancellable(store, store.get(job["id"])))


class UpdateDownloadTests(unittest.TestCase):
    def setUp(self):
        update_downloads._downloads.clear()
        self.started: list[str] = []
        self.release = threading.Event()

        def fetch(service_id, _job_id, _images, _log, stop):
            self.started.append(service_id)
            while not self.release.wait(0.01):
                if stop.is_set():
                    raise image_fetch.Paused()

        patcher = patch.object(update_downloads, "fetch", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.release.set)
        self.addCleanup(update_downloads._downloads.clear)

    def queue(self, store: JobStore, *apps: str) -> list[dict]:
        return [store.create(kind="lifecycle", service_id=app, action="update", actor="owner") for app in apps]

    def settle(self) -> None:
        for _ in range(200):
            if len(self.started) >= min(len(update_downloads._downloads), update_downloads.AT_ONCE):
                return
            threading.Event().wait(0.01)

    def test_queued_updates_download_a_few_at_once_and_only_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            update_downloads.tick(store, lambda _id: ("image@sha256:x",), lambda _line: None)
            self.assertEqual(self.started, [])  # nothing asked for, nothing downloaded
            self.queue(store, "wallos", "mealie", "outline", "homebox")
            update_downloads.tick(store, lambda _id: ("image@sha256:x",), lambda _line: None)
            self.settle()
            self.assertEqual(sorted(self.started), ["mealie", "outline", "wallos"])

    def test_cancelling_a_waiting_update_stops_its_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            (job,) = self.queue(store, "wallos")
            update_downloads.tick(store, lambda _id: ("image@sha256:x",), lambda _line: None)
            self.settle()
            download = update_downloads._downloads[job["id"]]
            store.cancel(job["id"], actor="owner")
            update_downloads.tick(store, lambda _id: ("image@sha256:x",), lambda _line: None)
            self.assertTrue(download.done.wait(2))
            self.assertEqual(download.error, "stopped")

    def test_the_update_waits_for_its_own_download_instead_of_starting_another(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            (job,) = self.queue(store, "wallos")
            update_downloads.tick(store, lambda _id: ("image@sha256:x",), lambda _line: None)
            self.settle()
            self.release.set()
            update_downloads.ensure("wallos", job["id"], ("image@sha256:x",), lambda _line: None)
        self.assertEqual(self.started, ["wallos"])
        self.assertNotIn(job["id"], update_downloads._downloads)

    def test_a_cancelled_update_stops_waiting_and_its_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "db.sqlite3")
            (job,) = self.queue(store, "wallos")
            claimed = store.claim("worker")
            store.cancel(claimed["id"], actor="owner")
            with job_guard.executing(store, job["id"], "worker"), self.assertRaises(job_guard.JobInterrupted):
                update_downloads.ensure("wallos", job["id"], ("image@sha256:x",), lambda _line: None)
            download = update_downloads._downloads[job["id"]]
            self.assertTrue(download.done.wait(2))
            self.assertEqual(download.error, "stopped")


class BuildTests(unittest.TestCase):
    def test_own_images_are_rebuilt_only_when_their_files_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp) / "root")
            project = Path(tmp) / "project"
            (project / "agent").mkdir(parents=True)
            (project / "docker-compose.yml").write_text(
                "services:\n  agent:\n    build: ./agent\n  db:\n    image: x\n"
            )
            (project / "agent" / "Dockerfile").write_text("FROM scratch\n")
            self.assertTrue(builds.needed("livekit", project, paths))  # never built here: build
            builds.remember("livekit", project, paths)
            self.assertFalse(builds.needed("livekit", project, paths))
            (project / "agent" / "main.py").write_text("print('new')\n")
            self.assertTrue(builds.needed("livekit", project, paths))
            builds.forget("livekit", paths)
            self.assertTrue(builds.needed("livekit", project, paths))

    def test_an_app_that_builds_nothing_never_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "docker-compose.yml").write_text("services:\n  app:\n    image: x\n")
            self.assertFalse(builds.needed("mealie", project, RuntimePaths(Path(tmp) / "root")))


if __name__ == "__main__":
    unittest.main()
