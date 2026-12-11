"""AdventureLog's steps for Mu3Lab's automations (ctl/automations): a new trip (collection), as the
person (their own AdventureLog key)."""

from __future__ import annotations

from ctl.home.app_widgets import WidgetContext, WidgetError

CONNECTOR = "adventurelog"
KEY_ENV = "ADVENTURELOG_API_KEY"


def start_trip(ctx: WidgetContext, name: str, start: str, end: str) -> str:
    key = ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")
    made = (
        ctx.request(
            "POST",
            "/api/collections/",
            headers={"Authorization": f"Api-Key {key}"},
            json={"name": name[:200], "start_date": start, "end_date": end, "description": "Started from your photos."},
        )
        or {}
    )
    if not made.get("id"):
        raise WidgetError("AdventureLog did not make the trip.")
    return f"{name} is in AdventureLog"
