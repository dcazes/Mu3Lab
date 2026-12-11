import base64
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ctl.home import voice
from ctl.home.app_widgets import WidgetError
from ctl.host.runtime import RuntimePaths


def _part(text: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))


class TalkTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))

    def _env(self, text: str) -> None:
        env = self.paths.projects / "livekit" / ".env"
        env.parent.mkdir(parents=True)
        env.write_text(text)

    def test_the_token_names_the_signed_in_person_and_asks_for_the_agent(self) -> None:
        self._env("LIVEKIT_API_KEY=key\nLIVEKIT_API_SECRET=secret\nMU3LAB_LIVEKIT_PUBLIC_URL=wss://home:8477\n")
        details = voice.talk_token("Sam@Example.com", "Sam", paths=self.paths)
        header, body, signature = details["token"].split(".")
        claims = _part(body)
        self.assertEqual(claims["sub"], "sam@example.com")
        self.assertEqual(claims["attributes"], {"mu3lab.email": "sam@example.com"})
        self.assertEqual(claims["video"]["room"], details["room"])
        self.assertFalse(claims["video"]["canUpdateOwnMetadata"])
        self.assertEqual(claims["roomConfig"], {"agents": [{"agentName": "mu3lab-agent"}]})
        expected = hmac.new(b"secret", f"{header}.{body}".encode(), hashlib.sha256).digest()
        self.assertEqual(base64.urlsafe_b64encode(expected).rstrip(b"=").decode(), signature)
        self.assertEqual(details["server_url"], "wss://home:8477")

    def test_no_voice_app_no_token(self) -> None:
        with self.assertRaises(WidgetError):
            voice.talk_token("sam@example.com", "Sam", paths=self.paths)


class TranscribeTests(unittest.TestCase):
    def test_the_recording_goes_to_the_speech_model(self) -> None:
        proxy = SimpleNamespace(manifest=SimpleNamespace(name="LiteLLM"))
        reply = mock.Mock(is_success=True, json=lambda: {"text": " Buy milk. "})
        with (
            mock.patch.object(voice, "model_proxy", return_value=(proxy, "http://127.0.0.1:4000", "master")),
            mock.patch.object(voice.httpx, "post", return_value=reply) as post,
        ):
            self.assertEqual(voice.transcribe(b"abc", "audio/webm", uid="u1"), "Buy milk.")
        self.assertEqual(post.call_args.kwargs["data"]["model"], "mu3lab-stt")
        self.assertEqual(post.call_args.kwargs["files"]["file"][2], "audio/webm")

    def test_an_empty_recording_is_refused(self) -> None:
        with self.assertRaises(WidgetError):
            voice.transcribe(b"", "audio/webm", uid="u1")


if __name__ == "__main__":
    unittest.main()
