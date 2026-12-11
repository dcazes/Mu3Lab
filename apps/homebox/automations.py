"""HomeBox's steps for Mu3Lab's automations (ctl/automations): things with a warranty end date, read
with Mu3Lab's HomeBox key (the household's shared inventory)."""

from __future__ import annotations

from typing import Any

from ctl.home.app_widgets import WidgetContext, WidgetError

KEY_ENV = "HOMEBOX_MU3LAB_KEY"
PAGE = 100
# shortcut: reads each item's details for its warranty (the list leaves it out); fine for a home
# inventory of a few hundred things, revisit if households keep thousands.
MOST = 400


def warranties(ctx: WidgetContext) -> list[dict[str, Any]]:
    key = ctx.env().get(KEY_ENV, "")
    if not key:
        raise WidgetError("Mu3Lab's HomeBox key is missing; reinstall HomeBox from its page in Apps.")
    headers = {"Authorization": f"Bearer {key}"}
    found: list[dict[str, Any]] = []
    page = 1
    seen = 0
    while seen < MOST:
        reply = ctx.get("/api/v1/items", params={"page": page, "pageSize": PAGE}, headers=headers) or {}
        items = reply.get("items") or []
        for item in items:
            seen += 1
            detail = ctx.get(f"/api/v1/items/{item['id']}", headers=headers) or {}
            ends = str(detail.get("warrantyExpires") or "")[:10]
            if ends and not ends.startswith("0001") and not detail.get("lifetimeWarranty"):
                found.append({"id": str(item["id"]), "name": str(item.get("name") or "A thing"), "ends": ends})
        if len(items) < PAGE:
            break
        page += 1
    return found
