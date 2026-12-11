"""Quick Sync: an Intel video engine is found, reported, rendered for Jellyfin, and turned on in it."""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl.host import compute
from ctl.machines.registry import MachineFacts
from tests.test_machine_placement import machine
from tests.test_machine_render import FactsCase

ROOT = Path(__file__).resolve().parents[1]


def _drm(root: Path, node: str, driver: str) -> None:
    """A /sys/class/drm render node whose device uses ``driver``, and its /dev/dri file."""
    (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
    (root / "drm" / node / "device").mkdir(parents=True)
    (root / "drm" / node / "device" / "driver").symlink_to(root / "drivers" / driver)
    (root / "dev").mkdir(exist_ok=True)
    (root / "dev" / node).touch()


class DetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def found(self) -> str:
        return compute.intel_video(self.root / "drm", self.root / "dev")

    def test_an_intel_render_node_is_found(self) -> None:
        _drm(self.root, "renderD129", "i915")
        self.assertEqual(self.found(), str(self.root / "dev" / "renderD129"))

    def test_another_drivers_node_is_not_quick_sync(self) -> None:
        # A GeForce on the open nouveau driver has a render node too (the helper machine did).
        _drm(self.root, "renderD128", "nouveau")
        self.assertEqual(self.found(), "")

    def test_a_computer_with_no_render_node_has_none(self) -> None:
        self.assertEqual(self.found(), "")


class FactTests(unittest.TestCase):
    def test_only_a_render_node_is_kept_from_another_computers_report(self) -> None:
        self.assertEqual(
            MachineFacts.parse('{"video_device": "/dev/dri/renderD128"}').video_device, "/dev/dri/renderD128"
        )
        self.assertEqual(MachineFacts.parse('{"video_device": "/etc/shadow"}').video_device, "")
        self.assertEqual(MachineFacts.parse("{}").video_device, "")


class RenderTests(FactsCase):
    def test_a_machine_with_quick_sync_renders_its_device_and_intel(self) -> None:
        box = machine("box", "Box", facts={"video_device": "/dev/dri/renderD128"})
        self.assertEqual(self.facts(box).video_device, "/dev/dri/renderD128")

    def test_home_is_looked_at_directly(self) -> None:
        with patch.object(compute, "intel_video", return_value=""):
            self.assertEqual(self.facts().video_device, "")


def _hooks():
    spec = importlib.util.spec_from_file_location("jellyfin_hooks", ROOT / "apps" / "jellyfin" / "hooks.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JellyfinTests(unittest.TestCase):
    def encoding(self, accel: str) -> dict:
        hooks, sent = _hooks(), {}

        def call(_port, path, *, method="GET", data=None, token=""):
            if method == "POST":
                sent[path] = data
            return [] if path == "/Library/VirtualFolders" else {}

        with patch.object(hooks, "_call", call):
            hooks._configure(8096, "t", {"JELLYFIN_VIDEO_ACCEL": accel})
        return sent["/System/Configuration/encoding"]

    def test_intel_turns_on_quick_sync_on_the_mapped_device(self) -> None:
        encoding = self.encoding("intel")
        self.assertEqual((encoding["HardwareAccelerationType"], encoding["QsvDevice"]), ("qsv", "/dev/dri/renderD128"))
        self.assertNotIn("av1", encoding["HardwareDecodingCodecs"])

    def test_no_engine_converts_with_the_processor(self) -> None:
        self.assertEqual(self.encoding("none")["HardwareAccelerationType"], "none")

    def test_the_compose_file_maps_the_device_or_a_stand_in(self) -> None:
        text = (ROOT / "apps" / "jellyfin" / "docker-compose.yml").read_text()
        self.assertIn("${MU3LAB_VIDEO_DEVICE:-/dev/null}:/dev/dri/renderD128", text)


if __name__ == "__main__":
    unittest.main()
