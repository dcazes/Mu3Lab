"""The settings a Home widget takes, declared once.

Each widget kind lists its ``Field``s. The server checks a board's settings against them (``check``),
and the dashboard draws the widget's settings from the same list (``describe``, sent with the kinds),
so a setting is never written down twice.

Most fields are one of a few plain types the dashboard draws the same way for every widget:

* ``choice``: one of ``options`` (side-by-side buttons when they are few and short, else a list);
* ``switch``: on or off;
* ``text``: a short line of text;
* ``list``: several short entries (tickers, feed addresses), each matching ``pattern``.

A few need a picker of their own (``place``, ``zones``, ``links``, ``unit``): the server checks them
here, and the dashboard has one editor for each type.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

FieldType = Literal["choice", "switch", "text", "list", "place", "zones", "links", "unit"]

MAX_TEXT = 40
UNIT = re.compile(r"^[A-Za-z0-9_ ]{1,16}$")
MAX_CLOCKS = 6
MAX_LINKS = 40


@dataclass(frozen=True)
class Field:
    key: str
    type: FieldType
    label: str = ""
    hint: str = ""
    default: Any = None
    # choice: (value, label) pairs, the first being the default unless ``default`` says otherwise.
    options: tuple[tuple[Any, str], ...] = ()
    # list: at most this many entries, each matching ``pattern`` (after ``upper``-casing); ``url``
    # entries are web addresses (https:// is added when left out).
    max_items: int = 0
    pattern: str = ""
    upper: bool = False
    url: bool = False
    placeholder: str = ""
    max_length: int = MAX_TEXT
    # Shown only while another field has this value: (key, value).
    when: tuple[str, Any] | None = None
    # Changing this field clears these (their defaults then follow it: a conversion's units).
    resets: tuple[str, ...] = ()
    # Kept and checked, but not drawn in the settings (a group's folded state, changed on the board).
    hidden: bool = False
    # A checker of the widget's own for this field, when the plain rules are not enough.
    checker: Callable[[Any], Any] | None = field(default=None, compare=False)

    def fallback(self) -> Any:
        if self.default is not None:
            return self.default
        if self.type == "choice":
            return self.options[0][0] if self.options else ""
        if self.type == "switch":
            return False
        if self.type in ("list", "zones", "links"):
            return []
        return None if self.type in ("place", "unit") else ""


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def place(value: Any) -> dict[str, Any] | None:
    """A place on the map: a name, a latitude and a longitude."""
    if not isinstance(value, dict):
        return None
    try:
        latitude, longitude = float(value["latitude"]), float(value["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    name = _text(value.get("name"), 80)
    return {"name": name or f"{latitude:.2f}, {longitude:.2f}", "latitude": latitude, "longitude": longitude}


def zones(value: Any) -> list[dict[str, str]]:
    """Time zones with a label of the person's own, each once."""
    from zoneinfo import available_timezones

    known = available_timezones()
    found: list[dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        zone = str(item.get("zone") or "")
        if zone in known and all(other["zone"] != zone for other in found):
            found.append({"zone": zone, "label": _text(item.get("label"), 30)})
    return found[:MAX_CLOCKS]


def links(value: Any) -> list[dict[str, str]]:
    """Web addresses with a label of the person's own."""
    found: list[dict[str, str]] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")) or len(url) > 2000:
            continue
        found.append({"url": url, "label": _text(item.get("label"), 40)})
    return found[:MAX_LINKS]


def _entries(spec: Field, value: Any) -> list[str]:
    rule = re.compile(spec.pattern) if spec.pattern else None
    found: list[str] = []
    for item in value if isinstance(value, list) else []:
        entry = str(item or "").strip()
        if spec.upper:
            entry = entry.upper()
        if spec.url:
            if not entry.lower().startswith(("http://", "https://")) or len(entry) > 500:
                continue
        elif rule and not rule.match(entry):
            continue
        if entry and entry not in found:
            found.append(entry)
    return found[: spec.max_items] if spec.max_items else found


def _one(spec: Field, value: Any) -> Any:
    if spec.checker is not None:
        return spec.checker(value)
    if spec.type == "choice":
        allowed = [option for option, _ in spec.options]
        return value if value in allowed else spec.fallback()
    if spec.type == "switch":
        # Left out means the default; only a real true or false changes it.
        return value if isinstance(value, bool) else bool(spec.fallback())
    if spec.type == "text":
        return _text(value, spec.max_length) or spec.fallback()
    if spec.type == "list":
        return _entries(spec, value)
    if spec.type == "place":
        return place(value)
    if spec.type == "zones":
        return zones(value)
    if spec.type == "links":
        return links(value)
    if spec.type == "unit":
        return str(value) if isinstance(value, str) and UNIT.match(value) else None
    return None


def check(fields: tuple[Field, ...], given: Any) -> dict[str, Any]:
    """Only the settings these fields describe, each checked; anything else is dropped. A place or a
    unit not chosen yet is left out rather than stored empty."""
    values = given if isinstance(given, dict) else {}
    chosen: dict[str, Any] = {}
    for spec in fields:
        value = _one(spec, values.get(spec.key))
        if value is not None:
            chosen[spec.key] = value
    return chosen


def describe(fields: tuple[Field, ...]) -> list[dict[str, Any]]:
    """The fields as the dashboard draws them."""
    shown = []
    for spec in fields:
        if spec.hidden:
            continue
        entry: dict[str, Any] = {"key": spec.key, "type": spec.type, "label": spec.label}
        for name in ("hint", "placeholder"):
            if getattr(spec, name):
                entry[name] = getattr(spec, name)
        if spec.type == "choice":
            entry["options"] = [{"value": value, "label": label} for value, label in spec.options]
        if spec.type == "list":
            entry |= {"max_items": spec.max_items, "upper": spec.upper, "url": spec.url}
            if spec.pattern:
                entry["pattern"] = spec.pattern
        if spec.type == "text":
            entry["max_length"] = spec.max_length
        if spec.resets:
            entry["resets"] = list(spec.resets)
        if spec.when:
            entry["when"] = {"key": spec.when[0], "value": spec.when[1]}
        entry["default"] = spec.fallback()
        shown.append(entry)
    return shown
