"""Home back to the usual home once it is back (docs/multi-machine-plan.md, 16.6).

When another machine serves Mu3Lab and the usual home comes back (it woke, was turned on, or stepped
down after another stood in), the administrators are asked ("ask", a banner) or the move starts by
itself after five quiet minutes ("auto"). Never right after a deliberate Move home: the usual home
must have come back after home moved.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from ctl.host.runtime import RuntimePaths
from ctl.machines import make_home, registry, sync
from ctl.store import records
from ctl.store.control_state import ControlState

QUIET = timedelta(minutes=5)  # "auto": the usual home has been on this long
RETRY = timedelta(hours=1)  # "auto": a move that failed is tried again after this long
SNOOZE = timedelta(hours=24)
TRIED = ("machines", "hand-back-tried")


def _time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def returned(paths: RuntimePaths = RuntimePaths()) -> registry.Machine | None:
    """The usual home, when it is on, isn't home, and came back after home last moved; else None."""
    state = ControlState.runtime(paths)
    if state is None:
        return None
    try:
        usual = next((m for m in registry.all_machines(paths) if m.preferred_home), None)
    except LookupError:
        return None
    if usual is None or usual.is_home or usual.state != "on":
        return None
    since, back = _time(state.home_epoch().get("since")), _time(usual.state_since)
    return usual if since and back and back > since else None


def offer(paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> str:
    """The usual home's id when the administrators' banner should ask to move home back; else ""."""
    state = ControlState.runtime(paths)
    if state is None:
        return ""
    settings = state.home_settings()
    snoozed = _time(settings.get("hand_back_snoozed_until"))
    if settings["hand_back"] != "ask" or (snoozed and snoozed > (now or datetime.now(UTC))):
        return ""
    usual = returned(paths)
    return usual.id if usual else ""


def snooze(actor: str, paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> None:
    """Not now: the banner stays away for a day."""
    state = ControlState.runtime(paths)
    if state is not None:
        until = (now or datetime.now(UTC)) + SNOOZE
        state.set_home_settings(actor, hand_back_snoozed_until=until.isoformat(timespec="seconds"))


def tick(
    paths: RuntimePaths = RuntimePaths(),
    *,
    now: datetime | None = None,
    busy: Callable[[RuntimePaths], int] = make_home._active_jobs,
    request: Callable[..., object] = make_home.request,
) -> str:
    """With "auto": start moving home back once the usual home has been on for five quiet minutes; returns its id."""
    now = now or datetime.now(UTC)
    state = ControlState.runtime(paths)
    if state is None or state.home_settings()["hand_back"] != "auto":
        return ""
    usual = returned(paths)
    back = _time(usual.state_since) if usual else None
    if usual is None or back is None or now - back < QUIET or busy(paths):
        return ""
    if sync.unanswered(usual, paths):
        return ""  # moving combines the two first (plan 16.16), and that waits for an administrator's choice
    tried = records.get(*TRIED, paths)
    last = _time(tried.get("at")) if tried.get("machine") == usual.id else None
    if last and now - last < RETRY:
        return ""
    records.put(*TRIED, {"machine": usual.id, "at": now.isoformat(timespec="seconds")}, paths)
    try:
        request(usual.id, make_home.Choices(), "machine-upkeep", paths=paths)
    except make_home.MakeHomeError:
        return ""  # the next try comes after RETRY; the move's record says why
    return usual.id
