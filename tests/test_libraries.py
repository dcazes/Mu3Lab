"""Libraries on another drive: every app that binds one (or a folder around it) is pointed at its new place."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from ctl.drives import libraries
from ctl.drives.libraries import Library
from ctl.engine.compose import LIBRARIES_FILE, Compose
from ctl.host.runtime import RuntimePaths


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
