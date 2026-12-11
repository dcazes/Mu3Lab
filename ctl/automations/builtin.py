"""Mu3Lab's ready-made automations (``ctl/automations/engine.py`` runs them).

Apps are named by capability; what each app does lives in its own ``apps/<id>/automations.py``.
Calendar events go to the person's own calendar, the same one the Calendar page shows.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from ctl.automations.engine import Automation, AutomationError, Proposal, Run
from ctl.automations.photos import PHOTOS
from ctl.home.widget_fields import Field

# --- Shared pieces ------------------------------------------------------------------------


def _day(value: str) -> date | None:
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _nice(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b}"


def _all_day(run: Run, title: str, day: date) -> None:
    """An all-day event on the person's own calendar."""
    from ctl.api.routes.calendar import create_for

    create_for(
        run.uid,
        {"title": title[:256], "start": day.isoformat(), "end": (day + timedelta(days=1)).isoformat(), "all_day": True},
    )


def _ahead(run: Run, key: str, default: int) -> int:
    try:
        return int(run.settings.get(key) or default)
    except ValueError:
        return default


# --- Renewals: Wallos subscriptions on the calendar the day before -------------------------


def _renewals(run: Run) -> list[Proposal]:
    window = _ahead(run, "days", 14)
    found = []
    for item in run.step("subscriptions", "renewals")(window):
        due = _day(item["date"])
        if due is None:
            continue
        price = f"{item.get('price', '')} {item.get('currency', '')}".strip()
        found.append(
            Proposal(
                key=f"{item['id']}:{item['date']}",
                title=f"{item['name']} renews {_nice(due)}" + (f" ({price})" if price else ""),
                detail="Added to your calendar the day before.",
                data={"name": item["name"], "price": price, "date": item["date"]},
            )
        )
    return found


def _add_renewal(run: Run, data: dict[str, Any]) -> str:
    due = _day(str(data.get("date") or ""))
    if due is None:
        raise AutomationError("That renewal has no date.")
    price = f" · {data['price']}" if data.get("price") else ""
    _all_day(run, f"{data.get('name') or 'A subscription'} renews tomorrow{price}", due - timedelta(days=1))
    return f"{data.get('name')} is on your calendar for {_nice(due - timedelta(days=1))}"


# --- Warranties: HomeBox warranty ends on the calendar ahead of time ----------------------


def _warranties(run: Run) -> list[Proposal]:
    before = _ahead(run, "before", 30)
    today = date.today()
    found = []
    for item in run.step("home_inventory", "warranties")():
        ends = _day(item["ends"])
        if ends is None or ends < today:
            continue
        found.append(
            Proposal(
                key=f"{item['id']}:{item['ends']}",
                title=f"{item['name']}: warranty ends {_nice(ends)}",
                detail=f"A reminder goes on your calendar {before} days before.",
                data={"name": item["name"], "ends": item["ends"], "before": before},
            )
        )
    return found


def _add_warranty(run: Run, data: dict[str, Any]) -> str:
    ends = _day(str(data.get("ends") or ""))
    if ends is None:
        raise AutomationError("That warranty has no end date.")
    when = max(date.today(), ends - timedelta(days=int(data.get("before") or 30)))
    _all_day(run, f"Warranty ends {_nice(ends)}: {data.get('name') or 'something you own'}", when)
    return f"Reminder for {data.get('name')} on {_nice(when)}"


# --- Bills: Paperless bills on the calendar and in Actual Budget ---------------------------

BILL_SYSTEM = (
    "You read a bill or invoice and pull out three things. Reply with JSON only: "
    '{"payee": "who to pay", "amount": 12.34, "due": "YYYY-MM-DD"}. Use null for anything the bill '
    "does not say. The amount is the total to pay, as a number without a currency sign."
)


def _read_bill(run: Run, text: str) -> dict[str, Any]:
    from ctl.home.home_widgets import complete

    answer = complete(BILL_SYSTEM, text[:6000], uid=run.uid, paths=run.paths, max_tokens=200)
    found = re.search(r"\{.*\}", answer, re.S)
    try:
        reply = json.loads(found.group(0)) if found else {}
    except ValueError:
        reply = {}
    return reply if isinstance(reply, dict) else {}


def _bills(run: Run) -> list[Proposal]:
    found = []
    for document in run.step("documents", "bills")(str(run.settings.get("tag") or "Bill")):
        key = str(document["id"])
        if key in run.done:
            continue
        bill = _read_bill(run, document["content"])
        due = _day(str(bill.get("due") or ""))
        try:
            amount = round(float(bill.get("amount")), 2) if bill.get("amount") is not None else None
        except (TypeError, ValueError):
            amount = None
        payee = str(bill.get("payee") or document["title"])[:100]
        if due is None and amount is None:
            continue
        said = " ".join(
            part for part in (f"{amount:,.2f}" if amount else "", f"due {_nice(due)}" if due else "") if part
        )
        found.append(
            Proposal(
                key=key,
                title=f"{payee}: {said}",
                detail="Read by AI from the bill in Paperless; check the amount and date.",
                data={
                    "payee": payee,
                    "amount": amount,
                    "due": due.isoformat() if due else "",
                    "document": document["title"],
                },
            )
        )
    return found


def _add_bill(run: Run, data: dict[str, Any]) -> str:
    done = []
    due = _day(str(data.get("due") or ""))
    payee = str(data.get("payee") or "A bill")
    amount = data.get("amount")
    if due:
        _all_day(run, f"Pay {payee}" + (f" · {float(amount):,.2f}" if amount else ""), due)
        done.append(f"on your calendar for {_nice(due)}")
    if amount and run.settings.get("budget", True):
        run.step("budget", "add_bill")(
            float(amount), payee, due or date.today(), f"From Paperless: {data.get('document') or 'a bill'}"
        )
        done.append("in Actual Budget, not yet cleared")
    return f"{payee}: " + (" and ".join(done) or "nothing to add")


# --- Morning brief: the day in one notification --------------------------------------------

WEATHER_WORDS = (
    ((0,), "Clear"),
    ((1, 2), "Partly cloudy"),
    ((3,), "Cloudy"),
    ((45, 48), "Fog"),
    ((51, 53, 55, 56, 57), "Drizzle"),
    ((61, 63, 65, 66, 67, 80, 81, 82), "Rain"),
    ((71, 73, 75, 77, 85, 86), "Snow"),
    ((95, 96, 99), "Thunderstorms"),
)


def _weather_line(run: Run) -> str:
    from ctl.home.home_widgets import weather

    place = run.settings.get("place")
    if not isinstance(place, dict):
        return ""
    try:
        now = weather(float(place["latitude"]), float(place["longitude"]), "celsius")
    except Exception:  # the brief goes out without the weather rather than not at all
        return ""
    today = (now.get("days") or [{}])[0]
    words = next((word for codes, word in WEATHER_WORDS if int(today.get("code") or 0) in codes), "")
    low, high = today.get("low"), today.get("high")
    span = f"{round(low)}° to {round(high)}°" if low is not None and high is not None else ""
    return " · ".join(part for part in (words, span) if part)


def _events_line(run: Run) -> str:
    from ctl.api.routes.calendar import events_for

    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).astimezone()
    try:
        found = events_for(run.uid, start.isoformat(), (start + timedelta(days=1)).isoformat(), "8").events
    except Exception:
        return ""
    if not found:
        return "Nothing on the calendar"
    said = []
    for event in found[:4]:
        if event.all_day:
            said.append(event.title or "An event")
        else:
            at = datetime.fromisoformat(event.start.replace("Z", "+00:00")).astimezone()
            said.append(f"{at:%H:%M} {event.title or 'An event'}")
    more = f" and {len(found) - 4} more" if len(found) > 4 else ""
    return "; ".join(said) + more


def _brief(run: Run) -> list[Proposal]:
    return [Proposal(key=f"brief:{date.today().isoformat()}", title="Your morning brief")]


def _send_brief(run: Run, _data: dict[str, Any]) -> str:
    from ctl.alerts.checks import tell
    from ctl.home import quotes

    quote = quotes.today(run.uid, paths=run.paths)["quotes"]
    lines = [_weather_line(run), _events_line(run)]
    if quote:
        lines.append(f"“{quote[0]['text']}” — {quote[0]['author']}")
    body = "\n".join(line for line in lines if line)
    hello = f"Good morning{', ' + run.name.split(' ')[0] if run.name else ''}"
    tell(run.uid, f"brief:{date.today().isoformat()}", hello, body, "/", run.paths)
    return "Sent"


TIMES = tuple((f"{hour:02d}:{minute:02d}", f"{hour}:{minute:02d}") for hour in range(5, 11) for minute in (0, 30))

AUTOMATIONS = (
    PHOTOS,
    Automation(
        id="bills",
        title="Bills",
        sentence="When Paperless reads a bill, put its due date on your calendar and the amount in Actual Budget.",
        needs=("documents",),
        find=_bills,
        apply=_add_bill,
        fields=(
            Field(
                "tag",
                "text",
                "Paperless tag for bills",
                hint="Documents with this tag are read as bills.",
                default="Bill",
                placeholder="Bill",
            ),
            Field("budget", "switch", "Also add the amount to Actual Budget", default=True),
        ),
    ),
    Automation(
        id="renewals",
        title="Renewals",
        sentence="Your Wallos subscriptions go on your calendar the day before they renew.",
        needs=("subscriptions",),
        find=_renewals,
        apply=_add_renewal,
        fields=(
            Field("days", "choice", "Look ahead", options=(("14", "2 weeks"), ("7", "1 week"), ("30", "1 month"))),
        ),
    ),
    Automation(
        id="warranties",
        title="Warranties",
        sentence="A reminder on your calendar before a warranty in HomeBox ends.",
        needs=("home_inventory",),
        find=_warranties,
        apply=_add_warranty,
        fields=(
            Field(
                "before",
                "choice",
                "Remind me",
                options=(("30", "A month before"), ("7", "A week before"), ("60", "Two months before")),
            ),
        ),
    ),
    Automation(
        id="morning-brief",
        title="Morning brief",
        sentence="Each morning, one notification with the weather, today's events and the day's quote.",
        needs=(),
        find=_brief,
        apply=_send_brief,
        fields=(
            Field("time", "choice", "Send it at", options=TIMES, default="07:00"),
            Field("place", "place", "Weather for"),
        ),
        daily=True,
        asks=False,
    ),
)
