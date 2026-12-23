"""An app keeps its CPU or GPU build until the owner switches it, and a failed switch puts it back."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctl.catalog.registry import load
from ctl.engine.hooks import StepFailed
from ctl.host import compute
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_releases, compose_settings, compute_switch

ROOT = Path(__file__).resolve().parents[1]


class ComputeSwitchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths(Path(temp.name))
        self.immich = load().get("immich")
        (self.paths.projects / "immich").mkdir(parents=True)
        # Installed on the CPU build, before the computer got a graphics card.
        app_releases.write("immich", app_releases.approved(self.immich, ROOT, "cpu"), self.paths)
        self.stack = [
            patch("ctl.lifecycle.compute_switch.resolved_mode", return_value="nvidia"),
            patch("ctl.host.compute.resolved_mode", return_value="nvidia"),
            patch("ctl.lifecycle.app_releases.download"),
        ]
        for item in self.stack:
            item.start()
            self.addCleanup(item.stop)

    def switch(self, started=(True, ""), running=True, settings=""):
        with (
            patch("ctl.lifecycle.compute_switch.app_control.start", return_value=started) as start,
            patch("ctl.lifecycle.compute_switch._after_start", return_value=settings) as self.after_start,
        ):
            detail = compute_switch.switch(
                self.immich, ROOT, lambda _line: None, lambda *_args: None, running=running, paths=self.paths
            )
        return detail, start

    def test_a_new_compute_mode_is_offered_not_applied(self):
        project = self.paths.projects / "immich"
        self.assertEqual(compute.app_mode(project, True), "cpu")
        self.assertEqual(compose_settings.compose_overrides("immich", project), [])
        self.assertEqual(compute_switch.info(self.immich, ROOT, self.paths), {"running": "cpu", "wanted": "nvidia"})

    def test_switching_records_the_gpu_build_and_restarts(self):
        detail, start = self.switch()
        start.assert_called_once()
        self.assertIn("NVIDIA GPU version", detail)
        self.assertEqual(app_releases.installed(self.immich, ROOT, self.paths).variant, "nvidia")
        self.assertIn("-cuda@", app_releases.installed(self.immich, ROOT, self.paths).images["immich-machine-learning"])

    def test_a_build_that_does_not_start_is_put_back(self):
        with self.assertRaises(compute_switch.SwitchFailed) as failed:
            self.switch(started=(False, "no GPU visible"))
        self.assertEqual(failed.exception.code, "compute_switch_rolled_back")
        self.assertEqual(app_releases.installed(self.immich, ROOT, self.paths).variant, "cpu")

    def test_the_new_build_gets_the_apps_own_settings_again(self):
        # Jellyfin keeps its video engine and the codecs it hands to the card in its own settings, which
        # only its after-start setup writes: a switch that skipped it left the CPU build's choices behind.
        self.switch()
        self.after_start.assert_called_once()
        self.assertIs(self.after_start.call_args.args[0], self.immich)

    def test_settings_that_cannot_be_put_back_are_reported_not_rolled_back(self):
        detail, _start = self.switch(settings="Jellyfin did not answer /System/Configuration.")
        self.assertIn("could not put its settings back", detail)
        self.assertIn("Jellyfin did not answer", detail)
        self.assertEqual(app_releases.installed(self.immich, ROOT, self.paths).variant, "nvidia")

    def test_no_settings_are_put_back_while_the_app_is_stopped_or_rolled_back(self):
        detail, start = self.switch(running=False)
        start.assert_not_called()
        self.after_start.assert_not_called()
        self.assertIn("when you start it", detail)
        app_releases.write("immich", app_releases.approved(self.immich, ROOT, "cpu"), self.paths)
        with self.assertRaises(compute_switch.SwitchFailed):
            self.switch(started=(False, "no GPU visible"))
        self.after_start.assert_not_called()

    def test_the_after_start_setup_is_the_apps_own_hook(self):
        hooks = MagicMock()
        with (
            patch("ctl.engine.hooks.load_app_hooks", return_value=hooks) as loaded,
            patch("ctl.engine.install.context", return_value="the context") as context,
            patch("ctl.engine.service_state.tailnet_dns_name", return_value="home.example.ts.net"),
        ):
            self.assertEqual(compute_switch._after_start(self.immich, print, print, self.paths), "")
            hooks.after_healthy.side_effect = StepFailed("configure_application", "x", "Jellyfin refused it.")
            self.assertEqual(compute_switch._after_start(self.immich, print, print, self.paths), "Jellyfin refused it.")
        self.assertEqual(loaded.call_args.args[0].id, "immich")
        self.assertEqual(context.call_args.args[0].id, "immich")
        hooks.after_healthy.assert_called_with("the context")

    def test_a_switch_runs_the_apps_after_start_hook(self):
        hooks = MagicMock()
        with (
            patch("ctl.lifecycle.compute_switch.app_control.start", return_value=(True, "")),
            patch("ctl.engine.hooks.load_app_hooks", return_value=hooks),
            patch("ctl.engine.install.context", return_value="the context"),
            patch("ctl.engine.service_state.tailnet_dns_name", return_value="home.example.ts.net"),
        ):
            compute_switch.switch(self.immich, ROOT, print, lambda *_args: None, running=True, paths=self.paths)
        hooks.after_healthy.assert_called_once_with("the context")

    def test_apps_without_a_gpu_build_have_nothing_to_switch(self):
        self.assertIsNone(compute_switch.info(load().get("mealie"), ROOT, self.paths))


if __name__ == "__main__":
    unittest.main()
