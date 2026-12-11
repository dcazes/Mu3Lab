"""The household's voice assistant choices, and the settings file the voice agent reads.

An administrator chooses, in Settings, Voice Assistant:

- **Responsiveness**: how long the assistant waits when someone sounds unfinished (``fast``,
  ``balanced`` or ``patient``); the agent turns the word into seconds.
- **Interruptions**: whether talking over the assistant stops it.
- **Voice**: the assistant's own voice; empty uses Speaches' default voice.
- **Hearing**: ``whisper`` (Speaches transcribes each phrase once it ends) or a streaming model in
  the LiveKit app's own recognizer (``apps/livekit/stt-server``): ``kroko`` (punctuated; Kroko ASR
  by Banafo, CC BY-SA) or ``zipformer`` (Apache-2.0, no punctuation). Streaming gives the text as
  the person talks, so answers start sooner.
- **Web search**: on unless switched off; it works once the SearXNG app is installed.
- **Quiet calls**: after ``silence_after`` seconds with nobody speaking, the assistant asks whether
  the person is still there, then says goodbye and ends the call (0 is off), so a page left open
  does not keep the speech and answer models busy.
- **Call reports**: each call's transcript and timing (and audio, unless switched off), kept for
  ``reports_days`` days so administrators can find what went wrong (``ctl.ai.voice_reports``).
- **Advanced turn timing** (administrators): the silence that ends a stretch of speech, the
  shortest and longest waits before a turn ends, the turn detector's threshold, and how long
  talking over the assistant must last to stop it. Zero means the default (Responsiveness, or the
  detector's own threshold).
- **Wait phrase**: what the assistant says when an answer's first words are slow (``wait_after``
  seconds), so the person never sits in silence; empty is off.

The agent cannot reach the control plane, so Mu3Lab writes ``settings.json`` beside the app tools
(``ctl/ai/voice_tools.py``) whenever these change and whenever chat's assistants sync (every install
does). The agent reads it at each call's start, so a change needs no restart.

The same page lists the voices Speaches has, plays a sample of one, and checks each app the
assistant can use, as the administrator looking.
"""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.store import records

Log = Callable[[str], None]

SETTINGS = ("voice", "settings")
FILE = "settings.json"
# What earlier versions wrote instead; deleted when FILE is written.
OLD_FILE = "engine.json"
RESPONSIVENESS = ("fast", "balanced", "patient")
DEFAULTS: dict[str, Any] = {
    "responsiveness": "balanced",
    "interruptions": True,
    "voice": "",
    "search": True,
    "wait_phrase": "One moment.",
    "wait_after": 1.5,
    "silence_after": 30,
    "silence_reasks": 1,
    "silence_goodbye": "I'll end the call now. Talk to you soon.",
    "reports": True,
    "reports_audio": True,
    "reports_days": 14,
    "stt_engine": "whisper",
    "vad_silence": 0.25,
    "min_delay": 0.25,
    "max_delay": 0,
    "eot_threshold": 0,
    "interrupt_after": 0.5,
}
REPORT_DAYS = (1, 90)
STT_ENGINES = ("whisper", "kroko", "zipformer")
# The advanced turn timing: (what it is called, smallest, largest); 0 is allowed where it means "default".
TIMING = {
    "vad_silence": ("the silence that ends speech", 0.1, 1.5),
    "min_delay": ("the shortest wait", 0.25, 2.0),
    "max_delay": ("the longest wait", 0.5, 6.0),
    "interrupt_after": ("interrupting", 0.2, 2.0),
}
DEFAULT_ZERO = ("max_delay",)
SILENCE_AFTER = (10, 600)
GOODBYE_CHARS = 160
WAIT_PHRASE_CHARS = 80
WAIT_AFTER = (0.5, 10.0)
# Kokoro voice names: a language and gender letter pair, then a name (af_heart, bm_george).
VOICE_NAME = re.compile(r"^[a-z]{2}_[a-z0-9]{1,30}$")
SEARCH_CAPABILITY = "web_search"
# Where the agent reaches SearXNG on Mu3Lab's backend network (apps/searxng).
SEARCH_URL = "http://searxng:8080"
# The voice assistant speaks and hears English (the agent's speech recognition and turn detector).
VOICE_LANGUAGES = ("en-us", "en-gb")
SAMPLE = "Hi, I'm your Mu3Lab assistant. How can I help?"
SPEECH_SECONDS = 60
CHECK_SECONDS = 15


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def validate(new: dict[str, Any]) -> dict[str, Any]:
    """The settings as stored; raises ValueError with a sentence for the person."""
    if new.get("responsiveness") not in RESPONSIVENESS:
        raise ValueError("Choose how quickly the voice assistant answers.")
    voice = str(new.get("voice") or "")
    if voice and not VOICE_NAME.match(voice):
        raise ValueError("Choose one of the voices listed.")
    phrase = _words(new.get("wait_phrase"), "wait phrase", WAIT_PHRASE_CHARS)
    return {
        "responsiveness": new["responsiveness"],
        "interruptions": bool(new.get("interruptions")),
        "voice": voice,
        "search": bool(new.get("search")),
        "wait_phrase": phrase,
        "wait_after": _seconds(new.get("wait_after"), "the wait phrase", *WAIT_AFTER),
        "silence_after": _silence(new.get("silence_after")),
        "silence_reasks": _whole(new.get("silence_reasks"), "times to check on a quiet call", 0, 3),
        "silence_goodbye": _words(new.get("silence_goodbye"), "goodbye", GOODBYE_CHARS),
        "reports": bool(new.get("reports")),
        "reports_audio": bool(new.get("reports_audio")),
        "reports_days": _whole(new.get("reports_days"), "days to keep call reports", *REPORT_DAYS),
        "stt_engine": _engine(new.get("stt_engine")),
        **{
            key: 0
            if key in DEFAULT_ZERO and new.get(key) in (0, "0", None, "")
            else _seconds(new.get(key), what, low, high)
            for key, (what, low, high) in TIMING.items()
        },
        "eot_threshold": _threshold(new.get("eot_threshold")),
    }


def _engine(value: Any) -> str:
    if value not in STT_ENGINES:
        raise ValueError("Choose how the voice assistant hears you from the list.")
    return str(value)


def _threshold(value: Any) -> float:
    if value in (0, "0", None, ""):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("Give the turn detector's threshold as a number between 0.01 and 0.99.") from None
    if not 0.01 <= number <= 0.99:
        raise ValueError("Give the turn detector's threshold as a number between 0.01 and 0.99.")
    return round(number, 3)


def _silence(value: Any) -> float:
    if value in (0, "0", None, ""):
        return 0
    return _seconds(value, "a quiet call", *SILENCE_AFTER)


def _whole(value: Any, what: str, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Give {what} as a whole number.") from None
    if not low <= number <= high:
        raise ValueError(f"Choose between {low} and {high} {what}.")
    return number


def _words(value: Any, what: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise ValueError(f"Keep the {what} under {limit} characters.")
    return text


def _seconds(value: Any, what: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Give {what} a number of seconds.") from None
    if not low <= number <= high:
        raise ValueError(f"Choose between {low:g} and {high:g} seconds for {what}.")
    return round(number, 2)


def get(paths: RuntimePaths | None = None) -> dict[str, Any]:
    stored = records.get(*SETTINGS, paths or RuntimePaths()) or {}
    try:
        clean = validate({**DEFAULTS, **stored})
    except ValueError:
        clean = dict(DEFAULTS)
    return {
        **clean,
        "changed_at": str(stored.get("changed_at") or ""),
        "changed_by": str(stored.get("changed_by") or ""),
    }


def save(changes: dict[str, Any], actor: str, log: Log, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Store the changed settings and hand them to the agent for its next call."""
    paths = paths or RuntimePaths()
    current = get(paths)
    chosen = validate({**current, **{key: value for key, value in changes.items() if value is not None}})
    records.put(*SETTINGS, {**chosen, "changed_at": _now(), "changed_by": actor}, paths)
    write(log, paths)
    return get(paths)


# --- Web search --------------------------------------------------------------------------


def search_app():
    from ctl.catalog.platform_apps import by_capability

    return by_capability(SEARCH_CAPABILITY)


def search_installed() -> bool:
    from ctl.chat import chat_ops

    try:
        return chat_ops.installed(search_app().id)
    except ValueError:
        return False


# --- The agent's settings file ----------------------------------------------------------


def agent_settings(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """What the agent reads at each call's start (apps/livekit/voice-agent/src/agent.py)."""
    paths = paths or RuntimePaths()
    chosen = get(paths)
    return {
        "responsiveness": chosen["responsiveness"],
        "interruptions": chosen["interruptions"],
        "voice": chosen["voice"],
        "search_url": SEARCH_URL if chosen["search"] and search_installed() else "",
        "wait_phrase": chosen["wait_phrase"],
        "wait_after": chosen["wait_after"],
        "silence_after": chosen["silence_after"],
        "silence_reasks": chosen["silence_reasks"],
        "silence_goodbye": chosen["silence_goodbye"],
        "reports": chosen["reports"],
        "reports_audio": chosen["reports_audio"] and chosen["reports"],
        "reports_days": chosen["reports_days"],
        "stt_engine": chosen["stt_engine"],
        **{key: chosen[key] for key in (*TIMING, "eot_threshold")},
    }


def write(log: Log, paths: RuntimePaths | None = None) -> bool:
    """Write the agent's settings file; returns whether it changed. Does nothing before LiveKit is installed."""
    from ctl.ai import voice_tools

    paths = paths or RuntimePaths()
    target = voice_tools.folder(paths)
    if not target.parent.is_dir():
        return False
    text = json.dumps(agent_settings(paths), indent=1, sort_keys=True)
    # The agent runs as its own user: the folder and file must be readable by it (see voice_tools).
    target.mkdir(mode=0o755, exist_ok=True)
    os.chmod(target, 0o755)
    (target / OLD_FILE).unlink(missing_ok=True)
    path = target / FILE
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        os.chmod(path, 0o644)
        return False
    partial = target / f".{FILE}.partial"
    partial.write_text(text, encoding="utf-8")
    os.chmod(partial, 0o644)
    partial.replace(path)
    log("The voice assistant's settings were updated.")
    return True


# --- Voices, through Speaches on this server -------------------------------------------------


def _speech_app():
    from ctl.catalog.platform_apps import by_capability

    return by_capability("speech")


def _speech_url(path: str) -> str:
    return f"http://127.0.0.1:{_speech_app().manifest.service.local_port}{path}"


@dataclass(frozen=True)
class SpeechModel:
    name: str
    note: str
    download_gb: float
    # An estimate of the memory (GiB) it takes while loaded, run the way its note suggests.
    memory_gb: float
    # How its weights are stored: Speaches' models come at 32, 16 or 8 bits, not Q4.
    precision: str


# The choices in apps/speaches/app.yaml. Sizes are the downloaded folders, measured 2026-11-04.
SPEECH: dict[str, SpeechModel] = {
    "deepdml/faster-whisper-large-v3-turbo-ct2": SpeechModel(
        "Whisper large v3 turbo", "Most accurate; fast on an NVIDIA card.", 1.6, 2, "16-bit"
    ),
    "Systran/faster-whisper-small": SpeechModel("Whisper small", "Quicker without a graphics card.", 0.5, 1, "16-bit"),
    "speaches-ai/Kokoro-82M-v1.0-ONNX": SpeechModel("Kokoro full", "For an NVIDIA card.", 0.3, 0.5, "32-bit"),
    "speaches-ai/Kokoro-82M-v1.0-ONNX-int8": SpeechModel("Kokoro small", "For the processor.", 0.1, 0.3, "8-bit"),
}


def _speech_folder(model_id: str, paths: RuntimePaths | None = None) -> Path:
    """Where Speaches keeps a downloaded model: Hugging Face's cache, mounted from the app's data
    folder (its docker-compose.yml)."""
    return (paths or RuntimePaths()).data / _speech_app().id / "models" / ("models--" + model_id.replace("/", "--"))


def _speech_downloaded(model_id: str, paths: RuntimePaths | None = None, present: list[str] | None = None) -> bool:
    """Whether the model's files are there. ``present`` is the model folder's listing three levels down
    (``speech_models`` reads it once for an app on another machine, whose disk is read there)."""
    if present is not None:
        return any(name.startswith(f"models--{model_id.replace('/', '--')}/snapshots/") for name in present)
    snapshots = _speech_folder(model_id, paths) / "snapshots"
    return snapshots.is_dir() and any(snapshots.iterdir())


def speech_models(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Speaches' speech recognition and voice models: the choices, which are downloaded and the ones in use."""
    from ctl.ai.local_models import listing_elsewhere, machine_of
    from ctl.catalog import service_config
    from ctl.catalog.registry import load
    from ctl.chat import chat_ops

    app = _speech_app()
    service = load().get(app.id)
    fields = {str(field["key"]): field for field in service_config.read(service)}
    present = listing_elsewhere(app.id, _speech_folder("", paths).parent, 3, paths)

    def field(key: str) -> dict[str, Any]:
        item = fields.get(key) or {}
        value = str(item.get("value") or item.get("default") or "")
        return {
            "value": value,
            "options": [
                {
                    "id": option,
                    **asdict(SPEECH.get(option) or SpeechModel(option, "", 0, 0, "")),
                    "downloaded": _speech_downloaded(option, paths, present),
                    "in_use": option == value,
                }
                for option in map(str, item.get("options") or [])
            ],
        }

    machine = machine_of(app.id, paths)
    elsewhere = machine is not None and not machine.is_home
    return {
        "app_id": app.id,
        "installed": chat_ops.installed(app.id),
        # Speech on another machine: its name, and whether it is asleep (the page says so).
        "machine": machine.name if elsewhere else "",
        "asleep": elsewhere and machine.asleep,
        "stt": field("stt_model"),
        "tts": field("tts_model"),
        "default_voice": str((fields.get("tts_voice") or {}).get("value") or ""),
    }


def remove_speech_model(model_id: str, root: Path, log: Log, paths: RuntimePaths | None = None) -> str:
    """Delete one downloaded speech model Speaches does not use now; returns a sentence for the person."""
    from ctl.lifecycle.uninstall import delete_data

    speech = speech_models(paths)
    known = {option["id"]: option for part in ("stt", "tts") for option in speech[part]["options"]}
    model = known.get(model_id)
    if model is None:
        raise ValueError("Choose one of the listed speech models.")
    if model["in_use"]:
        raise ValueError(f"{model['name']} is in use. Choose another speech model first.")
    if not model["downloaded"]:
        return f"{model['name']} is not downloaded."
    folder = _speech_folder(model_id, paths)
    # Speaches' download lock for the model goes with it.
    from ctl.ai.local_models import machine_of

    machine = machine_of(_speech_app().id, paths)
    where = machine.context if machine is not None and not machine.is_home else None  # its files are on its machine
    ok, detail = delete_data([folder, folder.parent / ".locks" / folder.name], root, log, context=where)
    if not ok:
        raise ValueError(detail)
    return f"Removed {model['name']}; {model['download_gb']} GB of disk space is free again."


def _label(name: str) -> str:
    """``af_heart`` reads as "Heart"."""
    return name.partition("_")[2].replace("_", " ").title() or name


def voices() -> list[dict[str, str]]:
    """The English voices Speaches can speak with now, or [] when it is not answering."""
    import httpx

    try:
        reply = httpx.get(_speech_url("/v1/audio/voices"), timeout=CHECK_SECONDS)
        reply.raise_for_status()
        found = reply.json().get("voices") or []
    except (httpx.HTTPError, ValueError, AttributeError):
        return []
    seen: dict[str, dict[str, str]] = {}
    for voice in found:
        name, language = str(voice.get("name") or ""), str(voice.get("language") or "").lower()
        if not VOICE_NAME.match(name) or language not in VOICE_LANGUAGES or name in seen:
            continue
        seen[name] = {
            "id": name,
            "name": _label(name),
            "accent": "British" if language == "en-gb" else "American",
            "gender": str(voice.get("gender") or ""),
        }
    return sorted(seen.values(), key=lambda voice: (voice["accent"], voice["name"]))


def sample(voice: str) -> str:
    """One spoken sentence in ``voice``, as base64 MP3; raises ValueError with a sentence."""
    import httpx

    if not VOICE_NAME.match(voice):
        raise ValueError("Choose one of the voices listed.")
    model = speech_models()["tts"]["value"]
    try:
        reply = httpx.post(
            _speech_url("/v1/audio/speech"),
            json={"model": model, "voice": voice, "input": SAMPLE, "response_format": "mp3"},
            timeout=SPEECH_SECONDS,
        )
        reply.raise_for_status()
    except httpx.HTTPError as exc:
        raise ValueError(f"Speaches could not read the sample aloud: {exc}") from exc
    return base64.b64encode(reply.content).decode("ascii")


# --- Is each app's assistant reachable? ------------------------------------------------------


def check_tools(email: str, paths: RuntimePaths | None = None) -> dict[str, dict[str, Any]]:
    """For each app the voice assistant would hand this person to: whether its tools answer, and how many.

    Uses the person's own entry in the agent's file, so it checks exactly what a call would use.
    """
    from ctl.ai import voice_tools
    from ctl.chat import contextforge, mcp_ops

    paths = paths or RuntimePaths()
    try:
        people = json.loads((voice_tools.folder(paths) / voice_tools.FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    person = (people.get("people") or {}).get(email.lower()) or {}
    local = f"http://127.0.0.1:{contextforge.app().manifest.service.local_port}"
    found: dict[str, dict[str, Any]] = {}
    for agent in person.get("agents") or []:
        url = str(agent.get("url") or "").replace(contextforge.INTERNAL, local, 1)
        token = str(agent.get("token") or "")
        try:
            _, session = mcp_ops._rpc_request(url, "initialize", 1, token=token)
            mcp_ops._rpc_notification(url, "notifications/initialized", token=token, session_id=session)
            reply, _ = mcp_ops._rpc_request(url, "tools/list", 2, token=token, session_id=session)
            tools = (reply.get("result") or {}).get("tools") or []
            found[str(agent["id"])] = {
                "ok": bool(tools),
                "tools": len(tools),
                # ContextForge answers for a stopped app too, with none of its tools.
                "detail": "" if tools else "No tools loaded. Start the app in Apps, then check again.",
            }
        except (OSError, ValueError) as exc:
            found[str(agent["id"])] = {"ok": False, "tools": 0, "detail": _reason(exc)}
    return found


def _reason(exc: Exception) -> str:
    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in {401, 403}:
            return "ContextForge refused the key; it is renewed at the next sync."
        return f"ContextForge answered {exc.code}."
    if isinstance(exc, urllib.error.URLError | ConnectionError | TimeoutError):
        return "ContextForge is not answering."
    return str(exc)[:200]
