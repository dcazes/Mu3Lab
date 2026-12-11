"""NVIDIA cards: Jellyfin hands AV1 to the card only when the card decodes AV1 (Ampere and later)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from ctl.engine.project import lookup_for
from ctl.host import compute
from tests.test_intel_video import _hooks
from tests.test_machine_placement import machine
from tests.test_machine_render import FactsCase

ROOT = Path(__file__).resolve().parents[1]


def encoding(card: str | None) -> dict:
    hooks, sent = _hooks(), {}

    def call(_port, path, *, method="GET", data=None, token=""):
        if method == "POST":
            sent[path] = data
        return [] if path == "/Library/VirtualFolders" else {}

    env = {"JELLYFIN_VIDEO_ACCEL": "nvenc"} | ({} if card is None else {"JELLYFIN_VIDEO_CARD": card})
    with patch.object(hooks, "_call", call):
        hooks._configure(8096, "t", env)
    return sent["/System/Configuration/encoding"]


class CodecTests(unittest.TestCase):
    def test_cards_without_av1_decoding_leave_av1_to_the_processor(self) -> None:
        # Pascal (this helper's card), Turing GeForce and workstation, and a card Mu3Lab could not name.
        for card in ("NVIDIA GeForce GTX 1060 6GB", "NVIDIA GeForce RTX 2080", "Quadro RTX 4000", "none", ""):
            with self.subTest(card=card):
                codecs = encoding(card)["HardwareDecodingCodecs"]
                self.assertNotIn("av1", codecs)
                self.assertIn("hevc", codecs)

    def test_ampere_and_later_decode_av1_on_the_card(self) -> None:
        for card in (
            "NVIDIA GeForce RTX 3060",
            "NVIDIA GeForce RTX 4090",
            "NVIDIA GeForce RTX 5070 Ti",
            "NVIDIA GeForce RTX 3070 Laptop GPU",
            "NVIDIA RTX A4000",
            "NVIDIA RTX 4000 Ada Generation",
        ):
            with self.subTest(card=card):
                self.assertIn("av1", encoding(card)["HardwareDecodingCodecs"])

    def test_an_older_render_without_the_card_is_safe(self) -> None:
        # A project rendered before JELLYFIN_VIDEO_CARD existed: no AV1 on the card, as for an unknown one.
        self.assertNotIn("av1", encoding(None)["HardwareDecodingCodecs"])

    def test_the_rest_of_the_nvidia_settings_are_unchanged(self) -> None:
        settings = encoding("NVIDIA GeForce GTX 1060 6GB")
        self.assertEqual(settings["HardwareAccelerationType"], "nvenc")
        self.assertTrue(settings["EnableHardwareEncoding"])


class CardNameTests(FactsCase):
    def test_another_machine_answers_with_the_card_it_reported(self) -> None:
        box = machine("box", "Box", facts={"gpu_kind": "nvidia", "gpu_name": "NVIDIA GeForce GTX 1060 6GB"})
        with patch.object(compute, "nvidia_card", side_effect=AssertionError("home's card")):
            self.assertEqual(self.facts(box).video_card, "NVIDIA GeForce GTX 1060 6GB")

    def test_home_is_looked_at_directly(self) -> None:
        with patch.object(compute, "nvidia_card", return_value="NVIDIA GeForce RTX 3060"):
            self.assertEqual(self.facts().video_card, "NVIDIA GeForce RTX 3060")

    def test_no_card_renders_none(self) -> None:
        with patch.object(compute, "nvidia_card", return_value=""):
            self.assertEqual(lookup_for(self.app, self.facts(), {})("video_card"), "none")

    def test_jellyfin_asks_for_it(self) -> None:
        env = yaml.safe_load((ROOT / "apps" / "jellyfin" / "app.yaml").read_text())["env"]
        self.assertEqual(env["JELLYFIN_VIDEO_CARD"], "{{video_card}}")


class NvidiaSmiTests(unittest.TestCase):
    def answer(self, returncode: int, stdout: str) -> str:
        done = SimpleNamespace(returncode=returncode, stdout=stdout)
        with patch.object(compute.process, "completed", return_value=done):
            return compute.nvidia_card()

    def test_the_first_cards_name(self) -> None:
        self.assertEqual(
            self.answer(0, "NVIDIA GeForce GTX 1060 6GB\nNVIDIA GeForce RTX 3060\n"), "NVIDIA GeForce GTX 1060 6GB"
        )

    def test_no_driver_or_no_card_is_empty(self) -> None:
        self.assertEqual(self.answer(9, ""), "")
        with patch.object(compute.process, "completed", side_effect=FileNotFoundError("nvidia-smi")):
            self.assertEqual(compute.nvidia_card(), "")
        with patch.object(compute.process, "completed", side_effect=subprocess.TimeoutExpired("nvidia-smi", 4)):
            self.assertEqual(compute.nvidia_card(), "")


if __name__ == "__main__":
    unittest.main()
