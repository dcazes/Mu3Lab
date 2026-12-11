"""The daily quote: one from the built-in list each day, the same for everyone, plus any the person
asks the household's AI for that day. Each person can page through the day's quotes, remove one,
and keep favourites. Kept per person in ``records`` (scope ``quotes``); only today's extras are kept.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from ctl.home.app_widgets import WidgetError
from ctl.home.quote_list import QUOTES
from ctl.host.runtime import RuntimePaths
from ctl.store import records

SCOPE = "quotes"
MAX_EXTRA = 12
MAX_FAVOURITES = 200
MAX_TEXT = 400
MAX_AUTHOR = 80


def built_in(day: date) -> dict[str, str]:
    text, author = QUOTES[day.toordinal() % len(QUOTES)]
    return {"text": text, "author": author, "source": "built-in"}


def _saved(uid: str, paths: RuntimePaths) -> dict[str, Any]:
    saved = records.get(SCOPE, uid, paths) if uid else {}
    return saved if isinstance(saved, dict) else {}


def _clean(item: Any, source: str) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    text = " ".join(str(item.get("text") or "").split())[:MAX_TEXT].strip(' "“”')
    author = " ".join(str(item.get("author") or "").split())[:MAX_AUTHOR].lstrip("—–- ").strip()
    return {"text": text, "author": author or "Unknown", "source": source} if text else None


def today(uid: str, *, day: date | None = None, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any]:
    """The day's quotes in order (built-in first), minus any removed, and the person's favourites."""
    day = day or date.today()
    saved = _saved(uid, paths)
    mine = saved if saved.get("day") == day.isoformat() else {}
    removed = set(mine.get("removed") or [])
    extra = [item for item in (_clean(item, "ai") for item in mine.get("extra") or []) if item]
    quotes = [item for item in [built_in(day), *extra] if item["text"] not in removed]
    favourites = [item for item in (_clean(item, "favourite") for item in saved.get("favourites") or []) if item]
    loved = {item["text"] for item in favourites}
    return {
        "day": day.isoformat(),
        "quotes": [item | {"favourite": item["text"] in loved} for item in quotes],
        "favourites": favourites,
    }


def _store(uid: str, change: dict[str, Any], day: date, paths: RuntimePaths) -> None:
    saved = _saved(uid, paths)
    if saved.get("day") != day.isoformat():
        saved = {"favourites": saved.get("favourites") or [], "day": day.isoformat()}
    records.put(SCOPE, uid, saved | change, paths)


def remove(uid: str, text: str, *, day: date | None = None, paths: RuntimePaths = RuntimePaths()) -> None:
    """Take one of today's quotes off the person's list (the built-in one too)."""
    day = day or date.today()
    saved = _saved(uid, paths)
    mine = saved if saved.get("day") == day.isoformat() else {}
    extra = [item for item in mine.get("extra") or [] if isinstance(item, dict) and item.get("text") != text]
    removed = list(mine.get("removed") or [])
    if text == built_in(day)["text"] and text not in removed:
        removed.append(text)
    _store(uid, {"extra": extra, "removed": removed}, day, paths)


def favourite(uid: str, quote: dict[str, Any], keep: bool, *, paths: RuntimePaths = RuntimePaths()) -> None:
    """Add a quote to the person's favourites, or take it off."""
    item = _clean(quote, "favourite")
    if item is None:
        raise WidgetError("That quote is empty.")
    saved = _saved(uid, paths)
    favourites = [entry for entry in saved.get("favourites") or [] if isinstance(entry, dict)]
    favourites = [entry for entry in favourites if entry.get("text") != item["text"]]
    if keep:
        favourites.insert(0, {"text": item["text"], "author": item["author"]})
    records.put(SCOPE, uid, saved | {"favourites": favourites[:MAX_FAVOURITES]}, paths)


SYSTEM = (
    "You choose one quote for someone's day: a real, well-known line by a philosopher, writer or "
    "thinker, short enough to read at a glance, thoughtful rather than cheesy. Only quotes you are sure "
    'of. Reply with JSON only: {"text": "...", "author": "..."}.'
)


def generate(uid: str, *, day: date | None = None, paths: RuntimePaths = RuntimePaths()) -> dict[str, str]:
    """Ask the household's AI for one more quote today, different from the ones the person has."""
    from ctl.home.home_widgets import complete

    day = day or date.today()
    shown = today(uid, day=day, paths=paths)
    if len(shown["quotes"]) >= MAX_EXTRA + 1:
        raise WidgetError("That's plenty of quotes for one day. Remove one to ask for another.")
    have = "\n".join(f"- {item['text']} ({item['author']})" for item in shown["quotes"] + shown["favourites"][:20])
    answer = complete(SYSTEM, f"Not one of these:\n{have or '- (none yet)'}", uid=uid, paths=paths, max_tokens=200)
    found = re.search(r"\{.*\}", answer, re.S)
    try:
        item = _clean(json.loads(found.group(0)) if found else {}, "ai")
    except ValueError:
        item = None
    if item is None or any(item["text"] == other["text"] for other in shown["quotes"]):
        raise WidgetError("The AI didn't come up with a new quote. Try again.")
    saved = _saved(uid, paths)
    mine = saved if saved.get("day") == day.isoformat() else {}
    _store(uid, {"extra": [*(mine.get("extra") or []), {"text": item["text"], "author": item["author"]}]}, day, paths)
    return item
