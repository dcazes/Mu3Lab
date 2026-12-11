"""Beaver Habits' steps for Mu3Lab's automations (ctl/automations): ticking today for a habit, by name,
as the person (their own Beaver Habits token)."""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from ctl.home.app_widgets import WidgetContext, WidgetError

CONNECTOR = "beaver-adapter"
TOKEN_ENV = "BEAVER_API_TOKEN"
FORMAT = "%Y-%m-%d"


def tick(ctx: WidgetContext, habit_name: str) -> str:
    headers = {"Authorization": f"Bearer {ctx.own_credentials(CONNECTOR).get(TOKEN_ENV, '')}"}
    habits = ctx.get("/api/v1/habits", headers=headers) or []
    habit = next((item for item in habits if str(item.get("name") or "").casefold() == habit_name.casefold()), None)
    if habit is None:
        raise WidgetError(f"Make a habit called “{habit_name}” in Beaver Habits first.")
    ctx.request(
        "POST",
        f"/api/v1/habits/{quote(str(habit['id']), safe='')}/completions",
        json={"date_fmt": FORMAT, "date": date.today().strftime(FORMAT), "done": True},
        headers=headers,
    )
    return f"Ticked {habit.get('name')} for today"
