"""Automations: "when this happens in one app, do that in another", switched on per person.

Each automation (``ctl/automations/builtin.py``) finds what it could do (``find``: proposals, each
with a key so it is offered once) and does one (``apply``). It runs as the person who switched it on,
with their own app keys (the same ones their widgets and chat tools use), so it can only do what they
could do themselves. Apps are found by capability, never by name; each app's own steps live in its
folder (``apps/<id>/automations.py``).

"Ask me first" is on by default: proposals wait (Settings > Automations, the Automations widget, one
notification) until the person adds or skips them. With it off, they are done at once. Every run is
kept (the last few per person) so they can see what happened and why something did not.

The worker runs them on its upkeep pass (after app events, else hourly) and, for automations that
run at a time of day (the morning brief), checks the clock once a minute.
"""

from __future__ import annotations

import importlib.util
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import Any

from ctl.catalog.platform_apps import by_capability
from ctl.home.app_widgets import NeedsSetup, WidgetContext, WidgetError
from ctl.home.widget_fields import Field, check
from ctl.host.runtime import RuntimePaths
from ctl.store import db, records

SCOPE = "automations"
MAX_DONE = 500
MAX_PENDING = 50
MAX_RUNS = 40
_log = logging.getLogger(__name__)
_modules: dict[str, tuple[float, ModuleType]] = {}


class AutomationError(RuntimeError):
    """Something an automation could not do; the message is for the person."""


@dataclass
class Run:
    """One person running one automation: who, their settings for it, and their apps."""

    uid: str
    email: str
    name: str
    is_admin: bool
    settings: dict[str, Any]
    paths: RuntimePaths = field(default_factory=RuntimePaths)
    # Keys already offered or done: an automation can skip slow work (reading a bill) for them.
    done: set[str] = field(default_factory=set)

    def app(self, capability: str) -> WidgetContext:
        """The app that does ``capability``, reached as this person."""
        try:
            app = by_capability(capability)
        except (KeyError, ValueError):
            raise NeedsSetup(f"No app here does {capability.replace('_', ' ')} yet.") from None
        return WidgetContext(app, self.is_admin, self.paths, uid=self.uid, email=self.email, personal=True)

    def step(self, capability: str, name: str) -> Callable[..., Any]:
        """``name`` from the app's own ``automations.py``, called with that app's context first."""
        ctx = self.app(capability)
        function = getattr(_module(ctx.app.folder / "automations.py", ctx.app.id), name, None)
        if not callable(function):
            raise AutomationError(f"{ctx.app.manifest.name} cannot do that yet.")
        return lambda *args, **kwargs: function(ctx, *args, **kwargs)


def _module(path: Path, app_id: str) -> ModuleType:
    if not path.is_file():
        raise AutomationError("That app has no automations in this Mu3Lab.")
    stamp = path.stat().st_mtime
    known = _modules.get(app_id)
    if known is None or known[0] != stamp:
        loader = importlib.util.spec_from_file_location(f"mu3lab_app_automations_{app_id.replace('-', '_')}", path)
        if loader is None or loader.loader is None:
            raise AutomationError("That app's automations could not be loaded.")
        module = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(module)
        known = _modules[app_id] = (stamp, module)
    return known[1]


@dataclass(frozen=True)
class Proposal:
    """Something an automation could do: said in a sentence, done with ``data``; offered once per ``key``."""

    key: str
    title: str
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Automation:
    id: str
    title: str
    # What it does, in one sentence on its card.
    sentence: str
    # The capabilities it needs installed (the apps it reads and writes).
    needs: tuple[str, ...]
    find: Callable[[Run], list[Proposal]]
    apply: Callable[[Run, dict[str, Any]], str]
    fields: tuple[Field, ...] = ()
    # Household-wide: only administrators switch it on.
    household: bool = False
    # Runs once a day at the person's chosen ``time`` setting, rather than whenever there is something new.
    daily: bool = False
    # Proposals wait for an OK unless the person switches that off (a brief is just sent).
    asks: bool = True


def _all() -> dict[str, Automation]:
    from ctl.automations.builtin import AUTOMATIONS

    return {item.id: item for item in AUTOMATIONS}


def _installed(capability: str) -> bool:
    from ctl.store.control_state import ControlState

    try:
        app = by_capability(capability)
    except (KeyError, ValueError):
        return False
    state = ControlState.runtime()
    installation = state.app_installation(app.id) if state else None
    return bool(installation and installation.get("state") != "not_installed")


def _record(uid: str, paths: RuntimePaths) -> dict[str, Any]:
    saved = records.get(SCOPE, uid, paths)
    return saved if isinstance(saved, dict) else {}


@db.transactional
def _change[T](uid: str, change: Callable[[dict[str, Any]], T], paths: RuntimePaths) -> T:
    """Read the person's record, change it and save it in one step, so nothing saved meanwhile is lost.

    Their settings, what waits and what was done share one record, which the dashboard and the worker
    both write. ``change`` must be quick: never call an app from it.
    """
    saved = _record(uid, paths)
    result = change(saved)
    records.put(SCOPE, uid, saved, paths)
    return result


def _settings(item: Automation, saved: dict[str, Any]) -> dict[str, Any]:
    mine = (saved.get("on") or {}).get(item.id) or {}
    return {"on": mine.get("on") is True, "ask": mine.get("ask", item.asks) is not False} | check(item.fields, mine)


def overview(uid: str, *, is_admin: bool, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any]:
    """Every automation this person may use, with their settings, what waits for them and recent runs."""
    from ctl.home.widget_fields import describe

    saved = _record(uid, paths)
    found = []
    for item in _all().values():
        if item.household and not is_admin:
            continue
        missing = [need for need in item.needs if not _installed(need)]
        found.append(
            {
                "id": item.id,
                "title": item.title,
                "sentence": item.sentence,
                "household": item.household,
                "asks": item.asks,
                "missing": [_app_name(need) for need in missing],
                "fields": describe(item.fields),
                "settings": _settings(item, saved),
            }
        )
    return {"automations": found, "pending": saved.get("pending") or [], "runs": saved.get("runs") or []}


def _app_name(capability: str) -> str:
    try:
        return by_capability(capability).manifest.name
    except (KeyError, ValueError):
        return capability.replace("_", " ")


def configure(uid: str, automation: str, given: dict[str, Any], *, is_admin: bool, paths: RuntimePaths) -> None:
    """Switch one on or off, ask first or not, and its own settings."""
    item = _all().get(automation)
    if item is None or (item.household and not is_admin):
        raise AutomationError("There is no such automation.")

    def save(saved: dict[str, Any]) -> None:
        mine = dict((saved.get("on") or {}).get(automation) or {})
        for key in ("on", "ask"):
            if isinstance(given.get(key), bool):
                mine[key] = given[key]
        mine |= check(item.fields, {**mine, **{key: value for key, value in given.items() if key not in ("on", "ask")}})
        saved["on"] = {**(saved.get("on") or {}), automation: mine}

    _change(uid, save, paths)


def _note(saved: dict[str, Any], automation: str, ok: bool, message: str, done: int = 0) -> None:
    runs = [
        {"automation": automation, "at": datetime.now().isoformat(timespec="seconds"), "ok": ok, "message": message}
        | ({"done": done} if done else {}),
        *(saved.get("runs") or []),
    ]
    saved["runs"] = runs[:MAX_RUNS]


def run_one(person: dict[str, Any], item: Automation, *, paths: RuntimePaths, force: bool = False) -> str:
    """Run one automation for one person now: offer or do what is new. Returns what happened."""
    uid = str(person["uid"])
    saved = _record(uid, paths)
    settings = _settings(item, saved)
    done = set((saved.get("done") or {}).get(item.id) or [])
    run = Run(
        uid,
        str(person.get("email") or ""),
        str(person.get("name") or ""),
        bool(person.get("is_admin")),
        settings,
        paths,
        set() if force else set(done),
    )
    try:
        proposals = [proposal for proposal in item.find(run) if force or proposal.key not in done]
    except (NeedsSetup, WidgetError, AutomationError) as exc:
        message = str(exc)
        _change(uid, lambda now: _note(now, item.id, False, message), paths)
        return message
    return _offer(run, item, proposals, again=force)


def offer(person: dict[str, Any], item: Automation, proposals: list[Proposal], *, paths: RuntimePaths) -> str:
    """Offer (or, with Ask me first off, do) proposals that came from outside a run: a photo sent in."""
    uid = str(person["uid"])
    saved = _record(uid, paths)
    run = Run(
        uid,
        str(person.get("email") or ""),
        str(person.get("name") or ""),
        bool(person.get("is_admin")),
        _settings(item, saved),
        paths,
    )
    return _offer(run, item, proposals, again=True)


def _take(saved: dict[str, Any], automation: str, key: str) -> bool:
    """Mark ``key`` as offered or done; False when it already was."""
    done = set((saved.get("done") or {}).get(automation) or [])
    if key in done:
        return False
    saved.setdefault("done", {})[automation] = sorted(done | {key})[-MAX_DONE:]
    return True


def _untake(saved: dict[str, Any], automation: str, key: str) -> None:
    saved["done"][automation] = [other for other in saved["done"][automation] if other != key]


def _offer(run: Run, item: Automation, proposals: list[Proposal], *, again: bool) -> str:
    """Offer or do ``proposals``; ``again``: also those offered before."""

    def ask(saved: dict[str, Any]) -> tuple[bool, int] | None:
        """(whether to ask first, how many now wait); None when it was switched off during the run."""
        settings = _settings(item, saved)
        if run.settings["on"] and not settings["on"]:
            return None
        if not (settings["ask"] and item.asks):
            return False, 0
        new = [proposal for proposal in proposals if _take(saved, item.id, proposal.key) or again]
        waiting = [
            {
                "id": secrets.token_hex(6),
                "automation": item.id,
                "title": proposal.title,
                "detail": proposal.detail,
                "data": proposal.data,
                "at": datetime.now().isoformat(timespec="seconds"),
            }
            for proposal in new
        ]
        saved["pending"] = [*(saved.get("pending") or []), *waiting][-MAX_PENDING:]
        return True, len(new)

    decided = _change(run.uid, ask, run.paths)
    if decided is None:
        return "Switched off"
    asking, waiting = decided
    applied = 0
    messages = []
    for proposal in [] if asking else proposals:
        # Taken before it is done, so a second run at the same time doesn't do it too.
        if not _change(run.uid, partial(_take, automation=item.id, key=proposal.key), run.paths) and not again:
            continue
        try:
            messages.append(item.apply(run, proposal.data))
            applied += 1
        except (NeedsSetup, WidgetError, AutomationError) as exc:
            messages.append(f"{proposal.title}: {exc}")
        except BaseException:
            _change(run.uid, partial(_untake, automation=item.id, key=proposal.key), run.paths)
            raise
    message = "; ".join(messages) or (f"{waiting} waiting for your OK" if waiting else "Nothing new")

    def finish(saved: dict[str, Any]) -> None:
        if item.daily:
            saved.setdefault("last_daily", {})[item.id] = datetime.now().date().isoformat()
        _note(saved, item.id, True, message, applied)

    _change(run.uid, finish, run.paths)
    if waiting:
        _tell(run.uid, item, waiting, run.paths)
    return message


def _tell(uid: str, item: Automation, count: int, paths: RuntimePaths) -> None:
    from ctl.alerts.checks import tell

    tell(
        uid,
        f"automation:{item.id}:{int(time.time())}",
        f"{item.title}: {count} waiting for your OK",
        "Open Mu3Lab to add or skip them.",
        "/settings/automations",
        paths,
    )


def decide(uid: str, pending_id: str, add: bool, *, is_admin: bool, paths: RuntimePaths) -> str:
    """Do (or skip) one thing that waited for the person's OK."""

    def take(saved: dict[str, Any]) -> dict[str, Any] | None:
        pending = list(saved.get("pending") or [])
        found = next((item for item in pending if item.get("id") == pending_id), None)
        saved["pending"] = [other for other in pending if other is not found]
        return found

    def put_back(saved: dict[str, Any]) -> None:
        saved["pending"] = [entry, *(saved.get("pending") or [])]

    # Taken off the list before it is done, so a second click finds nothing to do.
    entry = _change(uid, take, paths)
    if entry is None:
        raise AutomationError("That was already done or skipped.")
    item = _all().get(str(entry.get("automation")))
    if not add or item is None:
        return "Skipped"
    try:
        person = _person(uid)
        settings = _settings(item, _record(uid, paths))
        run = Run(uid, str(person.get("email") or ""), str(person.get("name") or ""), is_admin, settings, paths)
        message = item.apply(run, dict(entry.get("data") or {}))
    except BaseException as exc:
        _change(uid, put_back, paths)
        if isinstance(exc, (NeedsSetup, WidgetError)):
            raise AutomationError(str(exc)) from None
        raise
    _change(uid, lambda saved: _note(saved, item.id, True, message, 1), paths)
    return message


def _person(uid: str) -> dict[str, Any]:
    from ctl.chat import person_connectors

    return next((person for person in person_connectors.household() if person["uid"] == uid), {"uid": uid})


def _admins() -> set[str]:
    from ctl.household.people import list_people

    return {str(person["uid"]) for person in list_people() if person.get("role") == "admin" and person.get("active")}


def _due_daily(item: Automation, settings: dict[str, Any], saved: dict[str, Any], now: datetime) -> bool:
    at = str(settings.get("time") or "07:00")
    return now.strftime("%H:%M") >= at and (saved.get("last_daily") or {}).get(item.id) != now.date().isoformat()


_checked_at = 0.0


def daily_due(paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether a time-of-day automation is due for anyone (looked at once a minute at most)."""
    global _checked_at
    if time.monotonic() - _checked_at < 60:
        return False
    _checked_at = time.monotonic()
    now = datetime.now()
    daily = [item for item in _all().values() if item.daily]
    for uid in records.names(SCOPE, paths):
        saved = _record(uid, paths)
        for item in daily:
            settings = _settings(item, saved)
            if settings["on"] and _due_daily(item, settings, saved, now):
                return True
    return False


def run_due(log: Callable[[str], None] = _log.info, paths: RuntimePaths = RuntimePaths()) -> None:
    """Every switched-on automation, for everyone who switched it on (time-of-day ones when due)."""
    from ctl.chat import person_connectors

    people = {person["uid"]: person for person in person_connectors.household()}
    admins = _admins()
    now = datetime.now()
    for uid in records.names(SCOPE, paths):
        found = people.get(uid)
        if found is None:
            continue
        person: dict[str, Any] = found | {"is_admin": uid in admins}
        saved = _record(uid, paths)
        for item in _all().values():
            settings = _settings(item, saved)
            if not settings["on"] or (item.household and not person["is_admin"]):
                continue
            if not all(_installed(need) for need in item.needs):
                continue
            if item.daily and not _due_daily(item, settings, saved, now):
                continue
            try:
                run_one(person, item, paths=paths)
            except Exception as exc:  # one automation must never stop the others
                log(f"Automation {item.id} for {uid} failed: {exc}")
