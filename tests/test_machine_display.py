from __future__ import annotations

import unittest
from typing import get_args

from ctl.api import models
from ctl.status import display
from ctl.status.display import projection

RUNNING = {"state": "running", "installation_state": "installed", "detail": ""}


class MachineDisplayTests(unittest.TestCase):
    def on(self, machine_state: str, item: dict = RUNNING) -> dict:
        return projection(item | {"machine": "power-pc", "machine_state": machine_state, "machine_name": "Power PC"})

    def test_an_app_on_a_machine_that_is_away_shows_the_machine_state(self):
        for machine_state, shown, reason in (
            ("asleep", "asleep", "Power PC is asleep."),
            ("going_to_sleep", "asleep", "Power PC is asleep."),
            ("waking", "asleep", "Power PC is waking up."),
            ("offline", "needs_attention", "Power PC isn't answering."),
        ):
            with self.subTest(machine_state):
                self.assertEqual(self.on(machine_state), {"display_state": shown, "reason": reason, "installed": True})

    def test_the_machine_wins_over_the_apps_own_last_observation(self):
        failed = {"state": "failed", "installation_state": "installed", "detail": "Exited with code 1."}
        self.assertEqual(self.on("asleep", failed)["display_state"], "asleep")
        self.assertEqual(self.on("asleep", failed)["reason"], "Power PC is asleep.")

    def test_an_app_that_is_not_installed_stays_not_installed(self):
        planned = {"state": "planned", "installation_state": "not_installed", "detail": ""}
        for machine_state in ("asleep", "waking", "offline"):
            with self.subTest(machine_state):
                self.assertEqual(self.on(machine_state, planned), projection(planned))
                self.assertEqual(self.on(machine_state, planned)["display_state"], "not_installed")

    def test_an_installed_app_an_unreachable_machine_cannot_see_is_not_shown_as_uninstalled(self):
        # Docker on that machine can't be asked, so the app reads as absent while home still holds its project.
        unseen = {"state": "planned", "installation_state": "partial", "detail": ""}
        self.assertEqual(self.on("offline", unseen)["display_state"], "needs_attention")
        self.assertEqual(self.on("asleep", unseen)["display_state"], "asleep")

    def test_an_app_a_job_is_working_on_shows_the_job(self):
        updating = {"state": "updating", "installation_state": "installed", "detail": "Updating."}
        self.assertEqual(self.on("asleep", updating), projection(updating))
        self.assertEqual(self.on("asleep", updating)["display_state"], "working")

    def test_an_app_on_a_machine_that_is_on_or_with_no_machine_is_shown_as_before(self):
        stopped = {"state": "stopped", "installation_state": "installed", "detail": "Stopped by an administrator."}
        for item in (RUNNING, stopped):
            with self.subTest(item["state"]):
                self.assertEqual(self.on("on", item), projection(item))
                self.assertEqual(
                    projection(item | {"machine": "", "machine_state": "", "machine_name": ""}), projection(item)
                )
        self.assertEqual(projection(stopped)["display_state"], "stopped")

    def test_the_api_offers_the_same_display_states(self):
        self.assertEqual(get_args(models.DisplayState), get_args(display.DisplayState))


if __name__ == "__main__":
    unittest.main()
