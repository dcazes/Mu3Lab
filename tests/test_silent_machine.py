"""A machine that is off costs nothing: commands for it fail at once, and the worker can always be stopped.

Found on the real machines (2026-12-24): each app on a silent machine held Mu3Lab up for as long as the network
takes to give up, so a takeover took minutes longer and stopping the worker ran into systemd's time limit.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl import worker
from ctl.engine import install
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.store.control_state import ControlState

NOW = "2026-12-24T03:00:00+00:00"


class SilentMachine(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.add_machine("box", "Box", NOW)
        self.context = registry.get("box", self.paths).context

    def test_only_a_machine_that_is_off_is_away(self) -> None:
        for state, away in (("on", False), ("waking", False), ("joining", False), ("offline", True), ("asleep", True)):
            with self.subTest(state):
                self.state.set_machine_state("box", state, now=NOW)
                self.assertEqual(bool(registry.away(self.context, self.paths)), away)
        self.assertIn("Box", registry.away(self.context, self.paths))
        self.assertEqual(registry.away("default", self.paths), "")
        self.assertEqual(registry.away("the-persons-own-context", self.paths), "")

    def test_a_command_for_it_is_not_even_tried(self) -> None:
        self.state.set_machine_state("box", "offline", now=NOW)
        quiet = lambda _line: None  # noqa: E731
        here, there = ["docker", "ps"], {"context": self.context}
        with (
            patch.object(actions, "machine_away", lambda context: registry.away(context, self.paths)),
            patch.object(actions, "_docker_invocation", side_effect=AssertionError("tried")),
        ):
            for name, answer in (
                ("docker_cmd", actions.docker_cmd(here, quiet, **there)),
                ("a Compose command", actions.docker_cmd(["docker", "--context", self.context, "compose"], quiet)),
                ("docker_cmd_stdin", actions.docker_cmd_stdin(here, "", quiet, **there)),
                ("docker_pipe", actions.docker_pipe(here, here, quiet, **there)),
                ("docker_cmd_stream", actions.docker_cmd_stream(here, quiet, **there)),
                ("docker_cmd_with_stdin", actions.docker_cmd_with_stdin(here, "", quiet, **there)),
            ):
                with self.subTest(name):
                    self.assertEqual(answer, (1, "Box isn't on."))
            with self.assertRaisesRegex(AssertionError, "tried"):
                actions.docker_cmd(here, quiet)  # this computer's own Docker

    def test_the_engine_says_which_machines_are_away(self) -> None:
        import ctl.engine

        self.assertIsNotNone(ctl.engine)
        self.assertIs(actions.machine_away, registry.away)

    def test_an_app_there_is_not_kept_up(self) -> None:
        """It was running when last seen: its upkeep waited minutes for an answer, and the worker with it."""
        app = SimpleNamespace(id="demo")
        self.state.set_installation("demo", "running", manifest_version="1")
        self.assertTrue(install.running(app, self.paths))  # on this computer
        self.state.place_app("demo", "box", None)
        for state, running in (("on", True), ("offline", False)):
            self.state.set_machine_state("box", state, now=NOW)
            self.assertEqual(install.running(app, self.paths), running)


class StoppingTheWorker(unittest.TestCase):
    def test_it_stops_between_two_apps(self) -> None:
        seen: list[str] = []
        with patch.object(install, "installed", side_effect=lambda app, _paths: bool(seen.append(app.id))):
            install.run_periodic(None, Path(), print, stopping=lambda: len(seen) == 2)  # type: ignore[arg-type]
        self.assertEqual(len(seen), 2)

    def test_it_stops_between_two_pieces_of_upkeep(self) -> None:
        upkeep, done = worker.Upkeep(), []
        upkeep.stopping = lambda: len(done) == 2
        with (
            patch.object(upkeep, "notice_events"),
            patch.object(worker, "_updates_waiting", return_value=False),
            patch.object(upkeep, "attempt", lambda what, _work: done.append(what)),
        ):
            upkeep.run(None)  # type: ignore[arg-type]
        self.assertEqual(len(done), 2)


if __name__ == "__main__":
    unittest.main()
