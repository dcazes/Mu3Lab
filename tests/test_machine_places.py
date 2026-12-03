"""An app's images, data and libraries are worked on where the app runs (docs/multi-machine-plan.md, 7.3).

With one machine every Docker command is the one Mu3Lab ran before it knew about machines. With
an app placed on another machine, its image downloads, its data deletion and its library steps go
to that machine's Docker. Docker is never run: each command is recorded where it would start.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ctl.catalog.registry import load
from ctl.drives import libraries
from ctl.drives.libraries import Library
from ctl.engine import image_fetch, update_downloads
from ctl.engine.download_manager import DownloadManager
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.install import images as install_images
from ctl.lifecycle import app_releases, uninstall
from ctl.machines import registry
from ctl.store import db
from ctl.store.control_state import ControlState
from tests.support import runtime_paths

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-02T10:00:00+00:00"
PINNED = "ollama/ollama:1@sha256:" + "a" * 64
ELSEWHERE = ["docker", "--context", "mu3lab-power"]


class MachineCase(unittest.TestCase):
    """A state database with a home machine, Docker recorded, and the Compose resolver reading it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir()
        self.state = ControlState(db.database(self.paths))
        with patch("ctl.machines.registry.socket.gethostname", return_value="home-box"):
            registry.ensure_home(self.paths)
        self.commands: list[list[str]] = []
        self.answers: dict[str, int] = {}
        resolve = lambda projdir: registry.context_for_project(projdir, self.paths)  # noqa: E731
        for patcher in (
            patch.object(actions, "context_resolver", resolve),
            patch("ctl.host.preflight._live_group_names", return_value=["docker"]),
            patch.object(actions.privilege, "_exec", side_effect=self.docker_exec),
            patch.object(actions.process, "run", side_effect=self.docker_run),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_power_pc(self) -> None:
        with db.connect(self.state.database) as conn:
            conn.execute(
                "INSERT INTO machines (id, name, role, state, state_since, created_at, updated_at)"
                " VALUES ('power', 'Power PC', 'helper', 'on', ?, ?, ?)",
                (NOW, NOW, NOW),
            )

    def place_on_power_pc(self, app_id: str) -> None:
        self.add_power_pc()
        self.state.place_app(app_id, "power", None)

    def answer(self, argv: list[str]) -> int:
        """The exit code for a recorded command: by its Docker verb (``image``, ``pull``...), else 0."""
        verb = next(word for word in argv[1:] if not word.startswith("-") and not word.startswith("mu3lab-"))
        return self.answers.get(verb, 0)

    def docker_exec(self, argv, timeout=None, env=None):
        self.commands.append(list(argv))
        return self.answer(argv), ""

    def docker_run(self, argv, **_kwargs):
        self.commands.append(list(argv))
        return SimpleNamespace(status="exited", returncode=self.answer(argv), output="", stderr="")


class ImageDownloadTests(MachineCase):
    def update_fetch(self) -> list[str | None]:
        """An update's download that Docker lacks and the fast fetch can't finish; returns the fetch's contexts."""
        self.answers["image"] = 1
        contexts: list[str | None] = []

        def fast_fetch(*_args, context=None, **_kwargs):
            contexts.append(context)
            raise image_fetch.FetchError("registry unreachable")

        with patch.object(update_downloads.image_fetch, "fetch_images", side_effect=fast_fetch):
            update_downloads.fetch("ollama", "job-1", (PINNED,), lambda _line: None, threading.Event())
        return contexts

    def test_an_update_download_on_home_runs_the_same_commands_as_before(self):
        self.assertEqual(self.update_fetch(), ["default"])
        inspect = ["docker", "image", "inspect", "--format", "{{.Id}}", PINNED]
        self.assertEqual(self.commands, [inspect, inspect, ["docker", "pull", PINNED]])

    def test_an_update_download_goes_to_the_apps_machine(self):
        self.place_on_power_pc("ollama")
        self.assertEqual(self.update_fetch(), ["mu3lab-power"])
        inspect = [*ELSEWHERE, "image", "inspect", "--format", "{{.Id}}", PINNED]
        self.assertEqual(self.commands, [inspect, inspect, [*ELSEWHERE, "pull", PINNED]])

    def test_an_image_the_apps_machine_holds_is_not_downloaded_again(self):
        self.place_on_power_pc("ollama")
        with tempfile.TemporaryDirectory() as cache:
            result = image_fetch.fetch_images([PINNED], Path(cache), lambda _line: None, context="mu3lab-power")
        self.assertEqual(result.images, 0)
        self.assertEqual(self.commands, [[*ELSEWHERE, "image", "inspect", "--format", "{{.Id}}", PINNED]])

    def test_a_fetched_image_loads_into_the_target_machines_docker(self):
        plan = image_fetch.ImagePlan(image_fetch.parse_ref(PINNED), b"", "", "", None, "", "", b"", [])
        with tempfile.TemporaryDirectory() as cache:
            store = image_fetch.BlobStore(Path(cache))
            for context, docker in ((None, ["docker"]), ("mu3lab-power", ELSEWHERE)):
                with self.subTest(context):
                    self.commands.clear()
                    self.assertTrue(image_fetch.load_image(plan, store, lambda _line: None, context=context))
                    self.assertEqual(
                        self.commands,
                        [[*docker, "load"], [*docker, "image", "inspect", "--format", "{{.Id}}", PINNED]],
                    )

    def manager_fetch_context(self) -> str | None:
        seen: list[str | None] = []
        manager = DownloadManager(
            Mock(),
            Mock(),
            None,
            self.paths.state / "image-cache",
            lambda _line: None,
            images_for=lambda app: [app],
            fetch=lambda *_args, context=None, **_kwargs: seen.append(context),
        )
        manager._download({"batch_id": "batch", "ordinal": 0, "service_id": "ollama"}, threading.Event())
        return seen[0]

    def test_an_install_batch_downloads_for_the_apps_machine(self):
        self.assertEqual(self.manager_fetch_context(), "default")
        self.place_on_power_pc("ollama")
        self.assertEqual(self.manager_fetch_context(), "mu3lab-power")

    def test_a_release_download_asks_and_pulls_on_the_machine_it_names(self):
        self.answers["image"] = 1
        app_releases.download({"app": PINNED}, lambda _line: None)
        app_releases.download({"app": PINNED}, lambda _line: None, context="mu3lab-power")
        self.assertEqual(
            self.commands,
            [
                ["docker", "image", "inspect", PINNED],
                ["docker", "pull", PINNED],
                [*ELSEWHERE, "image", "inspect", PINNED],
                [*ELSEWHERE, "pull", PINNED],
            ],
        )

    def test_the_installer_checks_an_installed_core_apps_images_on_its_machine(self):
        self.state.set_installation("ollama", "running")
        self.place_on_power_pc("ollama")
        with patch("ctl.store.control_state.ControlState.runtime", return_value=self.state):
            found = install_images.core_images()
        contexts = {name: context for name, _image, context in found}
        self.assertEqual(contexts["Ollama"], "mu3lab-power")
        self.assertEqual(contexts["Authentik"], "default")
        image = next(image for name, image, _context in found if name == "Ollama")
        install_images._image_present(image, "mu3lab-power")
        self.assertEqual(self.commands, [[*ELSEWHERE, "image", "inspect", image]])


class UninstallTests(MachineCase):
    def delete(self, folders: list[Path], context: str | None) -> tuple[bool, str]:
        with runtime_paths(self.paths):
            return uninstall.delete_data(folders, ROOT, lambda _line: None, context=context)

    def test_on_home_only_folders_that_exist_are_deleted_and_checked_again(self):
        (self.paths.data / "immich").mkdir(parents=True)
        ok, detail = self.delete([self.paths.data / "immich", self.paths.data / "gone"], None)
        self.assertFalse(ok)  # nothing really deleted it, and home's disk says so
        self.assertIn("immich", detail)
        run = self.commands[0]
        self.assertEqual(run[:2], ["docker", "run"])
        self.assertEqual(run[run.index("-rf") :], ["-rf", "--", "/mu3lab-data/immich"])

    def test_on_another_machine_every_folder_is_deleted_there_and_dockers_answer_counts(self):
        ok, detail = self.delete(
            [self.paths.data / "immich", self.paths.data / "immich" / ".." / "gone"], "mu3lab-power"
        )
        self.assertTrue(ok, detail)
        run = self.commands[0]
        self.assertEqual(run[:4], [*ELSEWHERE, "run"])
        self.assertIn(f"{self.paths.data}:/mu3lab-data", run)
        self.assertEqual(run[run.index("-rf") :], ["-rf", "--", "/mu3lab-data/immich", "/mu3lab-data/gone"])

    def test_on_another_machine_a_folder_outside_the_data_root_is_still_refused(self):
        ok, detail = self.delete([self.paths.data / ".." / "state"], "mu3lab-power")
        self.assertFalse(ok)
        self.assertIn("outside", detail)
        self.assertEqual(self.commands, [])

    def test_uninstalling_an_app_on_another_machine_deletes_its_data_and_images_there(self):
        self.place_on_power_pc("nextcloud")
        project = self.paths.projects / "nextcloud"
        project.mkdir(parents=True)
        (project / "docker-compose.yml").write_text("services: {}\n")
        with (
            runtime_paths(self.paths),
            patch.object(uninstall, "_release_chat_connectors", return_value=True),
            patch.object(uninstall, "_disconnect_calendars"),
            patch.object(uninstall, "_remove_sign_in"),
            patch.object(uninstall.actions, "compose_image_list", return_value=(0, ["nextcloud:33"])),
            patch.object(uninstall.actions, "compose_down", return_value=(0, "")),
            patch("ctl.engine.routes.withdraw", return_value=(True, "removed")),
            patch.object(uninstall, "_connector_projects", return_value=[]),
            patch.object(uninstall.agent_client, "AgentClient") as agent,
            patch.object(uninstall.link, "refresh_all") as refresh,
        ):
            ok, _stage, detail = uninstall.uninstall_application(
                load().get("nextcloud"), load(), ROOT, lambda _line: None, lambda *_args: None, delete=True
            )
        self.assertTrue(ok, detail)
        self.assertEqual(self.commands[0][:4], [*ELSEWHERE, "run"])
        self.assertEqual(self.commands[-1], [*ELSEWHERE, "image", "rm", "nextcloud:33"])
        # Then its project goes from the machine, its placement is forgotten and the links are tidied.
        agent.return_value.delete_project.assert_called_once_with("nextcloud")
        self.assertIsNone(self.state.placed_on("nextcloud"))
        refresh.assert_called_once()


class LibraryTests(MachineCase):
    def setUp(self) -> None:
        super().setUp()
        self.movies = Library("media-movies", "Movies", self.paths.media / "movies", ("jellyfin",))
        self.old = self.paths.root / "old-movies"
        self.old.mkdir()
        patcher = patch.object(libraries, "catalog", return_value=[self.movies])
        patcher.start()
        self.addCleanup(patcher.stop)

    def delete_old_copy(self, place: dict) -> dict:
        """Delete the kept old copy of a library recorded as ``place``; returns the records after."""
        record = {**place, "old": [{"path": str(self.old), "drive_name": "the main drive", "moved_at": NOW}]}
        (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({self.movies.id: record}))
        libraries.delete_old(self.movies.id, str(self.old), lambda _line: None, self.paths)
        return libraries.locations(self.paths)

    def test_a_library_recorded_without_a_machine_is_worked_on_at_home(self):
        self.assertEqual(self.delete_old_copy({}), {})
        mover = ["docker", "compose", "-f", str(libraries.MOVER), "run"]
        self.assertEqual([command[:5] for command in self.commands], [mover, mover])

    def test_a_library_on_another_machine_is_worked_on_there_and_keeps_its_machine(self):
        self.add_power_pc()
        with patch.object(libraries.transfer, "size", return_value=10):  # the folder is there, on the other machine
            self.assertEqual(
                self.delete_old_copy({"machine": "power"}), {self.movies.id: {"machine": "power", "old": []}}
            )
        mover = [*ELSEWHERE, "compose", "-f", str(libraries.MOVER), "run"]
        self.assertEqual([command[:7] for command in self.commands], [mover, mover])


if __name__ == "__main__":
    unittest.main()
