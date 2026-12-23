"""Home board widgets that apps offer (manifest ``widgets``), and the figures they show.

Each app reads its own figures in ``apps/<id>/widgets.py``: one function per widget, named after the
widget's id (dashes as underscores), taking a ``WidgetContext`` and returning a dict shaped like
``Figures``. Mu3Lab does the rest, the same way for every app:

* who may add a widget: everyone, or administrators for server-wide figures and administrators-only apps;
* whether the app can answer now: not installed, starting, stopped (with why), or reachable;
* how long an answer is kept (the widget's ``refresh_seconds``), so several screens ask the app once;
* the last figures read, kept in the database, shown (with their age) while the app is stopped, its
  computer sleeps or it cannot answer, so a widget still says something useful;
* a board that never waits for an app: it gets what is known at once (``wait=False``), and what is due
  is read in the background, so one slow app holds nothing else back;
* trimming what comes back to the shape the dashboard draws, so one app's mistake cannot break the
  board, and never passing on an error's details, which could hold an address or a key.

A widget drawn its own way (manifest ``view``: a note to edit, a slideshow) returns its data under
``view`` and may also define, in the same file:

* ``<widget>_settings(given)``: its own settings, checked (which document, which album);
* ``<widget>_action(ctx, action)``: a change, with ``ctx.payload`` (the text to save), returning a
  small dict for the dashboard or None;
* ``<widget>_file(ctx, name)``: one file it shows (a photo), as ``(bytes, media type)``, read as the viewer.

Each widget on a board passes its own settings, so two notes widgets show two documents: the
figures are kept per settings too.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import httpx

from ctl.chat.mcp_registry import credential_path
from ctl.host.runtime import RuntimePaths
from ctl.machines import PROBE_AGENT
from ctl.manifest.catalog import App, cached
from ctl.manifest.models import HomeWidgetSpec
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.env_secrets import read_runtime_env

LOG = logging.getLogger(__name__)
SEPARATOR = ":"
# A failed read is retried this soon at the earliest, so a broken app is not asked on every refresh.
ERROR_SECONDS = 15
TONES = ("", "good", "warn", "bad")
MAX_STATS = 8
MAX_ITEMS = 50
# A view's data as JSON, at most this long (a note's text, a slideshow's photo list).
MAX_VIEW = 400_000

# loading: nothing is known yet, and it is being read for the first time.
State = Literal["ok", "loading", "not_installed", "starting", "stopped", "setup", "error"]
# Keys people paste into a widget's settings (manifest ``key``), per app and person.
KEYS = "widget-keys"
# The last figures each widget read (records scope), per widget and whose figures they are.
SAVED = "home-widget-saved"
# Unchanged figures are written again at most this often, so their "as of" time stays near the truth.
SAVE_SECONDS = 600


class WidgetError(RuntimeError):
    """The app did not give the figures; the message is for the person and holds no secrets."""


class NeedsSetup(WidgetError):
    """This person's figures need something only they can give: opening the app once, or a key."""


@dataclass(frozen=True)
class Offered:
    app: App
    spec: HomeWidgetSpec

    @property
    def kind(self) -> str:
        return kind_name(self.app.id, self.spec.id)

    @property
    def admin_only(self) -> bool:
        route = self.app.manifest.route
        return self.spec.audience == "operators" or bool(route and route.audience == "operators")


def _key_name(app_id: str, uid: str) -> str:
    return f"{app_id}:{uid or 'household'}"


@dataclass
class WidgetContext:
    """What an app's widget reader gets: the app, who is looking, and helpers for its API."""

    app: App
    is_admin: bool
    paths: RuntimePaths = field(default_factory=RuntimePaths)
    uid: str = ""
    email: str = ""
    personal: bool = False
    # This widget's own settings on the board (checked by ``<widget>_settings``), and what an action sends.
    settings: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.app.manifest.name

    @property
    def base(self) -> str:
        """The app's API on this server's loopback port."""
        return f"http://127.0.0.1:{self.app.manifest.service.local_port}"

    def web(self, path: str = "/") -> str:
        """The app's private web address with ``path``, for "open this in the app" links ("" when unknown)."""
        origin = _origin(self.app.id)
        return f"{origin}{path if path.startswith('/') else '/' + path}" if origin else ""

    def env(self) -> dict[str, str]:
        """The app's own runtime settings and secrets (its project ``.env``)."""
        return read_runtime_env(self.paths.projects / self.app.id / ".env")

    def credentials(self, connector: str) -> dict[str, str]:
        """The credential Mu3Lab made for one of the app's chat connectors (the installing owner's)."""
        return read_runtime_env(credential_path(connector))

    def own_credentials(self, connector: str) -> dict[str, str]:
        """The viewer's own credential for a per-person connector (``per_person: true``).

        The installing owner's is the connector's own; everyone else's copy is made once they have
        opened the app (``ctl.chat.person_connectors``). Raises ``NeedsSetup`` until it exists.
        """
        from ctl.chat import person_connectors
        from ctl.store.secrets import SecretStore

        if self.email and self.email.lower() == person_connectors.owner_email(self.app.id):
            found = self.credentials(connector)
        else:
            found = SecretStore(self.paths).get("connector", person_connectors.instance_id(connector, self.uid)) or {}
        if not found:
            self.require_connection(connector)
            raise NeedsSetup(
                f"Open {self.name} once so Mu3Lab can show your own figures here; they appear within a few minutes."
            )
        return {str(key): str(value) for key, value in found.items()}

    def require_connection(self, connector: str) -> None:
        """Raise ``NeedsSetup`` naming the fix when the app's chat connection, whose key the widget
        borrows, is switched off: no key exists for anyone until it is on."""
        state = ControlState.runtime()
        runtime = state.mcp_server(connector) if state is not None else None
        if not (runtime and runtime.get("enabled")):
            raise NeedsSetup(
                f"Turn on {self.name}'s chat connection (Apps, {self.name}, Chat) so Mu3Lab can show its figures here."
            )

    def key(self) -> str:
        """The key pasted into this widget's settings (manifest ``key``); ``NeedsSetup`` until there is one."""
        from ctl.store.secrets import SecretStore

        saved = SecretStore(self.paths).get(KEYS, _key_name(self.app.id, self.uid if self.personal else ""))
        if not saved:
            raise NeedsSetup(f"Add your {self.name} key in this widget's settings to show it here.")
        return str(saved)

    def get(self, path: str, *, port: int | None = None, **kwargs: Any) -> Any:
        """GET from the app's API on this server's loopback port; the parsed JSON reply."""
        return self.request("GET", path, port=port, **kwargs)

    def request(self, method: str, path: str, *, port: int | None = None, **kwargs: Any) -> Any:
        """Call the app's API on this server's loopback port; the parsed JSON reply (None when empty)."""
        url = f"http://127.0.0.1:{port or self.app.manifest.service.local_port}{path}"
        try:
            headers = {"User-Agent": PROBE_AGENT, **kwargs.pop("headers", {})}  # so it never keeps a machine awake
            response = httpx.request(method, url, timeout=15, headers=headers, **kwargs)
        except httpx.HTTPError:
            raise WidgetError(f"{self.name} did not answer.") from None
        if response.status_code in (401, 403):
            raise WidgetError(f"{self.name} refused Mu3Lab's sign-in (HTTP {response.status_code}).")
        if not response.is_success:
            raise WidgetError(f"{self.name} could not give its figures (HTTP {response.status_code}).")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            raise WidgetError(f"{self.name} answered with something Mu3Lab could not read.") from None


def _moment(when: str | float | datetime) -> datetime | None:
    if isinstance(when, datetime):
        return when if when.tzinfo else when.replace(tzinfo=UTC)
    if isinstance(when, int | float):
        return datetime.fromtimestamp(when, UTC)
    try:
        found = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _span(seconds: float) -> str:
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "a moment"


def ago(when: str | float | datetime) -> str:
    """\"3 days ago\", for a time in the past (an ISO date, seconds since 1970, or a datetime)."""
    moment = _moment(when)
    if moment is None:
        return ""
    seconds = (datetime.now(UTC) - moment).total_seconds()
    return "just now" if seconds < 60 else f"{_span(seconds)} ago"


def until(when: str | float | datetime) -> str:
    """\"in 5 hours\", for a time to come."""
    moment = _moment(when)
    if moment is None:
        return ""
    seconds = (moment - datetime.now(UTC)).total_seconds()
    return "any moment" if seconds < 60 else f"in {_span(seconds)}"


_names: dict[str, tuple[float, str]] = {}
NAME_SECONDS = 600


def _origin(app_id: str) -> str:
    """https://<this server's tailnet name>:<the app's private port>, kept a few minutes."""
    from ctl.catalog.registry import load
    from ctl.engine.service_state import tailnet_dns_name

    now = time.monotonic()
    known = _names.get("dns")
    if known is None or now - known[0] > NAME_SECONDS:
        try:
            known = _names["dns"] = (now, tailnet_dns_name())
        except Exception:  # Tailscale not answering: links are left out, figures still show
            known = (now, "")
    try:
        service = load().get(app_id)
    except Exception:
        return ""
    port = service.private_https_port or service.https_port
    if not known[1] or not port:
        return ""
    return f"https://{known[1]}" + ("" if port == 443 else f":{port}")


def kind_name(app_id: str, widget_id: str) -> str:
    return f"{app_id}{SEPARATOR}{widget_id}"


def offered(*, is_admin: bool, state: ControlState | None = None) -> list[Offered]:
    """The widgets installed apps offer this person, in catalog order."""
    state = state if state is not None else ControlState.runtime()
    found = []
    for app in cached().apps:
        if not app.manifest.widgets or state is None:
            continue
        installation = state.app_installation(app.id)
        if not installation or installation.get("state") == "not_installed":
            continue
        for spec in app.manifest.widgets:
            widget = Offered(app, spec)
            if is_admin or not widget.admin_only:
                found.append(widget)
    return found


def offers_view(app_id: str, view: str) -> bool:
    """Whether an app in the catalog has a widget drawn as ``view`` (installed or not)."""
    catalog = cached()
    return app_id in catalog and any(spec.view == view for spec in catalog.get(app_id).manifest.widgets)


def find(kind: str, *, is_admin: bool) -> Offered | None:
    """The widget behind a board kind, if this person may see it; installed or not."""
    app_id, _, widget_id = kind.partition(SEPARATOR)
    catalog = cached()
    if not widget_id or app_id not in catalog:
        return None
    app = catalog.get(app_id)
    spec = next((item for item in app.manifest.widgets if item.id == widget_id), None)
    if spec is None:
        return None
    widget = Offered(app, spec)
    return widget if is_admin or not widget.admin_only else None


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value if value is not None else "").split())[:limit]


def _tone(value: Any) -> str:
    return value if value in TONES else ""


def _url(value: Any) -> str:
    text = str(value or "")
    return text if text.startswith(("https://", "/")) and len(text) <= 2000 else ""


def figures(data: Any) -> dict[str, Any]:
    """What a reader returned, cut to the shape the dashboard draws; anything else is dropped."""
    data = data if isinstance(data, dict) else {}
    stats = []
    for item in list(data.get("stats") or [])[:MAX_STATS]:
        if isinstance(item, dict) and _text(item.get("label"), 40):
            stats.append(
                {
                    "label": _text(item.get("label"), 40),
                    "value": _text(item.get("value"), 40),
                    "tone": _tone(item.get("tone")),
                }
            )
    items = []
    for item in list(data.get("items") or [])[:MAX_ITEMS]:
        if not isinstance(item, dict) or not _text(item.get("title"), 120):
            continue
        progress = item.get("progress")
        items.append(
            {
                "title": _text(item.get("title"), 120),
                "subtitle": _text(item.get("subtitle"), 160),
                "meta": _text(item.get("meta"), 60),
                "progress": min(max(float(progress), 0.0), 1.0) if isinstance(progress, int | float) else None,
                "tone": _tone(item.get("tone")),
                "url": _url(item.get("url")),
                # A tick box: done or not, and what ticking it asks the app (``<widget>_action``).
                "check": item.get("check") if isinstance(item.get("check"), bool) else None,
                "action": _text(item.get("action"), 120) if isinstance(item.get("check"), bool) else "",
            }
        )
    return {
        "stats": stats,
        "items": items,
        "items_title": _text(data.get("items_title"), 60),
        "empty": _text(data.get("empty"), 120),
        "note": _text(data.get("note"), 200),
        "view": _view(data.get("view")),
        # Mu3Lab's own widgets: their data under the widget's name (``HomeWidgetOwn``).
        "own": _view(data.get("own")),
    }


def _view(value: Any) -> dict[str, Any]:
    """A widget's own view data: plain JSON, not too long; anything else is dropped."""
    if not isinstance(value, dict):
        return {}
    try:
        text = json.dumps(value)
    except (TypeError, ValueError):
        return {}
    return value if len(text) <= MAX_VIEW else {}


def own_settings(kind: str, given: dict[str, Any]) -> dict[str, Any]:
    """An app widget's own settings, checked by its ``<widget>_settings`` (none when it has none)."""
    app_id, _, widget_id = kind.partition(SEPARATOR)
    catalog = cached()
    if app_id not in catalog:
        return {}
    app = catalog.get(app_id)
    spec = next((item for item in app.manifest.widgets if item.id == widget_id), None)
    if spec is None or spec.view == "figures":
        return {}
    try:
        checked = _reader(app, spec, "_settings")(given)
    except WidgetError:
        return {}
    except Exception:  # the app's own checker failing must not lose the whole board
        LOG.exception("Home widget %s settings check failed", kind)
        return {}
    return checked if isinstance(checked, dict) else {}


_modules: dict[str, tuple[float, ModuleType]] = {}
_cache: dict[tuple[str, str], tuple[float, float, dict[str, Any]]] = {}
_lock = threading.Lock()
# Reads a board asked for without waiting. A few at once, so a board full of apps does not ask them all together.
_background = ThreadPoolExecutor(max_workers=6, thread_name_prefix="home-widget")
_reading: set[tuple[str, str]] = set()
# When each kind was last told to read again: figures from before then no longer count as fresh.
_forgotten: dict[str, float] = {}


def _keep_seconds(refresh_seconds: int) -> float:
    return max(5.0, refresh_seconds * 0.8)


def _at_once(
    key: tuple[str, str],
    load: Callable[[], dict[str, Any]],
    reply: dict[str, Any],
    keep: float,
    paths: RuntimePaths | None,
) -> dict[str, Any]:
    """What is known now, without waiting. Kept figures still young enough count as fresh (after a restart
    too); anything older is read again in the background, and says so (``refreshing``)."""
    known = _with_saved(reply | {"state": "ok", "detail": ""}, key, paths)
    now = time.time()
    if known.pop("saved", False):
        due = float(known["updated_at"]) + keep
        if now < due <= now + keep and float(known["updated_at"]) > _forgotten.get(key[0], 0.0):
            with _lock:
                _cache.setdefault(key, (now, due, known))
            return known
    else:
        known = reply | figures({}) | {"state": "loading", "detail": ""}
    with _lock:
        last = _cache.get(key)
        start = key not in _reading
        if start:
            _reading.add(key)
    if start:

        def refresh() -> None:
            try:
                load()
            finally:
                with _lock:
                    _reading.discard(key)

        _background.submit(refresh)
    # An answer that ran out (figures, or why there were none) beats the older one in the database.
    return (last[2] if last else known) | {"refreshing": True}


def _reader(app: App, spec: HomeWidgetSpec, suffix: str = ""):
    path: Path = app.folder / "widgets.py"
    if not path.is_file():
        raise WidgetError(f"{app.manifest.name}'s widgets are missing from this Mu3Lab.")
    stamp = path.stat().st_mtime
    known = _modules.get(app.id)
    if known is None or known[0] != stamp:
        loader = importlib.util.spec_from_file_location(f"mu3lab_app_widgets_{app.id.replace('-', '_')}", path)
        if loader is None or loader.loader is None:
            raise WidgetError(f"{app.manifest.name}'s widgets could not be loaded.")
        module = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(module)
        known = _modules[app.id] = (stamp, module)
    function = getattr(known[1], spec.id.replace("-", "_") + suffix, None)
    if not callable(function):
        raise WidgetError(f"{app.manifest.name} has no reader for this widget.")
    return function


def _reachable(widget: Offered, service_state: str) -> tuple[State, str]:
    name = widget.app.manifest.name
    if service_state in ("not_installed", ""):
        return "not_installed", f"{name} isn't installed."
    if not widget.spec.needs_running or service_state == "ready":
        return "ok", ""
    if service_state == "starting":
        return "starting", f"{name} is starting."
    if service_state == "asleep":
        return "stopped", f"The computer {name} runs on is asleep."
    if service_state == "needs_setup":
        return "stopped", f"{name} needs attention before it can show its figures."
    return "stopped", f"{name} is stopped."


def _context(
    widget: Offered,
    *,
    is_admin: bool,
    uid: str,
    email: str,
    paths: RuntimePaths | None,
    settings: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> WidgetContext:
    return WidgetContext(
        widget.app,
        is_admin,
        paths or RuntimePaths(),
        uid=uid,
        email=email,
        personal=widget.spec.personal,
        settings=dict(settings or {}),
        payload=dict(payload or {}),
    )


def _checked(widget: Offered, settings: Any) -> dict[str, Any]:
    return own_settings(widget.kind, settings) if isinstance(settings, dict) and settings else {}


def read(
    widget: Offered,
    *,
    service_state: str,
    is_admin: bool,
    uid: str = "",
    email: str = "",
    paths: RuntimePaths | None = None,
    settings: dict[str, Any] | None = None,
    wait: bool = True,
) -> dict[str, Any]:
    """One widget's figures and state, from the cache while they are fresh. ``wait`` false: what is known
    now, while anything out of date is read in the background."""
    app = widget.app
    reply: dict[str, Any] = {"app_id": app.id, "app_name": app.manifest.name, "updated_at": 0.0}
    state, detail = _reachable(widget, service_state)
    own = _checked(widget, settings)
    key = _key(widget, is_admin=is_admin, uid=uid, settings=own)
    if state in ("stopped", "starting"):
        return _with_saved(reply | {"state": state, "detail": detail}, key, paths)
    if state != "ok":
        return reply | {"state": state, "detail": detail}
    fresh = _fresh(key)
    if fresh is not None:
        return fresh
    keep = _keep_seconds(widget.spec.refresh_seconds)

    def load() -> dict[str, Any]:
        now = time.time()
        kept = keep
        try:
            raw = _reader(app, widget.spec)(
                _context(widget, is_admin=is_admin, uid=uid, email=email, paths=paths, settings=own)
            )
            result = reply | {"state": "ok", "detail": "", "updated_at": now} | figures(raw)
            _remember(key, result, paths)
        except NeedsSetup as exc:
            result = reply | {"state": "setup", "detail": str(exc), "updated_at": now}
            kept = ERROR_SECONDS
        except WidgetError as exc:
            result = _with_saved(reply | {"state": "error", "detail": str(exc), "updated_at": now}, key, paths)
            kept = ERROR_SECONDS
        except Exception:  # a reader's own bug: logged here, never shown with its details
            LOG.exception("Home widget %s failed", widget.kind)
            detail = f"Mu3Lab could not read {app.manifest.name}'s figures."
            result = _with_saved(reply | {"state": "error", "detail": detail}, key, paths)
            kept = ERROR_SECONDS
        with _lock:
            _cache[key] = (now, time.time() + kept, result)
        return result

    return load() if wait else _at_once(key, load, reply, keep, paths)


def _fresh(key: tuple[str, str]) -> dict[str, Any] | None:
    """The cached answer, while it is not due to be read again."""
    with _lock:
        hit = _cache.get(key)
        return hit[2] if hit and time.time() < hit[1] else None


def known(widget: Offered, *, is_admin: bool, uid: str = "", paths: RuntimePaths | None = None) -> dict[str, Any]:
    """The last figures read for this person, however old, without asking the app (the Add gallery's
    previews); empty when there are none."""
    reply: dict[str, Any] = {"app_id": widget.app.id, "app_name": widget.app.manifest.name, "state": "ok", "detail": ""}
    found = _with_saved(reply, _key(widget, is_admin=is_admin, uid=uid), paths)
    return found if found.pop("saved", False) else {}


OWN = "mu3lab"


def read_own(
    kind: str,
    reader: Any,
    *,
    refresh_seconds: int,
    settings: dict[str, Any] | None = None,
    paths: RuntimePaths | None = None,
    wait: bool = True,
) -> dict[str, Any]:
    """One of Mu3Lab's own widgets (weather, stocks, news), read the way an app's is: kept while fresh,
    a setup state for what the person has still to choose, and the last answer shown when a service fails.
    Its data is the same for everyone with the same settings."""
    reply: dict[str, Any] = {"app_id": OWN, "app_name": "Mu3Lab", "updated_at": 0.0}
    chosen = dict(settings or {})
    owner = "all"
    if chosen:
        owner += "#" + hashlib.sha256(json.dumps(chosen, sort_keys=True).encode()).hexdigest()[:16]
    key = (kind, owner)
    fresh = _fresh(key)
    if fresh is not None:
        return fresh
    keep = _keep_seconds(refresh_seconds)

    def load() -> dict[str, Any]:
        now = time.time()
        kept = keep
        try:
            own = reader(chosen)
            result = reply | {"state": "ok", "detail": "", "updated_at": now} | figures({"own": own})
            _remember(key, result, paths)
        except NeedsSetup as exc:
            result = reply | figures({}) | {"state": "setup", "detail": str(exc), "updated_at": now}
            kept = ERROR_SECONDS
        except WidgetError as exc:
            result = _with_saved(
                reply | figures({}) | {"state": "error", "detail": str(exc), "updated_at": now}, key, paths
            )
            kept = ERROR_SECONDS
        except Exception:  # a bug of Mu3Lab's own: logged, never shown with its details
            LOG.exception("Home widget %s failed", kind)
            result = _with_saved(
                reply | figures({}) | {"state": "error", "detail": "Mu3Lab could not read this."}, key, paths
            )
            kept = ERROR_SECONDS
        with _lock:
            _cache[key] = (now, time.time() + kept, result)
        return result

    return load() if wait else _at_once(key, load, reply, keep, paths)


def _key(widget: Offered, *, is_admin: bool, uid: str, settings: dict[str, Any] | None = None) -> tuple[str, str]:
    # Personal figures are each person's; the rest are the same for every administrator, or everyone.
    owner = uid if widget.spec.personal else "admin" if is_admin else "member"
    if settings:
        # Two widgets of one kind with different settings (two documents) are kept apart.
        owner += "#" + hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:16]
    return (widget.kind, owner)


def _saved_name(key: tuple[str, str]) -> str:
    return f"{key[0]}|{key[1]}"


# What was last written for each widget: the figures (as JSON) and when, so unchanged ones are not
# written on every refresh; and what was last read back, so a stopped app's widget is not a database read.
_written: dict[tuple[str, str], tuple[str, float]] = {}
_saved: dict[tuple[str, str], dict[str, Any]] = {}
FIELDS = ("stats", "items", "items_title", "empty", "note", "view", "own")


def _remember(key: tuple[str, str], result: dict[str, Any], paths: RuntimePaths | None) -> None:
    """Keep these figures as the last known, for when the app stops."""
    body = {name: result[name] for name in FIELDS}
    text = json.dumps(body, sort_keys=True)
    now = float(result["updated_at"])
    with _lock:
        last = _written.get(key)
        _saved[key] = body | {"updated_at": now}
        if last and last[0] == text and now - last[1] < SAVE_SECONDS:
            return
        _written[key] = (text, now)
    try:
        records.put(SAVED, _saved_name(key), body | {"updated_at": now}, paths or RuntimePaths())
    except Exception:  # a full disk or a locked database must not cost the person their figures
        LOG.warning("Could not keep home widget %s's figures", key[0], exc_info=True)


def _with_saved(result: dict[str, Any], key: tuple[str, str], paths: RuntimePaths | None) -> dict[str, Any]:
    """The last known figures, with their age, beside why there are no new ones; ``result`` if none."""
    with _lock:
        saved = _saved.get(key)
    if saved is None:
        try:
            saved = records.get(SAVED, _saved_name(key), paths or RuntimePaths())
        except Exception:
            LOG.warning("Could not read home widget %s's kept figures", key[0], exc_info=True)
            saved = {}
        with _lock:
            _saved[key] = saved
    if not saved:
        return result
    return result | figures(saved) | {"updated_at": float(saved.get("updated_at") or 0), "saved": True}


def drop_saved(app_id: str, paths: RuntimePaths | None = None) -> None:
    """Forget an app's kept figures (its data was deleted): they are a copy of what it held."""
    prefix = f"{app_id}{SEPARATOR}"
    with _lock:
        for store in (_written, _saved, _cache):
            for key in [key for key in store if key[0].startswith(prefix)]:
                store.pop(key, None)
    for name in records.names(SAVED, paths or RuntimePaths()):
        if name.startswith(prefix):
            records.delete(SAVED, name, paths or RuntimePaths())


def forget(kind: str) -> None:
    """Drop kept figures, so the next read asks the app (the widget's Refresh)."""
    with _lock:
        _forgotten[kind] = time.time()
        for key in [key for key in _cache if key[0] == kind]:
            _cache.pop(key, None)


def act(
    widget: Offered,
    action: str,
    *,
    is_admin: bool,
    uid: str = "",
    email: str = "",
    paths: RuntimePaths | None = None,
    settings: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Do what a ticked box asks, or a view's change (``<widget>_action`` in the app's ``widgets.py``),
    then read afresh. What the action answers (a new document's id) goes back to the dashboard."""
    try:
        context = _context(
            widget,
            is_admin=is_admin,
            uid=uid,
            email=email,
            paths=paths,
            settings=_checked(widget, settings),
            payload=payload,
        )
        answer = _reader(widget.app, widget.spec, "_action")(context, action)
        return _view(answer)
    except WidgetError:
        raise
    except Exception:  # the reader's own bug: logged, never shown with its details
        LOG.exception("Home widget action %s failed", widget.kind)
        raise WidgetError(f"{widget.app.manifest.name} did not take the change.") from None
    finally:
        forget(widget.kind)


def file(
    widget: Offered,
    name: str,
    *,
    is_admin: bool,
    uid: str = "",
    email: str = "",
    paths: RuntimePaths | None = None,
    settings: dict[str, Any] | None = None,
) -> tuple[bytes, str]:
    """One file a widget shows (``<widget>_file``), read from the app as the viewer: (bytes, media type)."""
    try:
        context = _context(
            widget, is_admin=is_admin, uid=uid, email=email, paths=paths, settings=_checked(widget, settings)
        )
        content, media = _reader(widget.app, widget.spec, "_file")(context, name)
    except WidgetError:
        raise
    except Exception:  # the reader's own bug: logged, never shown with its details
        LOG.exception("Home widget file %s failed", widget.kind)
        raise WidgetError(f"{widget.app.manifest.name} did not give that file.") from None
    if not isinstance(content, bytes) or not str(media).startswith("image/"):
        raise WidgetError(f"{widget.app.manifest.name} gave something Mu3Lab will not show.")
    return content, str(media)


def save_key(widget: Offered, key: str, *, uid: str, paths: RuntimePaths | None = None) -> None:
    """Keep the key pasted into a widget's settings (empty removes it); per person for personal widgets."""
    from ctl.store.secrets import SecretStore

    store = SecretStore(paths or RuntimePaths())
    name = _key_name(widget.app.id, uid if widget.spec.personal else "")
    if key.strip():
        store.put(KEYS, name, key.strip())
    else:
        store.delete(KEYS, name)
    forget(widget.kind)


def has_key(widget: Offered, *, uid: str, paths: RuntimePaths | None = None) -> bool:
    from ctl.store.secrets import SecretStore

    name = _key_name(widget.app.id, uid if widget.spec.personal else "")
    return bool(SecretStore(paths or RuntimePaths()).get(KEYS, name))


def run(coroutine: Any) -> Any:
    """Run an async client package's call from a reader (readers run in a worker thread)."""
    import asyncio

    return asyncio.run(coroutine)
