"""Each person's Home board: which widgets they show, where, and at what size.

The board is a grid as wide as the page, with as many columns as the person chooses (``COLUMN_CHOICES``)
and rows of a fixed height; it grows downward. Each widget sits at column ``x``, row ``y`` and takes ``w``
columns and ``h`` rows, so it can be moved and sized freely; gaps are allowed. A phone shows the same
widgets in its own order (``phone_order``; until the person changes it, the computer's, top-left first),
small ones side by side (``phone_half``). Each person edits only their own board; anyone who has not
changed theirs sees the household board an administrator shared (``household``), else the Today page.

The ready-made pages (``PRESETS``, and Today) fill themselves from the apps installed until they are
changed, grouped by the computer each app runs on when there are several (``arranged``): a heading
(kind ``computer``) that says how that computer is doing, then its widgets.

A group (kind ``group``) is a titled card holding other widgets on a small grid of its own: its
``children`` sit at columns and rows counted from the group's top-left, as many columns across as the
group is wide, and the group is one row (its title) taller than what it holds. Groups do not nest.

A person can keep several boards as tabs (``tabs``): each tab is a whole board with its own columns,
placement, widgets and look (``look_of``: what is behind the widgets, and how they sit on it). Someone
who never changed theirs has the ready-made ones; a board saved before tabs existed reads as that one tab.
Home opens on the tab the person had open last (``show``), on any device.

Any widget can carry its own ``title`` (shown in place of its kind's name) and ``hide_title`` (no title
bar outside edit mode). A group keeps its title in its settings, with ``collapsed`` (only its title bar
shows, and the widgets below it move up while it stays collapsed).

Each kind's size limits are set on a 12-column grid and scaled to the person's columns. Each kind
declares its settings once (``Kind.fields``, ctl/home/widget_fields.py): they are checked here, so a board
read back is always one the dashboard can draw, and the dashboard draws the settings from the same
list. Kinds with data of Mu3Lab's own (``Kind.read``) are read like an app's widget. Widgets only an
administrator may use are dropped from anyone else's board.
"""

from __future__ import annotations

import math
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ctl.catalog.platform_apps import by_capability
from ctl.home import app_widgets, home_widgets
from ctl.home.widget_fields import Field, check, describe
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.store import records
from ctl.store.control_state import ControlState

SCOPE = "home_board"
# Kinds' sizes are written for this many columns; a board with other columns scales them.
BASE_COLUMNS = 12
# Big tiles, standard, or fine placement. A board saved with another count (4, 8 or 16 before
# 2026-11-27) is scaled to the nearest of these when it is read (``columns_of``, ``_rescaled``).
COLUMN_CHOICES = (6, 12, 24)
# How widgets sit, chosen by each person: where they are put (gaps allowed), or packed to the top.
PLACEMENTS = ("free", "gravity")
COLUMNS = BASE_COLUMNS
# A board laid out before the grid could be chosen: four columns, rows twice today's height.
LEGACY_COLUMNS = 4
LEGACY_ROW = 2
# Only guards against a nonsense position; a board has no limit on how many widgets it holds.
MAX_ROW = 10_000
MAX_SYMBOLS = 12
SYMBOL = r"^[A-Z0-9.^=\-]{1,15}$"
WIDGET_ID = re.compile(r"^[a-z0-9-]{1,40}$")
MAX_TABS = 12
MAX_TAB_NAME = 30
FIRST_TAB = "home"
# The household board: arranged by an administrator, where new people start and anyone can return to.
HOUSEHOLD = "household"

FORECAST_DAYS = (3, 5, 7, 10, 14)
STOCK_RANGES = (
    ("1d", "Today"),
    ("5d", "5 days"),
    ("1mo", "1 month"),
    ("6mo", "6 months"),
    ("ytd", "This year"),
    ("1y", "1 year"),
    ("5y", "5 years"),
)
CONVERT_KINDS = (
    ("length", "Length"),
    ("weight", "Weight"),
    ("temperature", "Temperature"),
    ("volume", "Volume"),
    ("cooking", "Cooking"),
    ("speed", "Speed"),
    ("area", "Area"),
    ("data", "Data"),
    ("currency", "Currency"),
)
MOVER_LISTS = (("gainers", "Top gainers"), ("losers", "Top losers"), ("active", "Most traded"), ("mine", "My tickers"))
# What an app's widget shows: its figures and its list, or only one of them.
APP_SHOWS = (("both", "Both"), ("figures", "Figures"), ("list", "List"))
# A widget's own look: "" a card, "plain" no box (its contents on the backdrop), "tinted" filled with its tint.
WIDGET_STYLES = ("", "plain", "tinted")
GROUP_COLOURS = (
    ("", "None"),
    ("blue", "Blue"),
    ("green", "Green"),
    ("amber", "Amber"),
    ("red", "Red"),
    ("violet", "Violet"),
    ("teal", "Teal"),
    ("pink", "Pink"),
)
TINTS = tuple(value for value, _label in GROUP_COLOURS)


@dataclass(frozen=True)
class Kind:
    # Smallest and largest size, and the size a newly added one starts at: (columns of 12, rows).
    smallest: tuple[int, int]
    largest: tuple[int, int]
    start: tuple[int, int]
    admin_only: bool = False
    # Its settings, declared once (ctl/home/widget_fields.py): checked here, drawn by the dashboard.
    fields: tuple[Field, ...] = ()
    # Mu3Lab's own data for it, read through the same path as an app widget's (cached, last figures
    # kept, the same states): given its checked settings, returns what ``HomeWidgetOwn`` holds.
    read: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    refresh_seconds: int = 300
    # The capability of the app it works through (the calendar's, the assistant's voice), so the board
    # knows which computer it depends on.
    uses: str = ""


def _app_behind(kind: str) -> str:
    """The app one of Mu3Lab's own widgets works through ("" for none, or none in the catalog)."""
    own = KINDS.get(kind)
    if own is None or not own.uses:
        return ""
    try:
        return by_capability(own.uses).id
    except ValueError:
        return ""


def _minutes(low: int, high: int, default: int) -> Callable[[Any], int]:
    """A whole number of minutes, kept within ``low`` and ``high`` (the widget changes it a minute at a time)."""

    def check(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return default
        try:
            return min(high, max(low, int(value)))
        except ValueError:
            return default

    return check


TICKERS = Field(
    "symbols",
    "list",
    "Tickers",
    hint="Yahoo Finance symbols: add the exchange for stocks outside the US (.TO for Toronto, .L for London). "
    "Prices may be delayed.",
    max_items=MAX_SYMBOLS,
    pattern=SYMBOL,
    upper=True,
    placeholder="AAPL, VFV.TO, BTC-USD",
)

KINDS: dict[str, Kind] = {
    "apps": Kind(
        (2, 2),
        (12, 8),
        (6, 3),
        fields=(
            Field(
                "machine",
                "choice",
                "Shows apps from",
                options=(("board", "The computer you're viewing"), ("all", "Every computer")),
            ),
        ),
    ),
    "weather": Kind(
        (2, 2),
        (12, 8),
        (4, 4),
        fields=(
            Field("place", "place", "Place"),
            Field("units", "choice", "Units", options=(("celsius", "°C"), ("fahrenheit", "°F"))),
            Field(
                "days",
                "choice",
                "Days",
                hint="At most this many; a small widget shows the days that fit.",
                options=tuple((days, str(days)) for days in FORECAST_DAYS),
                default=7,
            ),
        ),
        read=home_widgets.weather_view,
        refresh_seconds=600,
    ),
    "calendar": Kind(
        (2, 2),
        (12, 14),
        (4, 4),
        fields=(
            Field(
                "view",
                "choice",
                "Opens on",
                hint="Upcoming lists your next events day by day. You can switch right on the widget too; "
                "a small widget always shows Upcoming.",
                options=(("upcoming", "Upcoming"), ("week", "Week"), ("month", "Month")),
            ),
            Field("week_start", "choice", "Weeks start on", options=(("sunday", "Sunday"), ("monday", "Monday"))),
        ),
        uses="files_calendar",
    ),
    "stocks": Kind(
        (2, 2),
        (12, 10),
        (4, 4),
        fields=(
            Field(
                "range",
                "choice",
                "Compare with",
                hint="The change and the line cover this stretch.",
                options=STOCK_RANGES,
            ),
            TICKERS,
        ),
        read=home_widgets.stocks_view,
        refresh_seconds=60,
    ),
    "ask": Kind(
        (3, 2), (12, 14), (4, 4), fields=(Field("chat", "text", hidden=True, max_length=40),), uses="model_proxy"
    ),
    "search": Kind(
        (3, 2),
        (12, 14),
        (4, 4),
        fields=(Field("mode", "choice", hidden=True, options=(("web", ""), ("fetch", ""))),),
        uses="web_search",
    ),
    "thermostat": Kind((2, 2), (6, 8), (4, 5)),
    "dictate": Kind((2, 2), (12, 8), (4, 3), uses="speech"),
    "automations": Kind((3, 2), (12, 10), (4, 4)),
    "app-switches": Kind(
        (2, 2),
        (12, 12),
        (4, 4),
        admin_only=True,
        fields=(Field("apps", "list", hidden=True, max_items=40, pattern=r"^[a-z0-9-]{1,40}$"),),
    ),
    "talk": Kind((2, 2), (12, 10), (4, 4), uses="voice_assistant"),
    # Focus and break lengths are changed on the widget itself, a minute at a time.
    "pomodoro": Kind(
        (2, 2),
        (6, 6),
        (3, 3),
        fields=(
            Field("focus", "text", hidden=True, checker=_minutes(1, 120, 25)),
            Field("short", "text", hidden=True, checker=_minutes(1, 60, 5)),
            Field("long", "text", hidden=True, checker=_minutes(1, 60, 15)),
            Field(
                "rounds",
                "choice",
                "Long break after",
                options=(("4", "4 rounds"), ("2", "2 rounds"), ("3", "3 rounds"), ("5", "5 rounds"), ("6", "6 rounds")),
            ),
            Field("sound", "switch", "Chime when time is up", default=True),
        ),
    ),
    "camera": Kind((3, 2), (12, 12), (6, 4), admin_only=True),
    "group": Kind(
        (2, 2),
        (12, 60),
        (6, 3),
        fields=(
            Field("title", "text", "Title", default="Group", placeholder="Group"),
            Field("colour", "choice", "Colour", hint="A tint for the group's card.", options=GROUP_COLOURS),
            Field("collapsed", "switch", hidden=True),
        ),
    ),
    "clock": Kind(
        (2, 1),
        (12, 6),
        (3, 2),
        fields=(
            Field("local", "switch", "This device's time first", default=True),
            Field("zones", "zones", "Other places"),
            Field("hours", "choice", "Hours", options=(("auto", "As this device"), ("12", "12 h"), ("24", "24 h"))),
            Field("seconds", "switch", "Seconds"),
            Field("date", "switch", "Today's date", default=True),
        ),
    ),
    "bookmarks": Kind(
        (2, 1),
        (12, 10),
        (4, 2),
        fields=(
            Field("layout", "choice", "Show as", options=(("tiles", "Tiles"), ("list", "List"))),
            Field("links", "links", "Links"),
        ),
    ),
    "convert": Kind(
        (2, 2),
        (12, 6),
        (4, 3),
        fields=(
            Field(
                "kind",
                "choice",
                "Opens on",
                hint="You can switch what it converts right in the widget too; this is where it starts.",
                options=CONVERT_KINDS,
                resets=("from", "to"),
            ),
            Field("from", "unit", "From"),
            Field("to", "unit", "To"),
        ),
    ),
    "rss": Kind(
        (2, 2),
        (12, 14),
        (4, 4),
        fields=(
            Field(
                "feeds",
                "list",
                "Feeds",
                hint="Most news sites and blogs have one, often ending in /feed or /rss. Mu3Lab reads them, so only "
                "public addresses work.",
                max_items=8,
                url=True,
                placeholder="Feed address (RSS or Atom)",
            ),
            Field("summaries", "switch", "Short summaries", hint="Under each title, when the widget is tall enough."),
        ),
        read=home_widgets.feeds_view,
        refresh_seconds=900,
    ),
    # Hidden fields and the Machine widget follow the board's machine; an empty ``machine`` means that.
    "resources": Kind((2, 2), (12, 6), (4, 2), fields=(Field("machine", "text", hidden=True, max_length=60),)),
    "machine": Kind((2, 2), (12, 8), (4, 3), admin_only=True),
    # A heading over one computer's widgets: its name, whether it is awake, and a way to wake it.
    "computer": Kind((4, 1), (12, 1), (12, 1), fields=(Field("machine", "text", hidden=True, max_length=60),)),
    "movers": Kind(
        (2, 1),
        (12, 4),
        (12, 1),
        fields=(
            Field(
                "list",
                "choice",
                "Shows",
                hint="Gainers, losers and most traded are Yahoo Finance's US lists for today.",
                options=MOVER_LISTS,
            ),
            Field(
                "symbols",
                "list",
                "Tickers",
                max_items=MAX_SYMBOLS * 2,
                pattern=SYMBOL,
                upper=True,
                placeholder="AAPL, VFV.TO, BTC-USD",
                when=("list", "mine"),
            ),
            Field(
                "still",
                "switch",
                "Keep it still",
                hint="Show the list without running it along. A device set to reduce motion always does.",
            ),
        ),
        read=home_widgets.movers_view,
        refresh_seconds=300,
    ),
}
GROUP = "group"
MAX_TITLE = 40
# An app's figures widget: which half it shows.
APP_FIELDS = (
    Field(
        "show",
        "choice",
        "Show",
        hint="The headline figures, the list under them, or both. A widget with only one of them always shows it.",
        options=APP_SHOWS,
    ),
)


def scaled(width: int, columns: int, *, up: bool = False) -> int:
    """A width written for ``BASE_COLUMNS`` on a board of ``columns`` (at least one column)."""
    exact = width * columns / BASE_COLUMNS
    return max(1, min(columns, math.ceil(exact) if up else round(exact)))


def limits(kind: Kind, columns: int) -> tuple[int, int, int, int]:
    """(min w, max w, min h, max h) of a kind on a board of ``columns``."""
    return (
        scaled(kind.smallest[0], columns, up=True),
        scaled(kind.largest[0], columns),
        kind.smallest[1],
        kind.largest[1],
    )


class BoardError(ValueError):
    """A board the dashboard sent that cannot be saved; the message is for the person."""


def fields_of(kind: str) -> tuple[Field, ...]:
    """A kind's declared settings: Mu3Lab's own, or an app's figures widget's."""
    if kind in KINDS:
        return KINDS[kind].fields
    widget = app_widgets.find(kind, is_admin=True)
    return APP_FIELDS if widget is not None and widget.spec.view == "figures" else ()


def settings(kind: str, value: Any) -> dict[str, Any]:
    """Only the settings each kind understands, each checked; anything else is dropped. An app's widget
    drawn its own way (a note, a slideshow) checks its own (``<widget>_settings``)."""
    given = value if isinstance(value, dict) else {}
    if app_widgets.SEPARATOR in kind and kind not in KINDS:
        return check(fields_of(kind), given) | app_widgets.own_settings(kind, given)
    return check(fields_of(kind), given)


def _number(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def kind_of(name: str, *, is_admin: bool) -> Kind | None:
    """A kind this person may have on their board: Mu3Lab's own, or a widget an app offers.

    An app widget stays valid after its app is removed; it then says so, and the person removes it.
    """
    kind = KINDS.get(name)
    if kind is None:
        widget = app_widgets.find(name, is_admin=is_admin)
        if widget is None:
            return None
        spec = widget.spec
        kind = Kind(spec.smallest, spec.largest, spec.start, admin_only=widget.admin_only)
    return None if kind.admin_only and not is_admin else kind


def _widget(value: Any, *, is_admin: bool, columns: int, space: int, nested: bool) -> dict[str, Any] | None:
    """One widget, checked: sizes from the board's ``columns``, placed within ``space`` columns (a group's
    width, inside one). ``nested``: inside a group, where another group is not allowed."""
    if not isinstance(value, dict):
        return None
    if nested and value.get("kind") == GROUP:
        return None
    kind = kind_of(str(value.get("kind")), is_admin=is_admin)
    if kind is None:
        return None
    widget_id = str(value.get("id") or "")
    if not WIDGET_ID.match(widget_id):
        widget_id = new_id(str(value["kind"]))
    min_w, max_w, min_h, max_h = limits(kind, columns)
    width = min(max(_number(value.get("w"), scaled(kind.start[0], columns)), min_w), max_w, space)
    height = min(max(_number(value.get("h"), kind.start[1]), min_h), max_h)
    placed = "x" in value and "y" in value
    return {
        "id": widget_id,
        "kind": str(value["kind"]),
        "x": min(max(_number(value.get("x"), 0), 0), space - width) if placed else -1,
        "y": min(max(_number(value.get("y"), 0), 0), MAX_ROW) if placed else -1,
        "w": width,
        "h": height,
        # A phone shows the board as one column; some widgets are only worth a computer screen.
        "hide_on_phone": value.get("hide_on_phone") is True,
        # Its place in the phone's own order, and half as wide there; neither until the person chooses.
        "phone_order": _phone_order(value.get("phone_order")),
        "phone_half": value["phone_half"] if isinstance(value.get("phone_half"), bool) else None,
        # The person's own name for it (a group's is in its settings), and no title bar outside edit mode.
        "title": "" if value.get("kind") == GROUP else " ".join(str(value.get("title") or "").split())[:MAX_TITLE],
        "hide_title": value.get("hide_title") is True and value.get("kind") != GROUP,
        # Its own look on the board: a tint (one of the group colours) and how it sits there.
        "tint": value.get("tint") if value.get("tint") in TINTS and value.get("kind") != GROUP else "",
        "style": value.get("style") if value.get("style") in WIDGET_STYLES else "",
        "settings": settings(str(value["kind"]), value.get("settings")),
    }


def _phone_order(value: Any) -> int | None:
    return min(max(value, 0), MAX_ROW) if isinstance(value, int) and not isinstance(value, bool) else None


def new_id(kind: str) -> str:
    return f"{kind}-{secrets.token_hex(3)}"


def _fits(taken: set[tuple[int, int]], x: int, y: int, w: int, h: int) -> bool:
    return all((col, row) not in taken for col in range(x, x + w) for row in range(y, y + h))


def _take(taken: set[tuple[int, int]], widget: dict[str, Any]) -> None:
    taken.update(
        (col, row)
        for col in range(widget["x"], widget["x"] + widget["w"])
        for row in range(widget["y"], widget["y"] + widget["h"])
    )


def _settle(board: list[dict[str, Any]], columns: int) -> None:
    """Place widgets with no position (or one that overlaps another) in the first space that fits, in order."""
    taken: set[tuple[int, int]] = set()
    waiting = []
    for widget in board:
        if widget["x"] >= 0 and _fits(taken, widget["x"], widget["y"], widget["w"], widget["h"]):
            _take(taken, widget)
        else:
            waiting.append(widget)
    for widget in waiting:
        y = 0
        while True:
            spot = next(
                (x for x in range(columns - widget["w"] + 1) if _fits(taken, x, y, widget["w"], widget["h"])),
                None,
            )
            if spot is not None:
                widget["x"], widget["y"] = spot, y
                _take(taken, widget)
                break
            y += 1


def columns_of(value: Any) -> int:
    """The column choice nearest to ``value``: a board saved with 4 or 8 columns reads as 6, one with 16 as 12."""
    number = _number(value, BASE_COLUMNS)
    if number in COLUMN_CHOICES:
        return number
    if number <= 0:
        return BASE_COLUMNS
    return min(COLUMN_CHOICES, key=lambda choice: (abs(choice - number), -choice))


def _rescaled(widgets: Any, was: int, now: int) -> Any:
    """Widgets laid out for ``was`` columns, keeping their place and share of the width on ``now``."""
    if was == now or not isinstance(widgets, list):
        return widgets
    ratio = now / was

    def fit(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        moved = dict(value)
        for key in ("x", "w"):
            if key in moved:
                moved[key] = max(0 if key == "x" else 1, round(_number(moved[key], 0) * ratio))
        if isinstance(moved.get("children"), list):
            moved["children"] = [fit(child) for child in moved["children"]]
        return moved

    return [fit(value) for value in widgets]


def clean(widgets: Any, *, is_admin: bool, columns: int = BASE_COLUMNS) -> list[dict[str, Any]]:
    """The board as it is stored and drawn: known kinds, sizes in range, ids unique, nothing overlapping."""
    if not isinstance(widgets, list):
        raise BoardError("The board must be a list of widgets.")
    return _cleaned(widgets, is_admin=is_admin, columns=columns, space=columns, seen=set())


def _cleaned(
    widgets: list[Any], *, is_admin: bool, columns: int, space: int, seen: set[str], nested: bool = False
) -> list[dict[str, Any]]:
    board: list[dict[str, Any]] = []
    for value in widgets:
        widget = _widget(value, is_admin=is_admin, columns=columns, space=space, nested=nested)
        if widget is None:
            continue
        while widget["id"] in seen:
            widget["id"] = new_id(widget["kind"])
        seen.add(widget["id"])
        if widget["kind"] == GROUP:
            given = value.get("children")
            children = _cleaned(
                given if isinstance(given, list) else [],
                is_admin=is_admin,
                columns=columns,
                space=widget["w"],
                seen=seen,
                nested=True,
            )
            widget["children"] = children
            # One row for the title, then as many as its widgets reach down to.
            bottom = max((child["y"] + child["h"] for child in children), default=0)
            _, _, min_h, max_h = limits(KINDS[GROUP], columns)
            widget["h"] = min(max(bottom + 1, min_h), max_h)
        board.append(widget)
    _settle(board, space)
    return board


def _upgrade(widgets: list[Any]) -> list[Any]:
    """A board saved before positions: four columns in saved order, as widths and heights on today's grid."""
    factor = BASE_COLUMNS // LEGACY_COLUMNS
    return [
        {key: item for key, item in value.items() if key not in ("x", "y")}
        | {"w": _number(value.get("w"), 1) * factor, "h": _number(value.get("h"), 1) * LEGACY_ROW}
        for value in widgets
        if isinstance(value, dict)
    ]


def placement_of(value: Any) -> str:
    return value if value in PLACEMENTS else PLACEMENTS[0]


# How a board looks behind its widgets (each tab its own): the theme's backdrop, a gradient, a picture
# the person uploaded, or a photo from a photo app's album; how blurred and dimmed it is; and how the
# widgets sit on it.
BACKGROUNDS = ("theme", "none", "gradient", "picture", "album")
GRADIENTS = ("aurora", "dusk", "ocean", "forest", "ember", "slate", "dawn", "night")
TILES = ("theme", "filled", "outlined", "frosted")
PICTURE_ID = re.compile(r"^[0-9a-f]{16,64}\.(jpg|png|webp)$")
ALBUM_ID = re.compile(r"^[A-Za-z0-9-]{1,80}$")
LOOK: dict[str, Any] = {
    "background": "theme",
    "gradient": "aurora",
    "picture": "",
    "album": "",
    "blur": 0,
    "dim": 20,
    "see_through": 0,
    "tile": "theme",
}


def _between(value: Any, low: int, high: int, default: int) -> int:
    return min(max(_number(value, default), low), high)


def look_of(value: Any) -> dict[str, Any]:
    """A board's look, each part checked; anything not understood is the default."""
    given = value if isinstance(value, dict) else {}
    background = given.get("background")
    # Boards saved before the album background had its own name called it after the photo app.
    if background not in BACKGROUNDS and app_widgets.offers_view(str(background), "slideshow"):
        background = "album"
    picture = str(given.get("picture") or "")
    album = str(given.get("album") or "")
    return {
        "background": background if background in BACKGROUNDS else LOOK["background"],
        "gradient": given.get("gradient") if given.get("gradient") in GRADIENTS else LOOK["gradient"],
        "picture": picture if PICTURE_ID.match(picture) else "",
        "album": album if ALBUM_ID.match(album) else "",
        "blur": _between(given.get("blur"), 0, 24, LOOK["blur"]),
        "dim": _between(given.get("dim"), 0, 80, LOOK["dim"]),
        "see_through": _between(given.get("see_through"), 0, 70, LOOK["see_through"]),
        "tile": given.get("tile") if given.get("tile") in TILES else LOOK["tile"],
    }


@dataclass(frozen=True)
class Board:
    widgets: list[dict[str, Any]]
    columns: int
    placement: str
    # False until the person changes their board: they see the household board (or the starter set).
    customized: bool
    # Which tab this is, and every tab's id and name in the person's order.
    tab: str = FIRST_TAB
    tabs: tuple[dict[str, str], ...] = ({"id": FIRST_TAB, "name": "Home"},)
    look: dict[str, Any] | None = None
    # Whether an administrator has shared a household board (to start from, or go back to).
    household: bool = False
    # Ready-made boards the person removed (or never had room for) that "+" can bring back.
    addable: tuple[dict[str, str], ...] = ()
    # The person arranged it before today's ready-made layout, which they can look at (``answer_layout``).
    new_layout: bool = False


def _tab_name(value: Any, fallback: str = "Board") -> str:
    return " ".join(str(value or "").split())[:MAX_TAB_NAME] or fallback


def _record(uid: str) -> dict[str, Any]:
    return records.get(SCOPE, uid) if uid else {}


def _home_id() -> str:
    try:
        return registry.home().id
    except LookupError:
        return "home"


def _upgrade_record(saved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """A stored record as boards by machine id. A record saved before machines (tabs, or a board, at
    the top) is the home machine's; the new shape is written on the next save."""
    if not isinstance(saved.get("machines"), dict):
        return {_home_id(): saved} if saved else {}
    boards = {key: value for key, value in saved["machines"].items() if isinstance(value, dict)}
    # Saved before the home machine was recorded: it was under "home" and is home's.
    if "home" in boards and _home_id() != "home":
        boards.setdefault(_home_id(), boards.pop("home"))
    return boards


def swap_machine_boards(saved: dict[str, Any], first: str, second: str) -> dict[str, Any]:
    """A stored record with the boards of two machines exchanged; what the record held for any other machine stays.

    A record from before machines is the first machine's (it was home), and one saved under
    ``"home"`` before the home machine was recorded is too.
    """
    if not saved:
        return saved
    boards = (
        {key: value for key, value in saved["machines"].items() if isinstance(value, dict)}
        if isinstance(saved.get("machines"), dict)
        else {first: saved}
    )
    if "home" in boards and first != "home":
        boards.setdefault(first, boards.pop("home"))
    swapped = {key: value for key, value in boards.items() if key not in {first, second}}
    if first in boards:
        swapped[second] = boards[first]
    if second in boards:
        swapped[first] = boards[second]
    return {"machines": swapped}


def swap_home(old_home: str, new_home: str, paths: RuntimePaths = RuntimePaths()) -> None:
    """The home machine changed: give the new home each board the old home had, and the old home the new home's.

    Boards are kept by machine id, and a person's Home board is the one of the machine they are
    looking at, so without this everyone would lose theirs. The household board moves the same way.
    """
    for name in records.names(SCOPE, paths):
        saved = records.get(SCOPE, name, paths)
        swapped = swap_machine_boards(saved, old_home, new_home)
        if swapped != saved:
            records.put(SCOPE, name, swapped, paths)


def _entry(saved: dict[str, Any], machine: str) -> dict[str, Any]:
    return _upgrade_record(saved).get(machine or _home_id(), {})


def _saved_tabs(uid: str, machine: str = "") -> list[dict[str, Any]]:
    """The person's tabs on a machine as stored; a board saved before tabs is its first and only tab."""
    saved = _entry(_record(uid), machine)
    if isinstance(saved.get("tabs"), list):
        tabs = []
        for value in saved["tabs"]:
            if isinstance(value, dict) and WIDGET_ID.match(str(value.get("id") or "")):
                tabs.append(value)
        if tabs:
            return tabs[:MAX_TABS]
    if "widgets" in saved:
        widgets = saved["widgets"] if "columns" in saved else _upgrade(saved["widgets"])
        return [
            {
                "id": FIRST_TAB,
                "name": "Home",
                "columns": saved.get("columns", BASE_COLUMNS),
                "placement": saved.get("placement"),
                "widgets": widgets,
            }
        ]
    return []


def _store(
    uid: str,
    tabs: list[dict[str, Any]],
    machine: str = "",
    shown: str | None = None,
    dismissed: list[str] | None = None,
) -> None:
    boards = _upgrade_record(_record(uid))
    key = machine or _home_id()
    keep = boards.get(key, {}).get("shown") if shown is None else shown
    gone = boards.get(key, {}).get("dismissed") or [] if dismissed is None else dismissed
    boards[key] = {"tabs": tabs} | ({"shown": keep} if keep else {}) | ({"dismissed": gone} if gone else {})
    records.put(SCOPE, uid, {"machines": boards})


def _pick(tabs: list[dict[str, Any]], tab: str) -> dict[str, Any] | None:
    return next((item for item in tabs if item["id"] == tab), tabs[0] if tabs else None)


def _names(tabs: list[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "id": str(item["id"]),
            "name": _tab_name(item.get("name"), "Home"),
            # A ready-made board that is no longer made (changed by hand, so kept) is an ordinary one now.
            "preset": str(item.get("preset") or "") if item.get("preset") in PRESET_BY_ID else "",
            "auto": bool(item.get("auto") or item.get("start")),
        }
        for item in tabs
    )


def _shape(tab: dict[str, Any], *, is_admin: bool) -> tuple[list[dict[str, Any]], int]:
    """A stored tab's widgets, checked, on its column choice (scaled when it was saved with another)."""
    saved = _number(tab.get("columns"), BASE_COLUMNS)
    columns = columns_of(saved)
    widgets = _rescaled(tab.get("widgets") or [], saved, columns) if saved > 0 else tab.get("widgets") or []
    return clean(widgets, is_admin=is_admin, columns=columns), columns


# --- Ready-made boards -------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    """A board that fills itself with the widgets of the installed apps that belong on it (manifest
    ``pages``, else the app's ``category``), until the person changes it."""

    id: str
    name: str
    categories: tuple[str, ...] = ()
    admin_only: bool = False


TODAY = Preset("today", "Today")
PRESETS = (
    Preset("household", "Household", ("home", "places", "finance")),
    Preset("media", "Media", ("media",)),
    Preset("system", "Computers", ("system", "ai", "automation"), admin_only=True),
)
# Today is the first board, so it is never added by itself; "+" offers it to whoever has another first board.
PRESET_BY_ID = {preset.id: preset for preset in (TODAY, *PRESETS)}
# Boards filled the way they are now; one a person arranged under an older number is offered the new layout.
LAYOUT = 2
# What the Computers board was called while it was "System"; the first board while it was "Home".
OLD_NAMES = {"system": "System", FIRST_TAB: "Home"}
# The first few widgets of each app (its most useful, in manifest order), so a board stays easy to read.
PER_APP = 2
# Ready-made rows hold at most this many widgets and are at most this tall.
PER_ROW = 4
ROW_HEIGHT = 4


def _auto_id(kind: str) -> str:
    return re.sub(r"[^a-z0-9-]", "-", kind.lower())[:34] + "-auto"


def _on_page(widget: Any, preset: Preset) -> bool:
    pages = widget.spec.pages
    return preset.id in pages if pages is not None else widget.app.manifest.category in preset.categories


def _from_apps(preset: Preset, *, is_admin: bool) -> list[tuple[str, str]]:
    """The page's widgets from installed apps, as (kind, app id), a few for each app."""
    taken: dict[str, int] = {}
    found = []
    # What people open the page for comes first; the figures only administrators see follow it.
    for widget in sorted(app_widgets.offered(is_admin=is_admin), key=lambda item: item.admin_only):
        if _on_page(widget, preset) and taken.get(widget.app.id, 0) < PER_APP:
            taken[widget.app.id] = taken.get(widget.app.id, 0) + 1
            found.append((widget.kind, widget.app.id))
    return found


def _computers() -> tuple[list[str], dict[str, str]]:
    """Every computer's id, home first, and the one each placed app runs on (an app not listed: home)."""
    try:
        state = ControlState.runtime()
        if state is None:
            return [], {}
        return [machine.id for machine in registry.all_machines()], state.placements()
    except LookupError:
        return [], {}


def _thermostat() -> list[str]:
    from ctl.home import thermostat

    try:
        return ["thermostat"] if thermostat.paired() else []
    except (OSError, ValueError):  # no secrets store to ask yet
        return []


def _automating(uid: str) -> list[str]:
    """The Automations widget, once the person has switched one on: it holds what waits for their OK."""
    chosen = (records.get("automations", uid) or {}).get("on") if uid else None
    on = isinstance(chosen, dict) and any(isinstance(item, dict) and item.get("on") is True for item in chosen.values())
    return ["automations"] if on else []


def arranged(sections: list[tuple[str, list[dict[str, Any]]]], *, is_admin: bool) -> list[dict[str, Any]]:
    """Widgets placed in full rows, one section after another. A section with a computer's id gets its
    heading. Rows share the width evenly (four, three or two; one alone takes half the page) and the height."""
    board: list[dict[str, Any]] = []
    y = 0
    for machine, widgets in sections:
        known = [(widget, kind) for widget in widgets if (kind := kind_of(widget["kind"], is_admin=is_admin))]
        if not known:
            continue
        if machine:
            heading = {"id": _auto_id(f"computer-{machine}"), "kind": "computer", "settings": {"machine": machine}}
            board.append(heading | {"x": 0, "y": y, "w": BASE_COLUMNS, "h": 1})
            y += 1
        rows = math.ceil(len(known) / PER_ROW)
        for index in range(rows):
            # As even as they go, fuller rows first: seven widgets are four and three.
            count = math.ceil(len(known) / (rows - index))
            row, known = known[:count], known[count:]
            width = BASE_COLUMNS // max(count, 2)
            height = min(ROW_HEIGHT, max(kind.start[1] for _widget, kind in row))
            for column, (widget, _kind) in enumerate(row):
                board.append(widget | {"x": column * width, "y": y, "w": width, "h": height})
            y += height
    return clean(board, is_admin=is_admin)


def _filled(own: list[Any], apps: list[tuple[str, str]], after: list[str], *, is_admin: bool) -> list[dict[str, Any]]:
    """Mu3Lab's own widgets, the apps', then ``after``, each under the computer it depends on. One computer
    (or nothing on another): no headings."""

    def widget(kind: str, machine: str = "") -> dict[str, Any]:
        given = {"machine": machine} if machine else {}
        return {"id": _auto_id(f"{kind}-{machine}" if machine else kind), "kind": kind, "settings": given}

    machines, placed = _computers()
    home = machines[0] if machines else ""
    away = {app: machine for app, machine in placed.items() if machine in machines and machine != home}
    where = {kind: away.get(app, home) for kind, app in apps}
    where |= {kind: away.get(_app_behind(kind), home) for kind in [*own, *after]}
    # Each computer has its own processor, memory and drives.
    everywhere = "resources" in own and len(machines) > 1
    grouped = everywhere or any(machine != home for machine in where.values())
    sections = []
    for machine in machines or [""]:
        items = []
        for kind in [*own, *(kind for kind, _app in apps), *after]:
            if kind == "resources" and everywhere:
                items.append(widget(kind, machine))
            elif where[kind] == machine:
                items.append(widget(kind))
        sections.append((machine if grouped else "", items))
    return arranged(sections, is_admin=is_admin)


def preset_widgets(preset: Preset, *, uid: str = "", is_admin: bool) -> list[dict[str, Any]]:
    """The page's widgets now, arranged; none while no installed app belongs on it."""
    if preset is TODAY:
        return today_widgets(uid, is_admin=is_admin)
    apps = _from_apps(preset, is_admin=is_admin)
    if not apps:
        return []
    own = {"household": _thermostat, "system": lambda: ["resources", "app-switches"]}.get(preset.id, list)()
    return _filled(own, apps, [], is_admin=is_admin)


def today_widgets(uid: str = "", *, is_admin: bool) -> list[dict[str, Any]]:
    """The first page: the day (weather, what is coming up), what the apps have for it, then Ask and the apps."""
    apps = _from_apps(TODAY, is_admin=is_admin)
    return _filled(["weather", "calendar", *_automating(uid)], apps, ["ask", "apps"], is_admin=is_admin)


def _on_home(machine: str) -> bool:
    return not machine or machine == _home_id()


def _tabs(uid: str, *, is_admin: bool, machine: str = "") -> tuple[list[dict[str, Any]], list[str]]:
    """The person's boards as they see them: their own tabs (or where boards start), with each
    ready-made board that has widgets and was not removed; boards that follow the household board or
    a preset are filled afresh. Also the presets "+" can add back."""
    stored = _saved_tabs(uid, machine)
    tabs = [dict(item) for item in stored] or [{"id": FIRST_TAB, "name": "", "start": True}]
    start = _start(machine, uid=uid, is_admin=is_admin) if any(tab.get("start") for tab in tabs) else {}
    for tab in tabs:
        if tab.get("start"):
            named = str(tab.get("name") or "")
            tab.update(start)
            # The person's own name for it stays; an old ready-made one follows the page's name now.
            tab["name"] = start["name"] if named in ("", OLD_NAMES[FIRST_TAB]) else named
    if not _on_home(machine):
        return tabs, []
    dismissed = set(_entry(_record(uid), machine).get("dismissed") or [])
    shown: list[dict[str, Any]] = []
    for tab in tabs:
        preset = PRESET_BY_ID.get(str(tab.get("preset") or ""))
        if preset is not None and preset.admin_only and not is_admin:
            continue
        if tab.get("auto"):
            tab["widgets"] = preset_widgets(preset, uid=uid, is_admin=is_admin) if preset is not None else []
            if preset is None or not tab["widgets"]:
                continue  # nothing for it now, or a ready-made board that is no longer made
            if tab.get("name") == OLD_NAMES.get(preset.id):
                tab["name"] = preset.name
        shown.append(tab)
    if not shown:
        # Every board they kept is one they may no longer see (an administrator's Computers board).
        shown = [{"id": FIRST_TAB, "start": True} | _start(machine, uid=uid, is_admin=is_admin)]
    following_today = any(tab.get("start") for tab in shown) and household(machine) is None
    addable = [] if following_today or any(tab.get("preset") == TODAY.id for tab in shown) else [TODAY.id]
    for preset in PRESETS:
        if (preset.admin_only and not is_admin) or any(tab.get("preset") == preset.id for tab in shown):
            continue
        widgets = preset_widgets(preset, is_admin=is_admin)
        if not widgets:
            continue
        if preset.id in dismissed or len(shown) >= MAX_TABS:
            addable.append(preset.id)
            continue
        shown.append(_preset_tab(preset, widgets))
    return shown, addable


def _preset_tab(preset: Preset, widgets: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": f"preset-{preset.id}",
        "name": preset.name,
        "preset": preset.id,
        "auto": True,
        "columns": BASE_COLUMNS,
        "placement": PLACEMENTS[0],
        "widgets": widgets,
    }


def _new_layout(tab: dict[str, Any], machine: str) -> bool:
    """Whether a ready-made layout exists for a board the person arranged before it, and they have not
    answered yet. The first board has none while a household board is what everyone starts from."""
    if tab.get("auto") or tab.get("start") or tab.get("layout") == LAYOUT or not _on_home(machine):
        return False
    return tab.get("preset") in PRESET_BY_ID or (tab.get("id") == FIRST_TAB and household(machine) is None)


def answer_layout(uid: str, tab: str, *, use: bool, is_admin: bool) -> None:
    """Take the new ready-made layout for a board (it fills itself again), or keep the person's own; either
    way they are not asked again."""
    tabs, _addable = _tabs(uid, is_admin=is_admin)
    target = next((item for item in tabs if item["id"] == tab), None)
    if target is None or not _new_layout(target, ""):
        return
    if use:
        _follow(target, _start("", uid=uid, is_admin=is_admin), uid=uid, is_admin=is_admin)
    target["layout"] = LAYOUT
    _store(uid, tabs)


def _follow(tab: dict[str, Any], start: dict[str, Any], *, uid: str, is_admin: bool) -> None:
    """Make a board fill itself again: a ready-made one from its apps, any other from where boards start."""
    preset = PRESET_BY_ID.get(str(tab.get("preset") or ""))
    if preset is None:
        name = tab.get("name")
        tab.update(start | {"start": True, "name": start["name"] if name == OLD_NAMES[FIRST_TAB] else name})
        return
    name = tab.get("name")
    tab.update(_preset_tab(preset, preset_widgets(preset, uid=uid, is_admin=is_admin)) | {"id": tab["id"]})
    tab["name"] = preset.name if name == OLD_NAMES.get(preset.id) else _tab_name(name, preset.name)


# --- The household board ---------------------------------------------------------------


def household(machine: str = "") -> dict[str, Any] | None:
    """The board an administrator shared for the household on a machine, as stored (None when there is none)."""
    saved = _entry(records.get(SCOPE, HOUSEHOLD), machine)
    return saved if isinstance(saved.get("widgets"), list) else None


def share_household(uid: str, tab: str = "", machine: str = "") -> None:
    """Make one of this administrator's boards the household board: its widgets, columns and look."""
    tabs, _addable = _tabs(uid, is_admin=True, machine=machine)
    chosen = _pick(tabs, tab) or tabs[0]
    widgets, columns = _shape(chosen, is_admin=True)
    placement, look = placement_of(chosen.get("placement")), look_of(chosen.get("look"))
    shared = _upgrade_record(records.get(SCOPE, HOUSEHOLD))
    name = _tab_name(chosen.get("name"), "Home")
    shared[machine or _home_id()] = {
        "widgets": widgets,
        "columns": columns,
        "placement": placement,
        "look": look,
        "name": name,
    }
    records.put(SCOPE, HOUSEHOLD, {"machines": shared})


def stop_household(machine: str = "") -> None:
    shared = _upgrade_record(records.get(SCOPE, HOUSEHOLD))
    shared.pop(machine or _home_id(), None)
    if shared:
        records.put(SCOPE, HOUSEHOLD, {"machines": shared})
    else:
        records.delete(SCOPE, HOUSEHOLD)


def _start_for_machine(machine: str) -> dict[str, Any]:
    """A first visit to another machine: its apps, its resources and (for administrators; ``clean``
    drops it for anyone else) its Machine widget. Each follows the board's machine."""
    return {
        "widgets": [
            {"id": "apps", "kind": "apps", "x": 0, "y": 0, "w": 6, "h": 3, "settings": {}},
            {"id": "resources", "kind": "resources", "x": 6, "y": 0, "w": 6, "h": 3, "settings": {}},
            {"id": "machine", "kind": "machine", "x": 0, "y": 3, "w": 6, "h": 3, "settings": {}},
        ],
        "columns": BASE_COLUMNS,
        "placement": PLACEMENTS[0],
    }


def _start(machine: str = "", *, uid: str = "", is_admin: bool = False) -> dict[str, Any]:
    """Where a board starts: the household board when there is one, else the Today page (another
    machine: its own starting board)."""
    shared = household(machine)
    if shared is None:
        if machine and machine != _home_id():
            return _start_for_machine(machine) | {"name": "Home"}
        return {
            "widgets": today_widgets(uid, is_admin=is_admin),
            "columns": BASE_COLUMNS,
            "placement": PLACEMENTS[0],
            "name": TODAY.name,
        }
    return {
        "widgets": shared["widgets"],
        "columns": columns_of(shared.get("columns")),
        "placement": placement_of(shared.get("placement")),
        "look": look_of(shared.get("look")),
        "name": _tab_name(shared.get("name"), "Home"),
    }


def load(uid: str, *, is_admin: bool, tab: str = "", machine: str = "") -> Board:
    """One of the person's boards (``tab``, else the one they had open last, else the first): its
    widgets, columns, placement and look, the names of all their tabs, and whether they changed
    anything from where they started. ``machine``: whose boards ("" is the home machine's)."""
    tabs, addable = _tabs(uid, is_admin=is_admin, machine=machine)
    shared = household(machine) is not None
    chosen = _pick(tabs, tab or str(_entry(_record(uid), machine).get("shown") or "")) or tabs[0]
    try:
        board, columns = _shape(chosen, is_admin=is_admin)
    except BoardError:
        board, columns = (today_widgets(uid, is_admin=is_admin) if chosen is tabs[0] else []), BASE_COLUMNS
    return Board(
        board,
        columns,
        placement_of(chosen.get("placement")),
        # Changed from where it started: not following the household board (or starter set), nor a preset.
        not (chosen.get("start") or chosen.get("auto")),
        str(chosen["id"]),
        _names(tabs),
        look_of(chosen.get("look")),
        shared,
        tuple({"id": key, "name": PRESET_BY_ID[key].name} for key in addable),
        _new_layout(chosen, machine),
    )


def save(
    uid: str,
    widgets: Any,
    *,
    is_admin: bool,
    columns: Any = BASE_COLUMNS,
    placement: Any = PLACEMENTS[0],
    tab: str = "",
    look: Any = None,
    machine: str = "",
) -> list[dict[str, Any]]:
    """Save one tab's board (``tab``, else the first); the other tabs stay as they are. ``look`` left
    out keeps the tab's look."""
    chosen = columns_of(columns)
    board = clean(widgets, is_admin=is_admin, columns=chosen)
    tabs, _addable = _tabs(uid, is_admin=is_admin, machine=machine)
    target = _pick(tabs, tab)
    if target is None or (tab and target["id"] != tab):
        raise BoardError("That page was removed. Reload Home.")
    if target.get("start") or target.get("auto"):
        target["layout"] = LAYOUT  # arranged from today's layout: there is no newer one to offer
    # Changed by hand: it stops following the household board or filling itself.
    target.update({"columns": chosen, "placement": placement_of(placement), "widgets": board, "start": False})
    target.pop("auto", None)
    if look is not None:
        target["look"] = look_of(look)
    _store(uid, tabs, machine)
    return board


def show(uid: str, tab: str, machine: str = "", *, is_admin: bool = False) -> None:
    """Remember the board the person has open, so Home opens there next time, on any device."""
    tabs, _addable = _tabs(uid, is_admin=is_admin, machine=machine)
    # Nothing to remember while the person has only ever looked at where boards start.
    if not _saved_tabs(uid, machine) and tabs and tab == tabs[0]["id"]:
        return
    if any(item["id"] == tab for item in tabs) and _entry(_record(uid), machine).get("shown") != tab:
        _store(uid, tabs, machine, shown=tab)


def reset(uid: str, tab: str = "", machine: str = "", *, is_admin: bool = False) -> None:
    """Back to where that board started: a ready-made board fills itself again; any other follows
    the household board (else the starter set) again."""
    tabs, _addable = _tabs(uid, is_admin=is_admin, machine=machine)
    target = _pick(tabs, tab)
    if target is None:
        return
    preset = PRESET_BY_ID.get(str(target.get("preset") or ""))
    if preset is None and len(_saved_tabs(uid, machine)) <= 1:
        # Their only board: forget it all, so it starts again as a first visit would.
        boards = _upgrade_record(_record(uid))
        boards.pop(machine or _home_id(), None)
        if boards:
            records.put(SCOPE, uid, {"machines": boards})
        else:
            records.delete(SCOPE, uid)
        return
    _follow(target, _start(machine, uid=uid, is_admin=is_admin), uid=uid, is_admin=is_admin)
    _store(uid, tabs, machine)


def save_tabs(
    uid: str, wanted: Any, machine: str = "", *, is_admin: bool = False
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, str], ...]]:
    """Rename, reorder, add and remove tabs in one go: ``wanted`` is the whole list, in order. A tab
    without a known id is new: empty, or a ready-made board (``preset``) brought back. A tab left out
    is removed with its widgets; a ready-made one stays away until "+" adds it again."""
    if not isinstance(wanted, list) or not wanted:
        raise BoardError("Keep at least one page.")
    if len(wanted) > MAX_TABS:
        raise BoardError(f"Keep at most {MAX_TABS} pages.")
    tabs, _addable = _tabs(uid, is_admin=is_admin, machine=machine)
    known = {item["id"]: item for item in tabs}
    result: list[dict[str, Any]] = []
    for value in wanted:
        if not isinstance(value, dict):
            continue
        tab_id = str(value.get("id") or "")
        name = _tab_name(value.get("name"))
        if tab_id in known and all(item["id"] != tab_id for item in result):
            result.append({**known[tab_id], "name": name})
            continue
        preset = PRESET_BY_ID.get(str(value.get("preset") or ""))
        if preset is not None and not (preset.admin_only and not is_admin):
            if all(item.get("preset") != preset.id for item in result):
                result.append(_preset_tab(preset, preset_widgets(preset, uid=uid, is_admin=is_admin)) | {"name": name})
            continue
        new = new_id("board")
        result.append({"id": new, "name": name, "columns": BASE_COLUMNS, "placement": PLACEMENTS[0], "widgets": []})
    if not result:
        raise BoardError("Keep at least one page.")
    dismissed = set(_entry(_record(uid), machine).get("dismissed") or [])
    kept = {str(item.get("preset") or "") for item in result}
    dismissed |= {str(item["preset"]) for item in tabs if item.get("preset") and item["preset"] not in kept}
    dismissed -= kept
    _store(uid, result, machine, dismissed=sorted(dismissed))
    _shown, addable = _tabs(uid, is_admin=is_admin, machine=machine)
    return _names(result), tuple({"id": key, "name": PRESET_BY_ID[key].name} for key in addable)


def kinds(*, is_admin: bool) -> list[dict[str, Any]]:
    """What the dashboard may offer this person in "Add widget", with each kind's size limits.

    Widths are columns of ``BASE_COLUMNS``; the dashboard scales them to the board's own columns
    (``scaled``). Mu3Lab's own widgets come first, then those of each installed app.
    """

    def entry(name: str, kind: Kind) -> dict[str, Any]:
        return {
            "kind": name,
            "uses_app": _app_behind(name) or None,
            "fields": describe(kind.fields),
            "reads": kind.read is not None,
            "min_w": kind.smallest[0],
            "min_h": kind.smallest[1],
            "max_w": kind.largest[0],
            "max_h": kind.largest[1],
            "w": kind.start[0],
            "h": kind.start[1],
        }

    found = [entry(name, kind) for name, kind in KINDS.items() if is_admin or not kind.admin_only]
    for widget in app_widgets.offered(is_admin=is_admin):
        spec = widget.spec
        found.append(
            entry(widget.kind, Kind(spec.smallest, spec.largest, spec.start, admin_only=widget.admin_only))
            | {
                "fields": describe(fields_of(widget.kind)),
                "reads": True,
                "title": spec.title,
                "description": spec.description,
                "app_id": widget.app.id,
                "app_name": widget.app.manifest.name,
                "refresh_seconds": spec.refresh_seconds,
                "personal": spec.personal,
                "key_label": spec.key.label if spec.key else None,
                "key_help": spec.key.help if spec.key else None,
                "view": spec.view,
            }
        )
    return found
