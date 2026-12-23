"""HomeBox's steps for Mu3Lab's automations (ctl/automations): things with a warranty end date, read
with Mu3Lab's HomeBox key (the household's shared inventory). HomeBox 0.27 calls things and places
"entities"; its list holds only the things. Checked against HomeBox v0.27.1."""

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
        reply = ctx.get("/api/v1/entities", params={"page": page, "pageSize": PAGE}, headers=headers) or {}
        items = reply.get("items") or []
        for item in items:
            seen += 1
            detail = ctx.get(f"/api/v1/entities/{item['id']}", headers=headers) or {}
            ends = str(detail.get("warrantyExpires") or "")[:10]
            if ends and not ends.startswith("0001") and not detail.get("lifetimeWarranty"):
                found.append({"id": str(item["id"]), "name": str(item.get("name") or "A thing"), "ends": ends})
        if len(items) < PAGE:
            break
        page += 1
    return found


def add_item(ctx: WidgetContext, product: dict[str, Any]) -> str:
    """A new thing in the household's inventory, with what the label said and its warranty."""
    key = ctx.env().get(KEY_ENV, "")
    if not key:
        raise WidgetError("Mu3Lab's HomeBox key is missing; reinstall HomeBox from its page in Apps.")
    headers = {"Authorization": f"Bearer {key}"}
    name = str(product.get("name") or "A thing")[:100]
    made = (
        ctx.request(
            "POST",
            "/api/v1/entities",
            headers=headers,
            json={"name": name, "description": "Added from a photo", "quantity": 1},
        )
        or {}
    )
    if not made.get("id"):
        raise WidgetError("HomeBox did not add it.")
    details = ctx.get(f"/api/v1/entities/{made['id']}", headers=headers) or {}
    until = str(product.get("warranty_until") or "")[:10]
    details.update(
        {
            "manufacturer": str(product.get("brand") or details.get("manufacturer") or ""),
            "modelNumber": str(product.get("model") or details.get("modelNumber") or ""),
            "serialNumber": str(product.get("serial") or details.get("serialNumber") or ""),
        }
        | ({"warrantyExpires": until} if until else {})
    )
    ctx.request("PUT", f"/api/v1/entities/{made['id']}", headers=headers, json=details)
    return f"{name} is in HomeBox"
