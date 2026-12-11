"""Alerts for the person signed in: the bell's list, what they want to hear about, and their devices.

Administrators see alerts about the server as well as their own; everyone else sees only their own.
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool

from ctl.alerts import push, store
from ctl.api import models
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import IdentityData, Owner, OwnerMutation

router = APIRouter(prefix="/api/v1/alerts", tags=["alerts"], route_class=ContractRoute)


def _who(identity: IdentityData) -> tuple[str, bool]:
    return str(identity["subject_id"]), bool(identity.get("is_admin"))


def _device_id(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()[:16]


@router.get("", response_model=models.AlertsResponse, response_model_exclude_none=True)
def alerts(identity: Owner) -> models.AlertsResponse:
    """What Mu3Lab has to tell this person: open alerts first, then ones that cleared this week."""
    subject, is_admin = _who(identity)
    items = store.visible(subject, is_admin)
    unread = sum(1 for item in items if not item["read"] and not item["resolved_at"])
    return models.AlertsResponse.model_validate({"alerts": items, "unread": unread})


@router.post("/read", response_model=models.OkResponse, response_model_exclude_none=True)
def read(payload: models.AlertsReadRequest, identity: OwnerMutation) -> models.OkResponse:
    subject, is_admin = _who(identity)
    store.mark_read(subject, is_admin, payload.keys)
    return models.OkResponse(ok=True)


def _settings(subject: str, is_admin: bool) -> models.AlertSettingsResponse:
    muted = store.muted(subject)
    kinds = [
        {"id": kind, "label": label, "muted": kind in muted}
        for kind, (label, admins_only) in store.CATEGORIES.items()
        if is_admin or not admins_only
    ]
    devices = [
        {
            "id": _device_id(device["endpoint"]),
            "device": device["device"] or "A browser",
            "created_at": device["created_at"],
            "last_sent_at": device["last_sent_at"] or "",
        }
        for device in store.devices([subject])
    ]
    available = push.available()
    return models.AlertSettingsResponse.model_validate(
        {
            "kinds": kinds,
            "push_available": available,
            "public_key": push.public_key() if available else "",
            "devices": devices,
            "drive_warning": store.drive_warning(),
        }
    )


@router.get("/settings", response_model=models.AlertSettingsResponse, response_model_exclude_none=True)
async def settings(identity: Owner) -> models.AlertSettingsResponse:
    """The kinds of alert this person may get (each can be muted), and their phones and computers."""
    return await run_in_threadpool(_settings, *_who(identity))


@router.put("/settings", response_model=models.AlertSettingsResponse, response_model_exclude_none=True)
async def change_settings(
    payload: models.AlertSettingsRequest, identity: OwnerMutation
) -> models.AlertSettingsResponse:
    subject, is_admin = _who(identity)
    if payload.drive_warning is not None:
        if not is_admin:
            raise ApiError(403, "Only an administrator can change when drives warn.")
        await run_in_threadpool(store.set_drive_warning, payload.drive_warning)
    await run_in_threadpool(store.set_muted, subject, payload.muted)
    return await run_in_threadpool(_settings, subject, is_admin)


@router.post("/devices", response_model=models.AlertSettingsResponse, response_model_exclude_none=True)
async def add_device(payload: models.PushSubscribeRequest, identity: OwnerMutation) -> models.AlertSettingsResponse:
    """Send this person's alerts to the browser that asked (its push address and keys)."""
    if not push.known_service(payload.endpoint):
        raise ApiError(
            422,
            "This browser's notification service isn't one Mu3Lab knows. Try Safari, Chrome, Edge or Firefox.",
            code="push_service_unknown",
        )
    subject, is_admin = _who(identity)
    keys = payload.keys
    await run_in_threadpool(store.subscribe, subject, payload.endpoint, keys.p256dh, keys.auth, payload.device)
    return await run_in_threadpool(_settings, subject, is_admin)


@router.post("/devices/remove", response_model=models.AlertSettingsResponse, response_model_exclude_none=True)
async def remove_device(
    payload: models.PushUnsubscribeRequest, identity: OwnerMutation
) -> models.AlertSettingsResponse:
    """Stop sending to one of this person's devices: this browser (its address) or one in the list (its id)."""
    subject, is_admin = _who(identity)
    endpoint = payload.endpoint
    if not endpoint and payload.id:
        endpoint = next(
            (device["endpoint"] for device in store.devices([subject]) if _device_id(device["endpoint"]) == payload.id),
            "",
        )
    if endpoint:
        await run_in_threadpool(store.unsubscribe, endpoint, subject)
    return await run_in_threadpool(_settings, subject, is_admin)


@router.post("/devices/test", response_model=models.OkResponse, response_model_exclude_none=True)
async def test(identity: OwnerMutation) -> models.OkResponse:
    """Send a test notification to every device this person turned on."""
    subject, _is_admin = _who(identity)
    if not push.available():
        raise ApiError(503, "Phone notifications need ./install.sh to run once more.", code="push_unavailable")
    sent = await run_in_threadpool(
        push.send,
        [subject],
        {"title": "Mu3Lab", "body": "Notifications work on this device.", "url": "/settings/notifications"},
    )
    if not sent:
        raise ApiError(
            409,
            "No device took the test. Turn notifications on for this device first, then try again.",
            code="push_not_delivered",
        )
    return models.OkResponse(ok=True, message=f"Sent to {sent} device{'s' if sent != 1 else ''}.")
