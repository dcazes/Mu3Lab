"""Libraries on another drive: every app that binds one (or a folder around it) is pointed at its new place."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml

from ctl.drives import libraries
from ctl.drives.libraries import Library
from ctl.engine.compose import LIBRARIES_FILE, Compose
from ctl.host import job_guard
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control
from ctl.store.control_state import ControlState


class ParsingTests(unittest.TestCase):
    def test_defaults_with_colons_stay_in_the_source(self):
        self.assertEqual(
            libraries._split("${MU3LAB_DATA_ROOT:-/srv/mu3lab/data}/immich/library:/data:ro"),
            ("${MU3LAB_DATA_ROOT:-/srv/mu3lab/data}/immich/library", "/data", "ro"),
        )
        self.assertEqual(libraries._split("./config.json:/config.json"), ("./config.json", "/config.json", ""))

    def test_variables_resolve_from_the_project_settings(self):
        env = {"MU3LAB_MEDIA_ROOT": "/srv/mu3lab/media"}
        self.assertEqual(libraries._resolve("${MU3LAB_MEDIA_ROOT:?required}", env), "/srv/mu3lab/media")
        self.assertEqual(libraries._resolve("${MU3LAB_DATA_ROOT:-/srv/mu3lab/data}/x", env), "/srv/mu3lab/data/x")


class OverrideTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.project = self.paths.projects / "media-app"
        self.project.mkdir(parents=True)
        (self.project / ".env").write_text(
            f"MU3LAB_MEDIA_ROOT={self.paths.media}\nMU3LAB_DATA_ROOT={self.paths.data}\n"
        )
        compose = {
            "services": {
                "app": {
                    "image": "x",
                    "volumes": [
                        "${MU3LAB_MEDIA_ROOT:?required}:/media",
                        "${MU3LAB_DATA_ROOT:-/srv/mu3lab/data}/media-app/config:/config",
                    ],
                },
                "viewer": {"image": "y", "volumes": ["${MU3LAB_MEDIA_ROOT:?required}/movies:/movies:ro"]},
                "inside": {"image": "z", "volumes": ["${MU3LAB_MEDIA_ROOT:?required}/movies/new:/incoming"]},
            }
        }
        (self.project / "docker-compose.yml").write_text(yaml.safe_dump(compose))
        self.movies = Library("media-movies", "Movies", self.paths.media / "movies", ("jellyfin",))
        self.moved = {self.movies: Path("/mnt/big/mu3lab-libraries/media-movies")}

    def mounts(self):
        with patch("ctl.drives.libraries.compute.recorded_mode", return_value="cpu"):
            return libraries._mounts(self.project, self.moved)

    def test_a_folder_around_the_library_gets_the_library_bound_inside_it(self):
        (app,) = self.mounts()["app"]
        self.assertEqual(
            (app["source"], app["target"], app["read_only"]), (str(self.moved[self.movies]), "/media/movies", False)
        )
        # A missing drive stops the app instead of filling an empty folder on the main drive.
        self.assertEqual(app["bind"], {"create_host_path": False})

    def test_the_library_itself_is_replaced_and_stays_read_only(self):
        (viewer,) = self.mounts()["viewer"]
        self.assertEqual((viewer["target"], viewer["read_only"]), ("/movies", True))

    def test_a_folder_inside_the_library_follows_it(self):
        (inside,) = self.mounts()["inside"]
        self.assertEqual(
            (inside["source"], inside["target"]), ("/mnt/big/mu3lab-libraries/media-movies/new", "/incoming")
        )

    def test_an_unrelated_folder_is_left_alone(self):
        self.assertTrue(all(mount["target"] != "/config" for mounts in self.mounts().values() for mount in mounts))

    def test_the_override_is_written_once_compose_uses_it_last_and_it_goes_when_moved_back(self):
        place = {"path": str(self.moved[self.movies]), "marker": "m"}
        with (
            patch("ctl.drives.libraries.catalog", return_value=[self.movies]),
            patch("ctl.drives.libraries.compute.recorded_mode", return_value="cpu"),
        ):
            (self.paths.state).mkdir(parents=True, exist_ok=True)
            (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({self.movies.id: place}))
            self.assertTrue(libraries.write_override(self.project, self.paths))
            self.assertFalse(libraries.write_override(self.project, self.paths))
            files = Compose(self.project).files()
            self.assertEqual(files[-1].name, LIBRARIES_FILE)
            (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({self.movies.id: {"old": []}}))
            self.assertTrue(libraries.write_override(self.project, self.paths))
            self.assertFalse((self.project / LIBRARIES_FILE).exists())

    def write_places(self, record: dict) -> None:
        self.paths.state.mkdir(parents=True, exist_ok=True)
        (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({self.movies.id: record}))

    def override(self, **options) -> bool:
        with (
            patch("ctl.drives.libraries.catalog", return_value=[self.movies]),
            patch("ctl.drives.libraries.compute.recorded_mode", return_value="cpu"),
            patch("ctl.drives.libraries._home_id", return_value="home"),
        ):
            return libraries.write_override(self.project, self.paths, **options)

    def test_an_app_binds_only_the_libraries_on_its_own_machine(self):
        self.write_places({"machine": "power-pc", "path": "/mnt/big/mu3lab-libraries/media-movies", "marker": "m"})
        self.assertFalse(self.override(machine_id="home"))  # a drive another computer has can't be bound here
        self.assertTrue(self.override(machine_id="power-pc"))
        self.assertIn("/mnt/big/mu3lab-libraries/media-movies", (self.project / LIBRARIES_FILE).read_text())

    def test_a_planned_place_is_bound_before_the_record_changes(self):
        place = Path("/mnt/big/mu3lab-libraries/media-movies")
        self.assertTrue(self.override(machine_id="power-pc", planned={self.movies.id: place}))
        self.assertIn(str(place), (self.project / LIBRARIES_FILE).read_text())
        # Planned at the default place: nothing to bind, whatever the record says now.
        self.write_places({"path": "/mnt/old", "marker": "m"})
        self.assertTrue(self.override(machine_id="home", planned={self.movies.id: None}))
        self.assertFalse((self.project / LIBRARIES_FILE).exists())

    def test_a_library_on_another_machine_is_not_missing_from_here(self):
        self.write_places({"machine": "power-pc", "path": "/mnt/big/x", "marker": "m"})
        with patch("ctl.drives.libraries._home_id", return_value="home"):
            self.assertFalse(libraries.missing(self.movies, self.paths))

    def test_a_move_to_another_machine_records_where_it_went_and_keeps_the_old_folder(self):
        places = {self.movies.id: {"path": "/mnt/old", "drive_name": "Old", "old": [{"path": "/mnt/older"}]}}
        home = MagicMock(id="home", is_home=True)
        power = MagicMock(id="power-pc", is_home=False)
        libraries.relocate(
            places,
            self.movies,
            source=home,
            old=Path("/mnt/old"),
            target=power,
            new=Path("/mnt/big/mu3lab-libraries/media-movies"),
            drive={"id": "/mnt/big", "name": "Big"},
            marker="m1",
        )
        record = places[self.movies.id]
        self.assertEqual(
            (record["machine"], record["path"], record["drive_name"]),
            ("power-pc", "/mnt/big/mu3lab-libraries/media-movies", "Big"),
        )
        self.assertEqual(
            [(item["path"], item["machine"], item.get("drive_name")) for item in record["old"]],
            [("/mnt/older", "home", None), ("/mnt/old", "home", "Old")],
        )

    def test_moving_back_to_a_folder_that_was_an_old_copy_there_takes_it_off_the_list(self):
        places = {
            self.movies.id: {
                "machine": "power-pc",
                "path": "/mnt/big/x",
                "old": [{"path": str(self.movies.default), "machine": "home"}],
            }
        }
        home = MagicMock(id="home", is_home=True)
        power = MagicMock(id="power-pc", is_home=False)
        libraries.relocate(
            places,
            self.movies,
            source=power,
            old=Path("/mnt/big/x"),
            target=home,
            new=self.movies.default,
            drive={"id": "main", "name": "Main drive"},
            marker="",
        )
        record = places[self.movies.id]
        self.assertNotIn("machine", record)  # home needs none
        self.assertNotIn("path", record)  # it is at its default place
        self.assertEqual([item["path"] for item in record["old"]], ["/mnt/big/x"])

    def test_a_failure_or_a_pause_after_its_apps_stopped_starts_them_again(self):
        self.movies.default.mkdir(parents=True)
        self.write_places({})
        app = SimpleNamespace(id="media-app", name="Media")
        drive = {"id": "/mnt/big", "name": "Big", "path": "/mnt/big", "state": "ok", "free_bytes": 10**13}
        calls: list[str] = []
        for failure, raised in (
            (libraries.LibraryError("no space"), libraries.LibraryError),
            (job_guard.JobInterrupted(job_guard.CANCELLED), job_guard.JobInterrupted),
        ):
            calls.clear()
            with (
                patch.object(libraries, "catalog", return_value=[self.movies]),
                patch.object(libraries, "_home_id", return_value="home"),
                patch.object(libraries.storage, "drives", return_value=[drive]),
                patch.object(libraries, "size", return_value=5),
                patch.object(libraries, "users", return_value=["media-app"]),
                patch.object(libraries, "_running", return_value=True),
                patch.object(ControlState, "runtime", return_value=None),
                patch(
                    "ctl.catalog.registry.load",
                    return_value=SimpleNamespace(catalog={"media-app"}, get=lambda _id: app),
                ),
                patch.object(app_control, "stop", side_effect=lambda *_a: calls.append("stop")),
                patch.object(app_control, "start", side_effect=lambda *_a: calls.append("start") or (True, "")),
                patch.object(libraries.transfer, "copy", side_effect=lambda *_a, **_k: calls.append("copy")),
                patch.object(libraries.transfer, "check", side_effect=lambda *_a, **_k: calls.append("check") or 7.0),
                patch.object(libraries.transfer, "compare", side_effect=failure) as compare,
                self.assertRaises(raised),
            ):
                libraries.move(self.movies.id, "/mnt/big", Path("."), lambda _line: None, self.paths)
            self.assertEqual(calls, ["copy", "check", "stop", "copy", "start"])
            self.assertEqual(compare.call_args.kwargs["since"], 7.0)
            self.assertEqual(libraries.locations(self.paths), {self.movies.id: {}})

    def test_a_library_whose_marker_is_gone_counts_as_missing(self):
        drive = Path(self.paths.root) / "drive"
        drive.mkdir()
        (self.paths.state).mkdir(parents=True, exist_ok=True)
        (self.paths.state / libraries.LOCATIONS).write_text(
            json.dumps({self.movies.id: {"path": str(drive), "marker": "abc"}})
        )
        self.assertTrue(libraries.missing(self.movies, self.paths))
        (drive / libraries.MARKER).write_text("abc\n")
        self.assertFalse(libraries.missing(self.movies, self.paths))
