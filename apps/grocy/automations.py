"""Grocy's steps for Mu3Lab's automations (ctl/automations): things just bought, added to stock, with
the key Mu3Lab made in Grocy (Grocy is the household's)."""

from __future__ import annotations

from typing import Any

from ctl.home.app_widgets import WidgetContext, WidgetError

CONNECTOR = "grocy-community"
KEY_ENV = "GROCY_API_KEY"


def _headers(ctx: WidgetContext) -> dict[str, str]:
    key = ctx.credentials(CONNECTOR).get(KEY_ENV, "")
    if not key:
        raise WidgetError("Mu3Lab's Grocy key is missing; reinstall Grocy from its page in Apps.")
    return {"GROCY-API-KEY": key}


def add_items(ctx: WidgetContext, items: list[dict[str, Any]]) -> str:
    """Each item Grocy already knows (by name, any case) added to stock; the rest are named back."""
    headers = _headers(ctx)
    known = {
        str(product.get("name") or "").casefold(): product
        for product in ctx.get("/api/objects/products", headers=headers) or []
    }
    added, unknown = [], []
    for item in items:
        product = known.get(str(item.get("name") or "").casefold())
        if product is None:
            unknown.append(str(item.get("name")))
            continue
        ctx.request(
            "POST",
            f"/api/stock/products/{product['id']}/add",
            headers=headers,
            json={"amount": int(item.get("quantity") or 1), "transaction_type": "purchase"},
        )
        added.append(str(product.get("name")))
    said = f"Added {len(added)} to Grocy" if added else "Nothing added to Grocy"
    return said + (f"; not in Grocy yet: {', '.join(unknown[:6])}" if unknown else "")
