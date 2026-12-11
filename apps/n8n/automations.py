"""n8n's part in Settings > Automations: the household's own n8n workflows, listed and switched on
or off through n8n's public API, with the key an administrator pasted into the Automations widget."""

from __future__ import annotations

from typing import Any

from ctl.home.app_widgets import WidgetContext


def flows(ctx: WidgetContext) -> list[dict[str, Any]]:
    reply = ctx.get("/api/v1/workflows", params={"limit": 250}, headers={"X-N8N-API-KEY": ctx.key()}) or {}
    return [
        {
            "id": str(flow["id"]),
            "name": str(flow.get("name") or "A workflow"),
            "active": bool(flow.get("active")),
            "url": ctx.web(f"/workflow/{flow['id']}"),
        }
        for flow in reply.get("data") or []
        if flow.get("id") and not flow.get("isArchived")
    ]


def switch(ctx: WidgetContext, flow: str, active: bool) -> None:
    ctx.request(
        "POST",
        f"/api/v1/workflows/{flow}/{'activate' if active else 'deactivate'}",
        headers={"X-N8N-API-KEY": ctx.key()},
    )
