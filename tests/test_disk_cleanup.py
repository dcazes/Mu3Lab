"""Freeing the disk that removed apps and old app versions hold, and nothing else."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.alerts import checks
from ctl.backup.backups import KOPIA_IMAGE
from ctl.catalog.registry import load
from ctl.drives import disk_cleanup
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle.app_releases import Release
from ctl.machines import registry as machines
from ctl.store import db, records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore

ROOT = Path(__file__).resolve().parents[1]
OLD = "ghcr.io/immich-app/immich-server:v1@sha256:old"
PREVIOUS = "ghcr.io/immich-app/immich-server:v2@sha256:previous"
CURRENT = "ghcr.io/immich-app/immich-server:v3@sha256:current"


def result(stdout: str = "", returncode: int = 0) -> SimpleNamespace:
    return SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths = RuntimePaths(Path(temporary.name))
        self.paths.projects.mkdir()
        self.paths.data.mkdir()
        (self.paths.projects / "immich").mkdir()
        removed = self.paths.projects / "unsloth"
        removed.mkdir()
        (removed / "docker-compose.yml").write_text(
            "services:\n  studio:\n    image: unsloth/unsloth:v1@sha256:unsloth\n"
        )
        (self.paths.data / "unsloth-models").mkdir()
        (self.paths.data / "immich").mkdir()
        history = {
            "releases": {
                release.id: release.as_dict()
                for release in (Release("1", {"server": OLD}), Release("2", {"server": PREVIOUS}))
            }
        }
        records.put("app-releases", "immich", history, self.paths)
        self.leftovers = MagicMock()
        patchers = [
            patch("ctl.drives.transfer.mover", self.leftovers),
            patch(
                "ctl.lifecycle.app_releases.installed",
                side_effect=lambda service, root, paths: (
                    Release("3", {"server": CURRENT}) if service.id == "immich" else None
                ),
            ),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.registry = load()

    def test_earlier_versions_and_removed_apps_are_reclaimable_but_current_and_helpers_stay(self):
        found = disk_cleanup.reclaimable(self.registry, ROOT, self.paths)
        self.assertIn("sha256:old", found)
        self.assertIn("sha256:unsloth", found)
        self.assertNotIn("sha256:current", found)
        # Going back downloads the earlier release again, so it is not kept.
        self.assertIn("sha256:previous", found)
        self.assertNotIn(disk_cleanup.identity(KOPIA_IMAGE), found)
        # Built here and run one step at a time: removed, Move home and photo imports couldn't get them back.
        self.assertNotIn("ghcr.io/dcazes/mu3lab-file-mover:development", found)
        self.assertNotIn("ghcr.io/dcazes/mu3lab-photo-import:development", found)

    def test_only_unused_reclaimable_images_are_removed_and_never_the_owners_own(self):
        images = (
            "sha256:old\tghcr.io/immich-app/immich-server:<none>\nsha256:mine\tmy/own:latest\nsha256:busy\tbusy:1\n"
        )
        calls = []

        def run(argv, **_kwargs):
            calls.append(argv)
            if argv[:2] == ["docker", "images"]:
                return result(images)
            if argv[:2] == ["docker", "ps"] and "{{.Image}}" in argv:
                return result("busy:1\n")
            return result()

        found = disk_cleanup._unused_images({"sha256:old", "sha256:busy"}, run)
        self.assertEqual(found, ["sha256:old"])

    def test_free_up_removes_containers_and_images_but_never_data(self):
        working = str((self.paths.projects / "unsloth").resolve())
        calls = []

        def run(argv, **_kwargs):
            calls.append(argv)
            if argv[:2] == ["docker", "ps"] and "{{.Image}}" not in argv:
                return result(f"c1\t{working}\trunning\nc2\t/elsewhere/mine\texited\n")
            if argv[:2] == ["docker", "images"]:
                return result("sha256:unsloth\tunsloth/unsloth:<none>\n")
            return result()

        with patch("ctl.lifecycle.uninstall.delete_data", return_value=(True, "ok")) as delete:
            done = disk_cleanup.free_up(self.registry, ROOT, lambda _line: None, paths=self.paths, run=run)
        self.assertEqual((done["containers"], done["images"], done["folders"]), (1, 1, []))
        delete.assert_not_called()
        # A container outside Mu3Lab's projects is never removed.
        self.assertIn(["docker", "rm", "--force", "c1"], calls)
        # Its project holds the passwords its data needs, so it stays while the data does.
        self.assertTrue((self.paths.projects / "unsloth").exists())

    def test_a_removed_apps_project_goes_with_its_data_but_one_made_by_hand_stays(self):
        (self.paths.projects / "handmade").mkdir()
        (self.paths.data / "unsloth-models").rmdir()
        records.put("app-releases", "unsloth", {"releases": {}, "installed": "1"}, self.paths)
        done = disk_cleanup.free_up(
            self.registry, ROOT, lambda _line: None, paths=self.paths, run=lambda *_a, **_k: result()
        )
        self.assertEqual(done["folders"], ["projects/unsloth"])
        self.assertTrue((self.paths.projects / "handmade").is_dir())

    def test_one_persons_copy_of_a_connector_is_not_a_leftover(self):
        (self.paths.projects / "mcp-immich-photo-manager--ab12").mkdir()
        names = [folder.name for folder in disk_cleanup.removed_projects(self.registry, self.paths)]
        self.assertEqual(names, ["unsloth"])

    def test_only_caches_and_previous_projects_are_leftovers_never_settings_in_use(self):
        disk_cleanup.free_up(self.registry, ROOT, lambda _line: None, paths=self.paths, run=lambda *_a, **_k: result())
        script = self.leftovers.call_args.args[0][0]
        self.assertIn("projects/*.previous", script)
        self.assertIn("state.diverged-*/kopia/cache", script)
        for word in script.partition("rm -rf -- ")[2].split():
            self.assertRegex(word, r"^(projects/\*\.previous|state\.[a-z*-]+/(kopia/(cache|logs)|kopia-server))$")
            self.assertFalse(word.startswith("state.incoming"))

    def test_an_old_core_image_is_remembered_after_an_update(self):
        core = self.paths.projects / "authentik"
        core.mkdir()
        compose = core / "docker-compose.yml"
        compose.write_text("services:\n  server:\n    image: goauthentik/server:1@sha256:first\n")
        disk_cleanup.reclaimable(self.registry, ROOT, self.paths)
        compose.write_text("services:\n  server:\n    image: goauthentik/server:2@sha256:second\n")
        self.assertIn("sha256:first", disk_cleanup.reclaimable(self.registry, ROOT, self.paths))

    def test_a_connector_of_an_app_that_is_not_installed_loses_its_containers(self):
        (self.paths.projects / "mcp-firecrawl-official").mkdir()
        (self.paths.projects / "mcp-immich-photo-manager").mkdir()
        (self.paths.projects / "immich" / "docker-compose.yml").write_text("services: {}\n")
        leftover = str((self.paths.projects / "mcp-firecrawl-official").resolve())
        connected = str((self.paths.projects / "mcp-immich-photo-manager").resolve())

        def run(argv, **_kwargs):
            if argv[:2] == ["docker", "ps"]:
                return result(f"c1\t{leftover}\texited\nc2\t{connected}\texited\n")
            return result()

        self.assertEqual(disk_cleanup._removed_containers(self.registry, self.paths, run), ["c1"])
        # Its folder keeps the credentials a reinstall that kept the app's data uses again.
        self.assertNotIn(Path(leftover), disk_cleanup.removed_projects(self.registry, self.paths))

    def test_a_connector_folder_goes_once_its_apps_data_is_gone(self):
        for name in ("mcp-firecrawl-official", "mcp-paperless-community"):
            (self.paths.projects / name).mkdir()
            (self.paths.projects / name / ".env").write_text("TOKEN=issued-by-the-app\n")
        # Paperless-ngx was uninstalled keeping its data, so a reinstall still needs that login.
        (self.paths.data / "paperless").mkdir()
        done = disk_cleanup.free_up(
            self.registry, ROOT, lambda _line: None, paths=self.paths, run=lambda *_a, **_k: result()
        )
        self.assertEqual(done["folders"], ["projects/mcp-firecrawl-official"])
        self.assertFalse((self.paths.projects / "mcp-firecrawl-official").exists())
        self.assertTrue((self.paths.projects / "mcp-paperless-community" / ".env").is_file())

    def test_build_cache_is_cleared_whole_and_reports_what_it_freed(self):
        calls = []

        def run(argv, **_kwargs):
            calls.append(argv)
            return result("ID\tRECLAIMABLE\tSIZE\nabc\ttrue\t1.2GB\nTotal:\t24.41GB\n")

        self.assertEqual(disk_cleanup.clear_build_cache(lambda _line: None, run), "24.41GB")
        self.assertEqual(calls, [["docker", "builder", "prune", "--all", "--force"]])
        self.assertEqual(
            disk_cleanup.clear_build_cache(lambda _line: None, lambda *_a, **_k: result("Total:\t0B\n")), ""
        )
        self.assertTrue(disk_cleanup.builds({"action": "update"}))
        self.assertTrue(disk_cleanup.builds({"action": "enable", "service_id": "mcp:immich-control"}))
        self.assertFalse(disk_cleanup.builds({"action": "start", "service_id": "immich"}))

    def test_nothing_is_removed_while_work_is_running_or_downloading(self):
        idle = SimpleNamespace(active_jobs=list)
        self.assertFalse(disk_cleanup.busy(idle, SimpleNamespace(download_queue=list)))
        self.assertTrue(disk_cleanup.busy(SimpleNamespace(active_jobs=lambda: [{"id": "1"}])))
        self.assertTrue(disk_cleanup.busy(idle, SimpleNamespace(download_queue=lambda: [{"id": "1"}])))


class RemovedDataTests(unittest.TestCase):
    """Data of an app Mu3Lab no longer offers: told first, deleted 30 days later, only when backed up and not kept."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths = RuntimePaths(Path(temporary.name))
        (self.paths.data / "unsloth-models").mkdir(parents=True)
        self.registry = load()
        self.start = datetime(2026, 12, 1, tzinfo=UTC)
        self.backup = "2026-11-30T10:00:00Z"
        for target, value in (
            ("ctl.drives.disk_cleanup.last_backup", lambda _folder, _paths: self.backup),
            # Reading what every app mounts takes seconds, and which folder is whose is tested with the charts.
            ("ctl.status.resource_usage.folder_owners", lambda *_args: {"data/immich": "immich"}),
        ):
            patcher = patch(target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def review(self, days: int) -> list[str]:
        now = self.start + timedelta(days=days)
        return disk_cleanup.review_removed(self.registry, ROOT, self.paths, now=now)

    def test_it_waits_thirty_days_from_when_people_were_told(self):
        self.assertEqual([self.review(0), self.review(29), self.review(30)], [[], [], ["unsloth-models"]])

    def test_without_a_backup_it_never_goes_by_itself(self):
        self.backup = ""
        self.assertEqual([self.review(0), self.review(400)], [[], []])

    def test_a_backup_that_is_gone_by_then_stops_it(self):
        self.review(0)
        self.backup = ""
        self.assertEqual(self.review(31), [])

    def test_kept_data_stays_and_the_days_start_again_afterwards(self):
        self.review(0)
        disk_cleanup.keep_removed("unsloth-models", True, self.paths)
        self.assertEqual(self.review(400), [])
        disk_cleanup.keep_removed("unsloth-models", False, self.paths)
        since = records.get(*disk_cleanup.REMOVED, self.paths)["unsloth-models"]["since"]
        self.assertGreater(datetime.fromisoformat(since), datetime.now(UTC) - timedelta(minutes=1))
        with self.assertRaises(LookupError):
            disk_cleanup.keep_removed("immich", True, self.paths)

    def test_people_are_told_until_they_keep_it(self):
        self.review(0)
        (alert,) = checks.removed_data(self.paths)
        self.assertIn("unsloth-models will be deleted on 31 December", alert.title)
        self.assertIn("30 November 2026", alert.body)
        disk_cleanup.keep_removed("unsloth-models", True, self.paths)
        self.assertEqual(checks.removed_data(self.paths), [])

    def test_the_job_deletes_only_a_folder_no_app_uses(self):
        store = JobStore(db.database(self.paths))
        for folder, state in (("unsloth-models", "succeeded"), ("immich", "failed"), ("../state", "failed")):
            made = disk_cleanup.queue_removed(store, folder, "owner")
            with (
                patch("ctl.drives.disk_cleanup.RuntimePaths", return_value=self.paths),
                patch("ctl.lifecycle.uninstall.delete_data", return_value=(True, "")) as delete,
            ):
                disk_cleanup.execute_claimed(store, store.claim("worker"), "worker", ROOT)
            self.assertEqual(store.get(made["id"])["state"], state, folder)
            self.assertEqual(delete.called, state == "succeeded")


class OtherMachineTests(unittest.TestCase):
    """Cleaning a machine that isn't home."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths = RuntimePaths(Path(temporary.name))
        self.paths.projects.mkdir()
        self.paths.state.mkdir()
        self.state = ControlState(db.database(self.paths))
        self.state.ensure_home_machine("Home", "home")
        self.state.add_machine("power-pc", "Power PC", machines.now())
        self.state.set_machine_state("power-pc", "on", now=machines.now())
        patcher = patch("ctl.store.control_state.ControlState.runtime", return_value=self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.power = machines.get("power-pc", self.paths)
        self.registry = load()

    def containers(self, machine):
        projects = self.paths.projects.resolve()
        rows = [
            f"c-{app}-{state}\t{projects / app}\t{state}\n"
            for app, state in (("radarr", "exited"), ("radarr", "running"), ("authentik", "exited"))
        ]
        calls = []

        def run(argv, **_kwargs):
            calls.append(argv)
            return result("".join(rows))

        found = disk_cleanup._removed_containers(self.registry, self.paths, run, machine=machine)
        self.assertEqual("--context" in calls[0], machine is not None)
        return found

    def test_a_moved_apps_stopped_containers_go_once_its_old_copy_is_gone(self):
        old = {"machine": "power-pc", "moved_at": machines.now(), "paths": []}
        self.state.place_app("radarr", "home", old)
        self.assertEqual(self.containers(self.power), [])
        self.state.clear_old_copy("radarr")
        # Never one that runs, and never a core app's: this machine may have to stand in for home.
        self.assertEqual(self.containers(self.power), ["c-radarr-exited"])
        self.assertEqual(self.containers(None), [])

    def test_a_moved_apps_image_goes_there_and_stays_where_it_runs(self):
        self.state.place_app("radarr", "home", None)
        core = self.paths.projects / "authentik"
        core.mkdir()
        (core / "docker-compose.yml").write_text("services:\n  server:\n    image: a/server:1@sha256:core\n")
        installed = lambda service, _root, _paths: (  # noqa: E731
            Release("1", {"app": "x/radarr:1@sha256:radarr"}) if service.id == "radarr" else None
        )
        with patch("ctl.lifecycle.app_releases.installed", side_effect=installed):
            there = disk_cleanup.reclaimable(self.registry, ROOT, self.paths, self.power)
            here = disk_cleanup.reclaimable(self.registry, ROOT, self.paths)
        self.assertIn("sha256:radarr", there)
        self.assertNotIn("sha256:radarr", here)
        self.assertNotIn("sha256:core", there)

    def test_one_machine_failing_never_stops_the_others_and_one_that_is_off_is_left_alone(self):
        asked = []

        def free(_registry, _root, _log, *, paths, machine=None):
            asked.append(machine.id if machine else "home")
            if machine:
                raise OSError("no answer")

        with patch("ctl.drives.disk_cleanup.free_up", side_effect=free):
            disk_cleanup.clean(self.registry, ROOT, lambda _line: None, paths=self.paths)
            self.state.set_machine_state("power-pc", "asleep", now=machines.now())
            disk_cleanup.clean(self.registry, ROOT, lambda _line: None, paths=self.paths)
        self.assertEqual(asked, ["home", "power-pc", "home"])


if __name__ == "__main__":
    unittest.main()
