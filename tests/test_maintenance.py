"""Restores and updates either finish or put the app back as it was; nothing continues after a crash.

The data folders are real folders under a temporary data root, so every
rename a restore or an undo makes is checked on disk. Kopia, Docker and the
app's own start are replaced by fakes.
"""

from __future__ import annotations

import dataclasses
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from typing import ClassVar
from unittest.mock import ANY, patch

import yaml
from fastapi.testclient import TestClient

from ctl.api import create_app
from ctl.backup import database_dumps
from ctl.backup.backups import BackupError
from ctl.catalog.registry import load
from ctl.host import job_guard
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_releases, in_progress, maintenance, restore, update
from ctl.lifecycle.app_releases import Release
from ctl.manifest.models import BackupSpec
from ctl.store import records
from ctl.tasks.jobs import JobStore, job_params

ROOT = Path(__file__).resolve().parents[1]
OLD = Release("v3.22.0", {"mealie": "ghcr.io/mealie-recipes/mealie:v3.22.0@sha256:old"})
NEW = Release("v3.23.0", {"mealie": "ghcr.io/mealie-recipes/mealie:v3.23.0@sha256:new"})
BACKUP = "a" * 64
PRE_UPDATE = "c" * 64


class _Workflow(unittest.TestCase):
    """Mealie installed at OLD, with one data folder holding "live", on a checkout that approves NEW."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.paths = RuntimePaths(base / "runtime")
        self.root = base / "checkout"
        definition = self.root / "apps" / "mealie"
        definition.mkdir(parents=True)
        compose = {"services": {name: {"image": image} for name, image in NEW.images.items()}}
        (definition / "docker-compose.yml").write_text(yaml.safe_dump(compose), encoding="utf-8")
        self.service = dataclasses.replace(
            load().get("mealie"), update={"repository": "mealie-recipes/mealie", "approved_version": NEW.version}
        )
        self.project = self.paths.projects / "mealie"
        self.project.mkdir(parents=True)
        (self.project / "docker-compose.yml").write_text("services: {old: {}}\n", encoding="utf-8")
        self.live = self.paths.data / "mealie"
        self.live.mkdir(parents=True)
        (self.live / "data.txt").write_text("live", encoding="utf-8")
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.paths.runtime / "jobs.sqlite3")
        self.events: list[str] = []
        self.starts: list[tuple[bool, str]] = []
        self.builds: list[bool] = []
        self.listing: list[dict] = []
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.temp.cleanup)
        for module in ("ctl.lifecycle.app_releases", "ctl.lifecycle.deployments", "ctl.catalog.app_settings"):
            self.stack.enter_context(patch(f"{module}.RuntimePaths", return_value=self.paths))
        for module in (restore, update, in_progress):
            self.stack.enter_context(patch.object(module, "RuntimePaths", return_value=self.paths))
        app_releases.write("mealie", OLD)
        self.stack.enter_context(patch("ctl.engine.service_ops.project_path", return_value=self.project))
        for module in (restore, update):
            self.stack.enter_context(patch.object(module, "data_directories", return_value=[self.live]))
        self.download = self.stack.enter_context(patch.object(app_releases, "download"))
        self.update_download = self.stack.enter_context(patch("ctl.engine.update_downloads.ensure"))
        # What works before an update (sign-in, chat connections, widgets); none here unless a test says so.
        self.working = self.stack.enter_context(patch.object(update.update_checks, "baseline", return_value=[]))
        self.broken = self.stack.enter_context(patch.object(update.update_checks, "regressions", return_value=[]))
        self.stack.enter_context(patch.object(update, "render_service", side_effect=self.new_definition))
        self.stack.enter_context(patch.object(app_releases, "align"))
        self.validate = self.stack.enter_context(patch.object(update, "_validate"))
        self.stack.enter_context(patch("ctl.lifecycle.app_control.stop", side_effect=self.stop))
        self.stack.enter_context(patch("ctl.lifecycle.app_control.start", side_effect=self.start))
        self.unpack = self.stack.enter_context(
            patch("ctl.backup.backups.restore_folder", side_effect=self.restore_folder)
        )
        self.stack.enter_context(patch("ctl.backup.backups.wipe", side_effect=self.wipe))
        self.stack.enter_context(patch("ctl.backup.backups.snapshots", side_effect=lambda *_a, **_k: self.listing))
        self.snapshot = self.stack.enter_context(
            patch("ctl.backup.backups.snapshot", return_value={"snapshot_id": PRE_UPDATE, "files": 1})
        )
        # Copying and loading databases runs containers; here it only notes what it would do.
        self.loads: list[str] = []
        self.dump = self.stack.enter_context(patch("ctl.backup.database_dumps.write", side_effect=self.write_dumps))
        self.stack.enter_context(
            patch("ctl.backup.database_dumps.prepare", side_effect=lambda *_a, **_k: list(self.loads))
        )
        self.load = self.stack.enter_context(patch("ctl.backup.database_dumps.load", side_effect=self.load_dumps))

    # --- fakes

    def new_definition(self, *_args):
        (self.project / "docker-compose.yml").write_text("services: {new: {}}\n", encoding="utf-8")

    def stop(self, *_args):
        self.events.append("stop")

    def start(self, *_args, build: bool = False):
        self.events.append(f"start {app_releases.installed_version(self.service, self.root)}")
        self.builds.append(build)
        return self.starts.pop(0) if self.starts else (True, "")

    def write_dumps(self, *_args, **_kwargs):
        self.events.append("dump")
        return "Copied."

    def load_dumps(self, _service, _root, services, *_args, **_kwargs):
        if services:
            self.events.append(f"load {'+'.join(services)}")

    def restore_folder(self, snapshot_id, _folder, target, *_args, **_kwargs):
        (target / "data.txt").write_text(f"from {snapshot_id[:1]}", encoding="utf-8")

    def wipe(self, places, *_args, **_kwargs):
        for place in places:
            shutil.rmtree(place, ignore_errors=True)

    # --- helpers

    def backup(self, version: str = OLD.version, **extra) -> None:
        self.listing = [
            {"id": BACKUP, "time": "2026-10-01T12:00:00Z", "version": version, "paths": ["/data/mealie"], **extra}
        ]

    def job(self, action: str, *, state=None, reclaimed: bool = False, **params) -> dict:
        job = self.store.create(kind="lifecycle", service_id="mealie", action=action, actor="owner", params=params)
        self.store.claim("worker")
        if reclaimed:
            # The first worker died: its lease ran out and another worker claimed the job.
            with self.store._connect() as conn:
                conn.execute(
                    "UPDATE jobs SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job["id"],)
                )
            self.store.claim("worker-2")
        maintenance.execute(self.store, state, self.store.get(job["id"]), self.service, self.root)
        return self.store.get(job["id"])

    def data(self) -> str:
        return (self.live / "data.txt").read_text(encoding="utf-8")

    def leftovers(self) -> list[str]:
        return sorted(path.name for path in self.paths.data.iterdir() if path.name.startswith("."))

    def installed(self) -> Release | None:
        return app_releases.installed(self.service, self.root)


class RestoreTests(_Workflow):
    def test_a_healthy_restore_replaces_the_data_and_keeps_nothing_aside(self):
        self.backup()
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.data(), "from a")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.events, ["stop", "start v3.22.0"])
        self.assertEqual(in_progress.get("mealie", self.paths), {})
        self.assertTrue(records.get("backup-apps", "mealie", self.paths).get("restore_tested_at"))
        self.download.assert_not_called()

    def test_a_backup_with_a_database_dump_loads_it_before_the_app_starts(self):
        self.backup()
        self.loads = ["database"]
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.events, ["stop", "load database", "start v3.22.0"])

    def test_a_dump_that_does_not_load_puts_the_data_back(self):
        self.backup()
        self.loads = ["database"]
        self.load.side_effect = database_dumps.DumpFailed("Mealie's database could not be loaded.")
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "restore_rolled_back")
        self.assertEqual(self.data(), "live")
        self.assertEqual(self.leftovers(), [])

    def test_restored_data_that_does_not_start_is_put_back(self):
        self.backup()
        self.starts = [(False, "crash"), (True, "")]
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "restore_rolled_back")
        self.assertIn("data was put back as it was", job["detail"])
        self.assertEqual(self.data(), "live")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.events, ["stop", "start v3.22.0", "stop", "start v3.22.0"])
        self.assertEqual(in_progress.get("mealie", self.paths), {})

    def test_a_backup_that_cannot_be_unpacked_changes_nothing(self):
        self.backup()
        self.unpack.side_effect = BackupError("damaged block")
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "restore_failed")
        self.assertIn("Nothing changed", job["detail"])
        self.assertEqual((self.data(), self.events, self.leftovers()), ("live", [], []))

    def test_a_disk_without_room_for_the_backup_changes_nothing(self):
        self.backup(size=50 << 30)
        free = shutil.disk_usage(self.paths.data)._replace(free=20 << 30)
        with patch("ctl.lifecycle.restore.shutil.disk_usage", return_value=free):
            job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "not_enough_space")
        self.assertIn("needs about 51.0 GB free on the data disk, and 20.0 GB is free", job["detail"])
        self.assertEqual((self.data(), self.events, self.leftovers()), ("live", [], []))
        self.unpack.assert_not_called()
        self.download.assert_not_called()

    def test_a_stopped_app_stays_stopped_and_is_not_marked_tested(self):
        self.backup()
        state = type("State", (), {"installation": lambda _self, _id: {"state": "stopped"}})()
        state.set_installation = lambda *_a, **_k: None
        job = self.job("restore", state=state, snapshot_id=BACKUP)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.events, [])
        self.assertIn("stays stopped", job["detail"])
        self.assertFalse(records.get("backup-apps", "mealie", self.paths).get("restore_tested_at"))

    def test_restoring_the_backup_from_before_an_update_undoes_the_update(self):
        app_releases.write("mealie", NEW)
        self.backup(OLD.version)
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), OLD)
        self.assertIn("back on v3.22.0", job["detail"])
        self.download.assert_called_once_with(OLD.images, ANY, context="default")

    def test_a_backup_from_a_release_this_machine_never_ran_is_not_restored(self):
        self.backup("v3.10.0")
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "release_unknown")
        self.assertEqual((self.data(), self.installed()), ("live", OLD))

    def test_a_backup_of_another_deployment_at_the_same_version_switches_to_it(self):
        other = Release("v3.22.0", {"mealie": OLD.images["mealie"], "postgres": "postgres:16@sha256:other"})
        app_releases.remember("mealie", other)
        self.backup(OLD.version, release_id=other.id)
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), other)

    def test_an_older_backup_whose_version_matches_two_deployments_is_refused(self):
        app_releases.remember("mealie", Release("v3.22.0", {"mealie": "x@sha256:other"}))
        app_releases.write("mealie", NEW)
        self.backup(OLD.version)
        job = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "release_ambiguous")
        self.assertEqual(self.installed(), NEW)

    def test_a_restore_worker_that_died_is_never_continued_and_the_owner_puts_it_back(self):
        # The worker died between the two renames: live data aside, restored copy unpacked.
        (self.paths.data / ".mealie.original").mkdir()
        (self.paths.data / ".mealie.original" / "data.txt").write_text("live", encoding="utf-8")
        shutil.rmtree(self.live)
        (self.paths.data / ".mealie.restoring").mkdir()
        in_progress.begin("mealie", "restore", "dead-job", self.paths, folders=["mealie"], absent=[], bundle="")
        job = self.job("restore", reclaimed=True, snapshot_id=BACKUP)
        self.assertEqual(job["error_code"], "interrupted")
        self.assertEqual(self.events, [])
        blocked = self.job("update", target_version=NEW.version)
        self.assertEqual(blocked["error_code"], "recovery_required")
        put_back = self.job("recover")
        self.assertEqual(put_back["state"], "succeeded", put_back["detail"])
        self.assertEqual((self.data(), self.leftovers()), ("live", []))
        self.assertEqual(in_progress.get("mealie", self.paths), {})

    def test_putting_back_after_the_swap_restores_the_original(self):
        os_live = self.paths.data / ".mealie.original"
        self.live.rename(os_live)
        self.live.mkdir()
        (self.live / "data.txt").write_text("from a", encoding="utf-8")
        in_progress.begin("mealie", "restore", "dead-job", self.paths, folders=["mealie"], absent=[], bundle="")
        job = self.job("recover")
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual((self.data(), self.leftovers()), ("live", []))


class UpdateTests(_Workflow):
    def test_a_healthy_update_moves_to_the_approved_release(self):
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), NEW)
        self.assertEqual(self.events, ["stop", "dump", "start v3.23.0"])
        # Images Mu3Lab builds from source are rebuilt from the new files.
        self.assertEqual(self.builds, [True])
        self.assertEqual(self.snapshot.call_args.kwargs["version"], OLD.version)
        self.assertIn("from v3.22.0 to v3.23.0", job["detail"])
        self.assertIn("Backup cccccccc", job["detail"])
        self.assertEqual(in_progress.get("mealie", self.paths), {})

    def test_an_update_that_breaks_what_worked_before_is_put_back(self):
        self.listing = [
            {"id": PRE_UPDATE, "time": "2026-10-01T12:00:00Z", "version": OLD.version, "paths": ["/data/mealie"]}
        ]
        self.working.return_value = ["sign-in", "chat connection Mealie"]
        self.broken.return_value = ["chat connection Mealie"]
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "update_rolled_back", job["detail"])
        self.assertIn("chat connection Mealie stopped working", job["detail"])
        self.assertEqual(self.installed(), OLD)
        self.assertEqual(self.data(), "from c")  # the data from just before the update
        self.assertEqual(self.events, ["stop", "dump", "start v3.23.0", "stop", "start v3.22.0"])
        self.assertEqual(in_progress.get("mealie", self.paths), {})
        self.broken.assert_called_once_with(self.service, self.root, ["sign-in", "chat connection Mealie"], ANY)

    def upstream_release(self) -> Release:
        found = Release("v3.24.0", {"mealie": "ghcr.io/mealie-recipes/mealie:v3.24.0@sha256:up"})
        records.put(
            "upstream-releases",
            "mealie",
            {"state": "ready", "version": found.version, "images": {"cpu": found.images}, "failed": {}},
            self.paths,
        )
        return found

    def test_a_newer_release_from_the_makers_that_passed_the_checks_is_the_update(self):
        found = self.upstream_release()
        stale = self.job("update", target_version=NEW.version)
        self.assertEqual(stale["error_code"], "approval_changed")
        job = self.job("update", target_version=found.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed().images, found.images)
        self.assertEqual(self.installed().version, "v3.24.0")

    def test_a_release_from_the_makers_that_breaks_something_is_never_offered_again(self):
        found = self.upstream_release()
        self.listing = [
            {"id": PRE_UPDATE, "time": "2026-10-01T12:00:00Z", "version": OLD.version, "paths": ["/data/mealie"]}
        ]
        self.working.return_value = ["sign-in"]
        self.broken.return_value = ["sign-in"]
        job = self.job("update", target_version=found.version)
        self.assertEqual(job["error_code"], "update_rolled_back", job["detail"])
        self.assertEqual(self.installed(), OLD)
        kept = records.get("upstream-releases", "mealie", self.paths)
        self.assertEqual(kept["state"], "held")
        self.assertIn("v3.24.0", kept["failed"])
        # Mu3Lab's own approved release is offered instead.
        self.assertEqual(app_releases.status(self.service, self.root, self.paths)["approved_version"], NEW.version)

    def test_a_core_app_updates_the_same_way_but_is_not_restored_here(self):
        self.service = dataclasses.replace(self.service, stage="core")
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), NEW)
        self.assertIn("Backup cccccccc", job["detail"])
        self.backup(NEW.version)
        refused = self.job("restore", snapshot_id=BACKUP)
        self.assertEqual(refused["error_code"], "unsupported_action")
        self.assertEqual(self.data(), "live")

    def test_a_foundation_app_is_left_to_the_installer(self):
        self.service = dataclasses.replace(self.service, stage="foundation")
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "unsupported_action")
        self.assertEqual(self.installed(), OLD)
        self.assertEqual(self.events, [])

    def test_data_that_is_downloaded_again_is_not_backed_up_first(self):
        manifest = self.service.manifest.model_copy(
            update={"backup": BackupSpec(include=False, reason="Its data is downloaded AI models.")}
        )
        self.service = dataclasses.replace(self.service, manifest=manifest)
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), NEW)
        self.snapshot.assert_not_called()
        self.assertNotIn("Backup", job["detail"])
        self.assertTrue(any("No backup of Mealie is saved first" in event["detail"] for event in self.log_events()))

    def log_events(self) -> list[dict]:
        with self.store._connect() as conn:
            return [dict(row) for row in conn.execute("SELECT event, detail FROM job_events WHERE event = 'log'")]

    def test_mu3lab_changes_to_the_apps_files_update_it_without_a_data_backup(self):
        # The same images: the same program cannot have migrated the data; the deployment copy is the undo.
        app_releases.write("mealie", NEW)  # the approved release, with files from an older Mu3Lab
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.events, ["stop", "start v3.23.0"])
        self.assertEqual(self.builds, [True])
        self.assertIn("Updated Mealie with Mu3Lab's latest changes to it", job["detail"])
        self.assertNotIn("Backup", job["detail"])

    def test_mu3lab_changes_to_images_it_builds_back_the_data_up_first(self):
        app_releases.write("mealie", NEW)
        with patch("ctl.lifecycle.builds.needed", return_value=True):
            job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.events, ["stop", "dump", "start v3.23.0"])
        self.assertIn("Backup cccccccc", job["detail"])

    def test_a_release_that_does_not_start_is_put_back_with_its_files_and_data(self):
        self.listing = [
            {"id": PRE_UPDATE, "time": "2026-10-01T12:00:00Z", "version": OLD.version, "paths": ["/data/mealie"]}
        ]
        self.starts = [(False, "migration crashed"), (True, "")]
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "update_rolled_back")
        self.assertIn("nothing was lost", job["detail"])
        self.assertEqual(self.installed(), OLD)
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "services: {old: {}}\n")
        self.assertEqual(self.data(), "from c")  # the data from just before the update
        self.assertEqual(self.events, ["stop", "dump", "start v3.23.0", "stop", "start v3.22.0"])
        # Putting the old files back rebuilds from them too.
        self.assertEqual(self.builds, [True, True])
        self.assertEqual(self.leftovers(), [])

    def test_no_backup_means_no_update(self):
        self.snapshot.side_effect = BackupError("disk full")
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "backup_failed")
        self.assertEqual(self.installed(), OLD)
        self.assertEqual(self.events, ["stop", "dump", "start v3.22.0"])
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "services: {old: {}}\n")

    def test_an_app_without_data_on_this_server_updates_without_a_backup(self):
        shutil.rmtree(self.live)  # LiveKit and Kopia keep no data folders
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), NEW)
        self.snapshot.assert_not_called()
        self.assertNotIn("Backup", job["detail"])

    def test_an_app_without_data_that_does_not_start_gets_its_files_back(self):
        shutil.rmtree(self.live)
        self.starts = [(False, "crashed"), (True, "")]
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "update_rolled_back")
        self.assertEqual(self.installed(), OLD)
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "services: {old: {}}\n")
        self.unpack.assert_not_called()

    def test_an_invalid_new_definition_stops_before_the_app_does(self):
        self.validate.side_effect = RuntimeError("unknown service key")
        job = self.job("update", target_version=NEW.version)
        self.assertEqual(job["error_code"], "definition_invalid")
        self.assertIn("Nothing changed", job["detail"])
        self.assertEqual(self.events, [])
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "services: {old: {}}\n")
        self.snapshot.assert_not_called()

    def test_a_job_queued_before_a_different_approval_does_not_run(self):
        job = self.job("update", target_version="v3.22.5")
        self.assertEqual(job["error_code"], "approval_changed")
        self.download.assert_not_called()

    def test_retrying_a_job_keeps_its_target(self):
        self.starts = [(False, "boom"), (True, "")]
        job = self.job("update", target_version=NEW.version)
        retry = self.store.retry(job["id"], actor="owner")
        self.assertEqual(job_params(self.store.get(retry["id"])), {"target_version": "v3.23.0"})

    def interrupted_after_apply(self):
        bundle = update.deployments.capture(self.service, "update-dead", release_id=OLD.id, storage=["mealie"])
        self.new_definition()
        app_releases.write("mealie", NEW)
        in_progress.begin(
            "mealie",
            "update",
            "dead-job",
            self.paths,
            bundle=bundle,
            was_running=True,
            previous=OLD.as_dict(),
            target=NEW.as_dict(),
            snapshot_id=PRE_UPDATE,
            applied=True,
        )
        self.listing = [
            {"id": PRE_UPDATE, "time": "2026-10-01T12:00:00Z", "version": OLD.version, "paths": ["/data/mealie"]}
        ]

    def test_an_interrupted_update_can_be_undone(self):
        self.interrupted_after_apply()
        job = self.job("recover")
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), OLD)
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "services: {old: {}}\n")
        self.assertEqual(self.data(), "from c")
        self.assertEqual(in_progress.get("mealie", self.paths), {})

    def test_an_interrupted_update_can_be_kept_when_it_starts_healthy(self):
        self.interrupted_after_apply()
        job = self.job("keep_update")
        self.assertEqual(job["state"], "succeeded", job["detail"])
        self.assertEqual(self.installed(), NEW)
        self.assertEqual(self.data(), "live")
        self.assertEqual(in_progress.get("mealie", self.paths), {})

    def test_keeping_a_new_release_that_does_not_start_leaves_the_choice_open(self):
        self.interrupted_after_apply()
        self.starts = [(False, "crash")]
        job = self.job("keep_update")
        self.assertEqual(job["error_code"], "put_back_failed")
        self.assertTrue(in_progress.get("mealie", self.paths))


class BackupHoldJobTests(_Workflow):
    def test_the_backup_service_copies_databases_and_starts_what_an_older_backup_stopped(self):
        with patch.object(maintenance.database_dumps, "write", return_value="Copied.") as write:
            for service_id in ("mealie", "authentik"):
                service = load().get(service_id)
                for action in ("backup_prepare", "backup_start"):
                    job = self.store.create(
                        kind="lifecycle", service_id=service_id, action=action, actor="backup-service"
                    )
                    maintenance.execute(self.store, None, self.store.get(job["id"]), service, self.root)
                    self.assertEqual(self.store.get(job["id"])["state"], "succeeded")
        self.assertEqual(write.call_count, 2)
        self.assertEqual(len(self.events), 2)  # the two starts; a copy never stops an app

    def test_a_database_that_cannot_be_copied_fails_its_job(self):
        failed = maintenance.database_dumps.DumpFailed("Mealie's database could not be copied.")
        with patch.object(maintenance.database_dumps, "write", side_effect=failed):
            job = self.store.create(
                kind="lifecycle", service_id="mealie", action="backup_prepare", actor="backup-service"
            )
            maintenance.execute(self.store, None, self.store.get(job["id"]), load().get("mealie"), self.root)
        self.assertEqual(self.store.get(job["id"])["error_code"], "dump_failed")


class UncancellableTests(unittest.TestCase):
    def test_a_cancel_waits_for_the_block_to_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "jobs.sqlite3")
            job = store.create(kind="lifecycle", service_id="mealie", action="update", actor="owner")
            claimed = store.claim("worker")
            with job_guard.executing(store, claimed["id"], "worker"):
                store.cancel(job["id"], actor="owner")
                with job_guard.uncancellable():
                    job_guard.checkpoint()
                with self.assertRaises(job_guard.JobInterrupted):
                    job_guard.checkpoint()


class MaintenanceApiTests(unittest.TestCase):
    headers: ClassVar[dict[str, str]] = {
        "x-mu3lab-proxy-token": "token",
        "x-authentik-username": "owner",
        "x-authentik-uid": "subject",
        "x-authentik-email": "owner@example.test",
        "x-authentik-groups": "mu3lab-operators",
        "host": "testserver",
        "origin": "https://testserver",
        "x-mu3lab-csrf": "bound",
    }

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("ctl.api.security.ingress_token", return_value="token"))
        self.stack.enter_context(patch("ctl.api.security.csrf_token", return_value="bound"))
        self.stack.enter_context(patch("ctl.api.routes.services._effective_state", return_value="ready"))
        self.client = TestClient(create_app())

    def post(self, body):
        return self.client.post("/api/v1/services/mealie/actions", headers=self.headers, json=body)

    def test_restoring_requires_the_app_name(self):
        response = self.post({"action": "restore", "snapshot_id": "a" * 64, "confirm": "mealie"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("type Mealie", response.text)

    def test_an_interrupted_change_blocks_everything_but_putting_it_back(self):
        with patch("ctl.api.routes.services.in_progress.interrupted", return_value={"kind": "restore"}):
            response = self.post({"action": "start"})
            self.assertEqual(response.status_code, 409)
            self.assertIn("recovery_required", response.text)
            refused = self.post({"action": "keep_update"})
            self.assertEqual(refused.status_code, 409)
            self.assertIn("no interrupted update", refused.text)

    def test_nothing_changes_an_app_while_it_is_stopped_for_its_backup(self):
        with patch("ctl.api.routes.services.backup_service.holding", return_value=True):
            response = self.post({"action": "start"})
        self.assertEqual(response.status_code, 409)
        self.assertIn("backup_running", response.text)

    def status(self, update_available: bool) -> dict:
        return {
            "installed_version": "v3.22.0",
            "approved_version": "v3.23.0",
            "update_available": update_available,
            "supporting_only": False,
        }

    def test_the_update_target_is_the_approved_release_not_the_browsers(self):
        with (
            patch("ctl.api.routes.services.app_releases.status", return_value=self.status(True)),
            patch("ctl.api.routes.services.backup_readiness", return_value={"available": True}),
            patch("ctl.api.runtime.job_store") as store,
        ):
            store.return_value.active_jobs.return_value = []
            store.return_value.by_idempotency_key.return_value = None
            store.return_value.create.return_value = {"id": "j", "state": "queued"}
            rejected = self.post({"action": "update", "target_version": "v99.0.0"})
            self.assertEqual(rejected.status_code, 422)
            response = self.post({"action": "update"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(store.return_value.create.call_args.kwargs["params"], {"target_version": "v3.23.0"})

    def test_updates_are_offered_only_when_they_can_run(self):
        cases = [
            ("mealie", True, True),
            ("mealie", False, False),
            ("open-webui", True, True),
            ("vaultwarden", True, False),
        ]
        for service_id, available, enabled in cases:
            with (
                self.subTest(service_id=service_id, available=available),
                patch("ctl.api.routes.services.app_releases.status", return_value=self.status(available)),
                patch("ctl.api.routes.services.backup_readiness", return_value={"available": True}),
            ):
                response = self.client.get(f"/api/v1/services/{service_id}/updates", headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body["update_enabled"], enabled, body)
                if service_id == "vaultwarden":
                    self.assertIn("updated by ./install.sh", body["blocked_reason"])

    def test_a_core_app_is_updated_here_but_not_restored(self):
        response = self.client.post(
            "/api/v1/services/open-webui/actions",
            headers=self.headers,
            json={"action": "restore", "snapshot_id": "a" * 64, "confirm": "Open WebUI"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("Only apps installed from the catalog can be restored", response.text)

    def test_an_app_that_never_becomes_healthy_can_still_be_updated(self):
        for state, enabled in (("starting", True), ("installing", False)):
            with (
                self.subTest(state=state),
                patch("ctl.api.routes.services._effective_state", return_value=state),
                patch("ctl.api.routes.services.app_releases.status", return_value=self.status(True)),
                patch("ctl.api.routes.services.backup_readiness", return_value={"available": True}),
            ):
                body = self.client.get("/api/v1/services/mealie/updates", headers=self.headers).json()
                self.assertEqual(body["update_enabled"], enabled, body)

    def test_checking_for_updates_needs_no_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("no network")):
            response = self.client.get("/api/v1/services/mealie/updates", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("/releases/tag/", response.json()["release_url"])


if __name__ == "__main__":
    unittest.main()
