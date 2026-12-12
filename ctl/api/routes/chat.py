"""The household chat app embedded in the dashboard, and the owner's choice of it."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Member, OperatorMutation
from ctl.api.service_view import service_snapshot, service_states
from ctl.chat import chat_ops
from ctl.chat.mcp_registry import snapshot as mcp_snapshot
from ctl.household.identity import launch_path, mode_for

ROOT = Path(__file__).resolve().parents[3]

router = APIRouter(prefix="/api/v1/chat", tags=["chat"], route_class=ContractRoute)


@router.get("/status", response_model=models.ChatStatus, response_model_exclude_none=True)
def chat_status(operator: Member) -> models.ChatStatus:
    view = service_snapshot(operator)
    dns_name = view.tailnet_dns_name or ""
    registry = runtime.registry()
    app = chat_ops.selected()
    service = registry.get(app.id)
    state = next((item for item in view.services if item.id == service.id), None)
    ready = bool(state and state.health_state == "healthy" and dns_name and state.route_ready)
    # The launcher reuses the dashboard's Authentik session instead of showing the app's own sign-in button.
    url = state.url.rstrip("/") + launch_path(service.manifest) if state and state.url else ""
    provider = {
        "id": service.id,
        "name": service.name,
        "ready": ready,
        "url": url,
        "authentication": mode_for(service),
        "detail": f"{service.name} is ready."
        if ready
        else f"{service.name} isn't ready yet. Open it in Apps to see why.",
    }
    mcp = mcp_snapshot(registry, service_states(operator))
    uid = str(operator.get("subject_id") or "")
    return models.ChatStatus.model_validate(
        {
            "assistants": chat_ops.assistant_report(uid, operator=operator["is_admin"]),
            "app_id": app.id,
            "app_name": app.manifest.name,
            "ok": True,
            "ready": ready,
            "url": provider["url"],
            "authentication": provider["authentication"],
            "providers": [provider],
            "mcp_enabled_count": sum(1 for item in mcp["servers"] if item["enabled"]) if operator["is_admin"] else 0,
            "detail": provider["detail"],
            "prompt_url": state.url.rstrip("/") + chat_ops.PROMPT_PATH if state and state.url else "",
        }
    )


@router.get("/apps", response_model=models.ChatApps)
def chat_apps(_member: Member) -> models.ChatApps:
    """The chat apps Mu3Lab can show on the Chat page, and which one it shows."""
    chosen = chat_ops.selected().id
    return models.ChatApps.model_validate(
        {
            "ok": True,
            "apps": [
                {
                    "id": app.id,
                    "name": app.manifest.name,
                    "installed": chat_ops.installed(app.id),
                    "selected": app.id == chosen,
                }
                for app in chat_ops.chat_apps()
            ],
        }
    )


@router.put("/apps", response_model=models.ChatApps)
def choose_chat_app(payload: models.ChatAppRequest, operator: OperatorMutation) -> models.ChatApps:
    """Make an installed chat app the household one."""
    if not operator.get("is_admin"):
        raise ApiError(403, "Only a Mu3Lab administrator can do this.", code="admin_required")
    try:
        app = chat_ops.choose(payload.app_id, str(operator["username"]))
    except chat_ops.ChatError as exc:
        raise ApiError(409, str(exc), code="chat_app_unavailable") from None
    runtime.job_store().record_audit(
        actor=str(operator["username"]), event="chat.app_chosen", detail=f"Chat now shows {app.manifest.name}."
    )
    return chat_apps(operator)
