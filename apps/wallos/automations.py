"""Wallos's steps for Mu3Lab's automations (ctl/automations): the person's own renewals, read with the
Wallos key they pasted into the Subscriptions widget."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ctl.home.app_widgets import NeedsSetup, WidgetContext, WidgetError


def renewals(ctx: WidgetContext, window: int) -> list[dict[str, Any]]:
    """Active subscriptions renewing within ``window`` days."""
    try:
        key = ctx.key()
    except WidgetError:
        key = ""
    if not key:
        raise NeedsSetup("Paste your Wallos key in the Subscriptions widget's settings first.")
    reply = ctx.get("/api/subscriptions/get_subscriptions.php", params={"api_key": key, "state": 0}) or {}
    if not reply.get("success", False):
        raise WidgetError("Wallos refused your key; paste it again in the Subscriptions widget.")
    today = date.today()
    found = []
    for item in reply.get("subscriptions") or []:
        try:
            due = datetime.strptime(str(item.get("next_payment") or "")[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if item.get("inactive") or not 0 <= (due - today).days <= window:
            continue
        found.append(
            {
                "id": str(item.get("id") or item.get("name")),
                "name": str(item.get("name") or "A subscription"),
                "price": str(item.get("price") or ""),
                "currency": str(item.get("currency_code") or ""),
                "date": due.isoformat(),
            }
        )
    return found
