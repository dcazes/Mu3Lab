"""Speech on Home: speech to text (the Dictate widget) and a voice call with the assistant (Talk).

Dictate sends a short recording to the household's speech model (LiteLLM's ``mu3lab-stt``, served by
Speaches) and gets the words back. Talk gives the signed-in person a LiveKit room token like the
voice page's own (apps/livekit/voice-ui/token-route.ts): a new room, the person named in it from
their Mu3Lab sign-in (never from the browser), and the voice agent asked into it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any

import httpx

from ctl.catalog.platform_apps import by_capability
from ctl.home.app_widgets import WidgetError
from ctl.home.home_widgets import model_proxy
from ctl.host.runtime import RuntimePaths
from ctl.store.env_secrets import read_runtime_env

SPEECH_MODEL = "mu3lab-stt"
# About five minutes of speech from a browser recording.
MAX_AUDIO = 8 * 1024 * 1024
TRANSCRIBE_SECONDS = 120
VOICE_APP = "voice_assistant"  # the capability; the app is found by it
AGENT = "mu3lab-agent"
TOKEN_SECONDS = 15 * 60


def transcribe(audio: bytes, media_type: str, *, uid: str, paths: RuntimePaths | None = None) -> str:
    """The words in a recording, from the household's speech model."""
    if not audio:
        raise WidgetError("Nothing was recorded. Check the microphone and try again.")
    if len(audio) > MAX_AUDIO:
        raise WidgetError("That recording is too long; keep it to a few minutes.")
    proxy, base, master = model_proxy(paths)
    ending = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a", "audio/wav": "wav"}.get(media_type, "webm")
    try:
        response = httpx.post(
            f"{base}/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {master}"},
            data={"model": SPEECH_MODEL, "user": uid},
            files={"file": (f"speech.{ending}", audio, media_type)},
            timeout=TRANSCRIBE_SECONDS,
        )
    except httpx.TimeoutException:
        raise WidgetError("The speech model took too long. Try a shorter recording.") from None
    except httpx.HTTPError:
        raise WidgetError(f"{proxy.manifest.name} could not be reached; check that it is running in Apps.") from None
    if not response.is_success:
        raise WidgetError(
            f"The speech model did not answer (HTTP {response.status_code}). Check that Speaches is running in Apps."
        )
    try:
        text = str(response.json().get("text") or "").strip()
    except ValueError:
        text = ""
    if not text:
        raise WidgetError("No words were heard. Try again a little closer to the microphone.")
    return text


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def talk_token(email: str, name: str, *, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Where to join and a token for a new call with the voice assistant, naming this person."""
    if not email:
        raise WidgetError("Talking to the assistant needs a Mu3Lab sign-in with an email address.")
    try:
        app = by_capability(VOICE_APP)
    except (KeyError, ValueError):
        raise WidgetError("The voice assistant is not available on this server.") from None
    env = read_runtime_env((paths or RuntimePaths()).projects / app.id / ".env")
    key, secret, url = (
        env.get("LIVEKIT_API_KEY", ""),
        env.get("LIVEKIT_API_SECRET", ""),
        env.get("MU3LAB_LIVEKIT_PUBLIC_URL", ""),
    )
    if not key or not secret or not url:
        raise WidgetError("The voice assistant is not set up yet. Install LiveKit in Apps.")
    now = int(time.time())
    room = f"voice_{uuid.uuid4()}"
    email = email.strip().lower()
    claims = {
        "iss": key,
        "sub": email,
        "name": name or email.split("@")[0],
        "nbf": now - 10,
        "exp": now + TOKEN_SECONDS,
        "attributes": {"mu3lab.email": email},
        "video": {
            "room": room,
            "roomJoin": True,
            "canPublish": True,
            "canPublishData": True,
            "canSubscribe": True,
            "canUpdateOwnMetadata": False,
        },
        # The agent is asked into the room by name, as the voice page does.
        "roomConfig": {"agents": [{"agentName": AGENT}]},
    }
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    signature = _b64(hmac.new(secret.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest())
    return {"server_url": url, "token": f"{header}.{body}.{signature}", "room": room}
