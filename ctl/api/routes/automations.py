"""Settings > Automations: ready-made automations each person switches on (ctl/automations), and the
household's own n8n workflows (administrators)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ctl.api import models
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator, OperatorMutation, Owner, OwnerMutation
from ctl.automations import engine
from ctl.catalog.platform_apps import by_capability
from ctl.home.app_widgets import NeedsSetup, WidgetContext, WidgetError
from ctl.host.runtime import RuntimePaths


def _length(request: Request) -> int:
    """The body's declared size (0 when not given or not a number; the body is checked again once read)."""
    try:
        return int(request.headers.get("content-length") or 0)
    except ValueError:
        return 0


router = APIRouter(prefix="/api/v1/automations", tags=["automations"], route_class=ContractRoute)
FLOW_ID = re.compile(r"^[A-Za-z0-9]{1,40}$")


def _who(person) -> tuple[str, bool]:
    return str(person["subject_id"]), bool(person.get("is_admin"))


@router.get("", response_model=models.AutomationsResponse)
async def list_automations(person: Owner) -> models.AutomationsResponse:
    uid, is_admin = _who(person)
    found = await run_in_threadpool(lambda: engine.overview(uid, is_admin=is_admin, paths=RuntimePaths()))
    return models.AutomationsResponse.model_validate(found)


@router.put("/{automation}", response_model=models.AutomationsResponse)
async def configure(automation: str, payload: models.AutomationSettingsRequest, person: OwnerMutation):
    uid, is_admin = _who(person)
    try:
        engine.configure(uid, automation, dict(payload.settings), is_admin=is_admin, paths=RuntimePaths())
    except engine.AutomationError as exc:
        raise ApiError(404, str(exc), code="automation_unknown") from None
    return models.AutomationsResponse.model_validate(engine.overview(uid, is_admin=is_admin, paths=RuntimePaths()))


@router.post("/{automation}/run", response_model=models.AutomationResult)
async def run_now(automation: str, person: OwnerMutation) -> models.AutomationResult:
    """Run it once now (it still offers only what is new)."""
    uid, is_admin = _who(person)
    item = next((found for found in engine._all().values() if found.id == automation), None)
    if item is None or (item.household and not is_admin):
        raise ApiError(404, "There is no such automation.", code="automation_unknown")
    who = {
        "uid": uid,
        "email": person.get("email") or "",
        "name": person.get("display_name") or "",
        "is_admin": is_admin,
    }
    message = await run_in_threadpool(lambda: engine.run_one(who, item, paths=RuntimePaths()))
    return models.AutomationResult(message=message)


@router.post("/pending/{pending}", response_model=models.AutomationResult)
async def decide(pending: str, payload: models.AutomationDecision, person: OwnerMutation) -> models.AutomationResult:
    uid, is_admin = _who(person)
    try:
        message = await run_in_threadpool(
            lambda: engine.decide(uid, pending, payload.add, is_admin=is_admin, paths=RuntimePaths())
        )
    except engine.AutomationError as exc:
        raise ApiError(409, str(exc), code="automation_failed") from None
    return models.AutomationResult(message=message)


@router.post(
    "/photo",
    response_model=models.PhotoResult,
    openapi_extra={"requestBody": {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}},
)
async def send_photo(request: Request, person: OwnerMutation) -> models.PhotoResult:
    """The photo inbox: a receipt, groceries or a product label, read and turned into steps."""
    from ctl.automations import photos

    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if _length(request) > photos.MAX_PHOTO:
        raise ApiError(413, "That photo is too large (12 MB at most).", code="too_large")
    image = await request.body()
    uid, is_admin = _who(person)
    who = {
        "uid": uid,
        "email": person.get("email") or "",
        "name": person.get("display_name") or "",
        "is_admin": is_admin,
    }
    try:
        found = await run_in_threadpool(lambda: photos.send(who, image, media_type, RuntimePaths()))
    except engine.AutomationError as exc:
        raise ApiError(422, str(exc), code="photo_unreadable") from None
    except (NeedsSetup, WidgetError) as exc:
        raise ApiError(503, str(exc), code="photo_unavailable") from None
    return models.PhotoResult.model_validate(found)


@router.post("/focus-log", response_model=models.AutomationResult)
async def focus_finished(person: OwnerMutation) -> models.AutomationResult:
    """A Pomodoro focus round ended (the Pomodoro widget says so): Focus log ticks its habit, when on."""
    import time

    uid, is_admin = _who(person)
    item = engine._all().get("focus-log")
    saved = engine._record(uid, RuntimePaths())
    if item is None or not engine._settings(item, saved)["on"]:
        return models.AutomationResult(message="Focus log is off")
    who = {
        "uid": uid,
        "email": person.get("email") or "",
        "name": person.get("display_name") or "",
        "is_admin": is_admin,
    }
    proposal = engine.Proposal(key=f"focus:{int(time.time())}", title="A Pomodoro finished")
    message = await run_in_threadpool(lambda: engine.offer(who, item, [proposal], paths=RuntimePaths()))
    return models.AutomationResult(message=message)


def _n8n() -> WidgetContext | None:
    try:
        app = by_capability("automation")
    except (KeyError, ValueError):
        return None
    # The key an administrator pasted into n8n's Automations widget (the household's, not a person's).
    return WidgetContext(app, True, RuntimePaths())


@router.get("/n8n", response_model=models.N8nFlows)
async def n8n_flows(_admin: Operator) -> models.N8nFlows:
    ctx = _n8n()
    if ctx is None or not engine._installed("automation"):
        return models.N8nFlows(note="Install n8n in Apps to build your own flows or use ready-made ones.")
    links: dict[str, Any] = {"editor_url": ctx.web("/home/workflows"), "templates_url": ctx.web("/templates")}
    try:
        flows = await run_in_threadpool(lambda: engine.Run("", "", "", True, {}).step("automation", "flows")())
    except NeedsSetup:
        return models.N8nFlows(
            note="Paste an n8n API key in the n8n Automations widget's settings (make one in n8n: Settings, n8n API).",
            **links,
        )
    except WidgetError as exc:
        return models.N8nFlows(note=str(exc), **links)
    return models.N8nFlows(ready=True, flows=flows, **links)


@router.post("/n8n/{flow}", response_model=models.AutomationResult)
async def switch_flow(flow: str, payload: models.N8nSwitchRequest, _admin: OperatorMutation):
    if not FLOW_ID.match(flow):
        raise ApiError(404, "There is no such workflow.", code="flow_unknown")
    ctx = _n8n()
    if ctx is None:
        raise ApiError(409, "n8n is not installed.", code="flow_unavailable")
    try:
        await run_in_threadpool(
            lambda: engine.Run("", "", "", True, {}).step("automation", "switch")(flow, payload.active)
        )
    except (NeedsSetup, WidgetError) as exc:
        raise ApiError(409, str(exc), code="flow_failed") from None
    return models.AutomationResult(message="Switched on" if payload.active else "Switched off")
