"""How Mu3Lab looks for each person: kept with them, so every device they sign in on looks the same.

A named theme sets the accent colour, how round corners are, how close together things sit, and the
Home board's backdrop and tiles (the dashboard holds the themes themselves). The person can then change
any of those on top of it. A device can keep its own choice instead (the dashboard keeps that one).
"""

from __future__ import annotations

import re
from typing import Any

from ctl.store import records

SCOPE = "appearance"
MODES = ("system", "light", "dark")
THEME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
ACCENT = re.compile(r"^#[0-9a-fA-F]{6}$")
# "theme": what the theme says.
ROUNDNESS = ("theme", "sharp", "soft", "round")
DENSITY = ("theme", "compact", "comfortable", "spacious")
TEXT = ("small", "default", "large")
# App icons: on a tinted tile (the default), the glyph alone, or one quiet colour.
ICONS = ("tiles", "plain", "mono")
# Cards on every page: as the theme draws them, or filled, outlined or frosted glass on any theme;
# and how much of the backdrop shows through them (percent).
CARDS = ("theme", "filled", "outlined", "frosted")
MOST_SEE_THROUGH = 60
DEFAULTS: dict[str, Any] = {
    "mode": "system",
    "theme": "mu3lab",
    "accent": "",
    "roundness": "theme",
    "density": "theme",
    "text": "default",
    "icons": "tiles",
    "cards": "theme",
    "see_through": 0,
}


def checked(value: Any) -> dict[str, Any]:
    given = value if isinstance(value, dict) else {}
    accent = str(given.get("accent") or "")
    theme = str(given.get("theme") or "")

    def one(key: str, allowed: tuple[str, ...]) -> str:
        value = given.get(key)
        return str(value) if value in allowed else str(DEFAULTS[key])

    return {
        "mode": one("mode", MODES),
        "theme": theme if THEME.match(theme) else DEFAULTS["theme"],
        "accent": accent.lower() if ACCENT.match(accent) else "",
        "roundness": one("roundness", ROUNDNESS),
        "density": one("density", DENSITY),
        "text": one("text", TEXT),
        "icons": one("icons", ICONS),
        "cards": one("cards", CARDS),
        "see_through": _percent(given.get("see_through")),
    }


def _percent(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(0, min(MOST_SEE_THROUGH, round(value)))


def read(uid: str) -> dict[str, Any]:
    return checked(records.get(SCOPE, uid)) if uid else dict(DEFAULTS)


def save(uid: str, value: Any) -> dict[str, Any]:
    chosen = checked(value)
    records.put(SCOPE, uid, chosen)
    return chosen
