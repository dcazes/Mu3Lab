"""The household's voice assistant settings and the file the agent reads (ctl/ai/voice_settings.py)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.ai import voice_settings
from ctl.host.runtime import RuntimePaths
from ctl.store import records


class VoiceSettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = RuntimePaths(Path(tmp.name))
        self.paths.state.mkdir(parents=True)
        (self.paths.projects / "livekit").mkdir(parents=True)
        self.folder = self.paths.projects / "livekit" / "voice-tools"
        for patcher in (
            patch("ctl.ai.voice_tools.app", return_value=SimpleNamespace(id="livekit")),
            patch("ctl.ai.voice_settings.search_installed", return_value=False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def agent_file(self) -> dict:
        return json.loads((self.folder / voice_settings.FILE).read_text())

    def test_defaults_until_an_administrator_chooses(self):
        chosen = voice_settings.get(self.paths)
        self.assertEqual(chosen["responsiveness"], "balanced")
        self.assertTrue(chosen["interruptions"])
        self.assertTrue(chosen["search"])
        self.assertEqual(chosen["voice"], "")

    def test_choices_are_checked_before_anything_is_saved(self):
        with self.assertRaisesRegex(ValueError, "how quickly"):
            voice_settings.save({"responsiveness": "instant"}, "owner", lambda _line: None, self.paths)
        with self.assertRaisesRegex(ValueError, "voices listed"):
            voice_settings.save({"voice": "../../etc"}, "owner", lambda _line: None, self.paths)
        self.assertEqual(records.get(*voice_settings.SETTINGS, self.paths), {})

    def test_a_saved_choice_reaches_the_agent_without_a_restart(self):
        (self.folder).mkdir()
        (self.folder / voice_settings.OLD_FILE).write_text("{}")
        voice_settings.save({"responsiveness": "fast", "voice": "bm_george"}, "owner", lambda _line: None, self.paths)
        written = self.agent_file()
        self.assertEqual(written["responsiveness"], "fast")
        self.assertEqual(written["voice"], "bm_george")
        self.assertNotIn("engine", written)
        # The agent runs as its own user.
        self.assertEqual((self.folder / voice_settings.FILE).stat().st_mode & 0o777, 0o644)
        self.assertFalse((self.folder / voice_settings.OLD_FILE).exists())

    def test_the_wait_phrase_reaches_the_agent_and_can_be_switched_off(self):
        self.folder.mkdir()
        voice_settings.write(lambda _line: None, self.paths)
        self.assertEqual((self.agent_file()["wait_phrase"], self.agent_file()["wait_after"]), ("One moment.", 1.5))
        voice_settings.save(
            {"wait_phrase": "  Just a  second. ", "wait_after": 2}, "owner", lambda _line: None, self.paths
        )
        self.assertEqual((self.agent_file()["wait_phrase"], self.agent_file()["wait_after"]), ("Just a second.", 2.0))
        voice_settings.save({"wait_phrase": ""}, "owner", lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["wait_phrase"], "")
        with self.assertRaisesRegex(ValueError, "between"):
            voice_settings.save({"wait_after": 30}, "owner", lambda _line: None, self.paths)
        with self.assertRaisesRegex(ValueError, "under"):
            voice_settings.save({"wait_phrase": "x" * 81}, "owner", lambda _line: None, self.paths)

    def test_quiet_calls_end_after_the_chosen_wait_or_never(self):
        self.folder.mkdir()
        voice_settings.write(lambda _line: None, self.paths)
        self.assertEqual((self.agent_file()["silence_after"], self.agent_file()["silence_reasks"]), (30, 1))
        voice_settings.save({"silence_after": 120}, "owner", lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["silence_after"], 120)
        voice_settings.save({"silence_after": 0}, "owner", lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["silence_after"], 0)
        with self.assertRaisesRegex(ValueError, "between"):
            voice_settings.save({"silence_after": 5}, "owner", lambda _line: None, self.paths)

    def test_advanced_turn_timing_is_checked_and_zero_means_default(self):
        self.folder.mkdir()
        voice_settings.save(
            {"vad_silence": 0.5, "max_delay": 2.5, "eot_threshold": 0.2}, "owner", lambda _line: None, self.paths
        )
        written = self.agent_file()
        self.assertEqual((written["vad_silence"], written["max_delay"], written["eot_threshold"]), (0.5, 2.5, 0.2))
        voice_settings.save({"max_delay": 0, "eot_threshold": 0}, "owner", lambda _line: None, self.paths)
        self.assertEqual((self.agent_file()["max_delay"], self.agent_file()["eot_threshold"]), (0, 0))
        for bad in ({"min_delay": 0.1}, {"vad_silence": 0}, {"eot_threshold": 1.5}, {"interrupt_after": 5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                voice_settings.save(bad, "owner", lambda _line: None, self.paths)

    def test_hearing_is_whisper_until_a_streaming_model_is_chosen(self):
        self.folder.mkdir()
        voice_settings.write(lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["stt_engine"], "whisper")
        voice_settings.save({"stt_engine": "kroko"}, "owner", lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["stt_engine"], "kroko")
        with self.assertRaisesRegex(ValueError, "hears you"):
            voice_settings.save({"stt_engine": "deepgram"}, "owner", lambda _line: None, self.paths)

    def test_web_search_needs_the_searxng_app_and_the_switch(self):
        voice_settings.write(lambda _line: None, self.paths)
        self.assertEqual(self.agent_file()["search_url"], "")
        with patch("ctl.ai.voice_settings.search_installed", return_value=True):
            voice_settings.write(lambda _line: None, self.paths)
            self.assertEqual(self.agent_file()["search_url"], voice_settings.SEARCH_URL)
            voice_settings.save({"search": False}, "owner", lambda _line: None, self.paths)
            self.assertEqual(self.agent_file()["search_url"], "")

    def test_nothing_is_written_before_the_voice_app_is_installed(self):
        (self.paths.projects / "livekit").rmdir()
        self.assertFalse(voice_settings.write(lambda _line: None, self.paths))


if __name__ == "__main__":
    unittest.main()


class SpeechModelTests(unittest.TestCase):
    """Speaches' models: which are downloaded, and removing one it does not use."""

    STT = ("deepdml/faster-whisper-large-v3-turbo-ct2", "Systran/faster-whisper-small")
    TTS = ("speaches-ai/Kokoro-82M-v1.0-ONNX-int8", "speaches-ai/Kokoro-82M-v1.0-ONNX")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = RuntimePaths(Path(tmp.name))
        fields = [
            {"key": "stt_model", "value": self.STT[0], "options": list(self.STT)},
            {"key": "tts_model", "value": self.TTS[0], "options": list(self.TTS)},
        ]
        for patcher in (
            patch("ctl.ai.voice_settings._speech_app", return_value=SimpleNamespace(id="speaches")),
            patch("ctl.catalog.registry.load"),
            patch("ctl.catalog.service_config.read", return_value=fields),
            patch("ctl.chat.chat_ops.installed", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def download(self, model_id: str) -> Path:
        folder = voice_settings._speech_folder(model_id, self.paths)
        (folder / "snapshots" / "abc123").mkdir(parents=True)
        return folder

    def test_every_offered_speech_model_has_its_size_and_memory(self):
        import yaml

        manifest = yaml.safe_load((Path(__file__).resolve().parents[1] / "apps/speaches/app.yaml").read_text())
        fields = [field for field in manifest["configuration"] if field["key"] in {"stt_model", "tts_model"}]
        offered = {option for field in fields for option in field["options"]}
        self.assertTrue(offered)
        self.assertEqual(offered - set(voice_settings.SPEECH), set())

    def test_lists_which_are_downloaded_and_in_use(self):
        self.download(self.STT[0])
        self.download(self.TTS[1])
        # A download Speaches never finished has no snapshot yet.
        voice_settings._speech_folder(self.STT[1], self.paths).mkdir(parents=True)
        options = voice_settings.speech_models(self.paths)["stt"]["options"]
        self.assertEqual([(item["downloaded"], item["in_use"]) for item in options], [(True, True), (False, False)])
        tts = voice_settings.speech_models(self.paths)["tts"]["options"][1]
        self.assertEqual(
            (tts["name"], tts["precision"], tts["downloaded"], tts["in_use"]), ("Kokoro full", "32-bit", True, False)
        )

    def test_on_another_machine_the_models_are_read_and_removed_there(self):
        box = SimpleNamespace(is_home=False, state="on", context="mu3lab-box", name="Box", asleep=False)
        listed = [
            f"models--{self.STT[0].replace('/', '--')}/snapshots/abc123",
            f"models--{self.TTS[1].replace('/', '--')}/snapshots",  # nothing inside: a download that never finished
        ]
        with (
            patch("ctl.ai.local_models.machine_of", return_value=box),
            patch("ctl.drives.transfer.listing", return_value=listed) as listing,
        ):
            speech = voice_settings.speech_models(self.paths)
        self.assertEqual([item["downloaded"] for item in speech["stt"]["options"]], [True, False])
        self.assertEqual([item["downloaded"] for item in speech["tts"]["options"]], [False, False])
        self.assertEqual(speech["machine"], "Box")
        listing.assert_called_once_with(self.paths.data / "speaches" / "models", 3, context="mu3lab-box")  # read once
        with (
            patch("ctl.ai.local_models.machine_of", return_value=box),
            patch("ctl.drives.transfer.listing", return_value=listed),
            patch("ctl.lifecycle.uninstall.delete_data", return_value=(True, "")) as delete,
        ):
            voice_settings.remove_speech_model(self.STT[1], Path("."), print, self.paths)  # not downloaded: nothing
        delete.assert_not_called()

    def test_removing_a_model_deletes_it_on_the_machine_that_holds_it(self):
        box = SimpleNamespace(is_home=False, state="on", context="mu3lab-box", name="Box", asleep=False)
        listed = [f"models--{self.TTS[1].replace('/', '--')}/snapshots/abc123"]
        with (
            patch("ctl.ai.local_models.machine_of", return_value=box),
            patch("ctl.drives.transfer.listing", return_value=listed),
            patch("ctl.lifecycle.uninstall.delete_data", return_value=(True, "")) as delete,
        ):
            voice_settings.remove_speech_model(self.TTS[1], Path("."), print, self.paths)
        self.assertEqual(delete.call_args.kwargs, {"context": "mu3lab-box"})

    def test_removes_only_a_downloaded_model_speaches_does_not_use(self):
        unused = self.download(self.TTS[1])
        self.download(self.TTS[0])
        with patch("ctl.lifecycle.uninstall.delete_data", return_value=(True, "")) as delete:
            with self.assertRaisesRegex(ValueError, "in use"):
                voice_settings.remove_speech_model(self.TTS[0], Path("."), print, self.paths)
            with self.assertRaisesRegex(ValueError, "listed"):
                voice_settings.remove_speech_model("someone/else", Path("."), print, self.paths)
            self.assertIn(
                "not downloaded", voice_settings.remove_speech_model(self.STT[1], Path("."), print, self.paths)
            )
            delete.assert_not_called()
            self.assertIn(
                "Removed Kokoro full", voice_settings.remove_speech_model(self.TTS[1], Path("."), print, self.paths)
            )
        self.assertEqual(delete.call_args.args[0], [unused, unused.parent / ".locks" / unused.name])
