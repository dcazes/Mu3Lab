"""Household people: who can use this Mu3Lab, and who can run it. Administrators only."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ctl.api import models
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator, OperatorMutation
from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import load as load_registry
from ctl.chat import chat_rights
from ctl.engine.service_state import tailnet_dns_name
from ctl.household import access, people
from ctl.sharing import tailscale_share
from ctl.tasks.jobs import JobStore

router = APIRouter(prefix="/api/v1/people", tags=["people"], route_class=ContractRoute)
# Invite links sign someone in; never let a browser or proxy keep a copy.
_NO_STORE = {"Cache-Control": "no-store"}


def _authentik_origin() -> str:
    host = tailnet_dns_name()
    port = load_registry().get(by_capability("identity_provider").id).private_https_port
    if not host or not port:
        raise ApiError(503, "Authentik's private address is not ready yet.")
    return f"https://{host}" if port == 443 else f"https://{host}:{port}"


def _audit_log(admin):
    return lambda line: _audit(str(admin["username"]), line)


def _audit(actor: str, detail: str) -> None:
    store = JobStore.runtime()
    if store:
        store.record_audit(actor=actor, event="people.changed", detail=detail)


def _with_devices(found: list[dict]) -> list[dict]:
    """Each person's devices on the private network, when Mu3Lab may read Tailscale's device list."""
    if not tailscale_share.connected():
        return found
    try:
        counts = tailscale_share.devices_by_person()
    except tailscale_share.TailscaleError:
        return found  # the list still shows; only the counts wait
    return [person | {"devices": counts.get(str(person["email"]).lower(), 0)} for person in found]


@router.get("", response_model=models.PeopleResponse, response_model_exclude_none=True)
async def list_people(_admin: Operator) -> models.PeopleResponse:
    try:
        found = await run_in_threadpool(people.list_people)
    except people.PeopleError as exc:
        raise ApiError(503, str(exc)) from exc
    return models.PeopleResponse.model_validate({"ok": True, "people": await run_in_threadpool(_with_devices, found)})


@router.post("", response_model=models.PersonResponse, response_model_exclude_none=True)
async def add_person(
    payload_model: models.PersonRequest, request: Request, admin: OperatorMutation
) -> models.PersonResponse | JSONResponse:
    body = payload_model.model_dump()
    role = str(body.get("role", "member"))
    try:
        result = await run_in_threadpool(
            people.add_person, str(body.get("name", "")), str(body.get("email", "")), role, _authentik_origin()
        )
    except people.PeopleError as exc:
        raise ApiError(422, str(exc), headers=_NO_STORE) from exc
    _audit(str(admin["username"]), f"Added {result['person']['username']} as {role}.")
    return JSONResponse(
        models.PersonResponse.model_validate({"ok": True, **result}).model_dump(mode="json", exclude_none=True),
        headers=_NO_STORE,
    )


def _person(username: str) -> dict:
    found = next((person for person in people.list_people() if person["username"] == username), None)
    if not found:
        raise ApiError(404, "That person is not in the household.", code="person_not_found")
    return found


def _chat(username: str) -> models.PersonChatResponse:
    person = _person(username)
    admin = person.get("role") == "admin"
    allowed = chat_rights.apps_for(str(person["uid"]))
    apps = [
        {"id": app_id, "name": name, "changes": admin or app_id in allowed}
        for app_id, name in chat_rights.shared_apps()
    ]
    return models.PersonChatResponse.model_validate({"admin": admin, "apps": apps})


@router.get("/{username}/chat", response_model=models.PersonChatResponse, response_model_exclude_none=True)
async def person_chat(username: str, _admin: Operator) -> models.PersonChatResponse:
    """Which shared apps this person's chat may change; everything else it can only look up."""
    try:
        return await run_in_threadpool(_chat, username)
    except people.PeopleError as exc:
        raise ApiError(503, str(exc)) from exc


@router.put("/{username}/chat", response_model=models.PersonChatResponse, response_model_exclude_none=True)
async def change_person_chat(
    payload: models.PersonChatRequest, username: str, admin: OperatorMutation
) -> models.PersonChatResponse:
    """Let a household member's chat change some shared apps (administrators always may)."""
    try:
        person = await run_in_threadpool(_person, username)
        known = {app_id for app_id, _name in await run_in_threadpool(chat_rights.shared_apps)}
        unknown = set(payload.apps) - known
        if unknown:
            raise ApiError(422, "Choose from the apps listed.", code="unknown_app")
        await run_in_threadpool(chat_rights.set_apps, str(person["uid"]), payload.apps)
        _audit(
            str(admin["username"]), f"Chat may change {', '.join(sorted(payload.apps)) or 'nothing'} for {username}."
        )
        return await run_in_threadpool(_chat, username)
    except people.PeopleError as exc:
        raise ApiError(503, str(exc)) from exc


@router.post("/{username}/{action}", response_model=models.PersonResponse, response_model_exclude_none=True)
async def change_person(
    payload_model: models.PersonChangeRequest, username: str, action: str, request: Request, admin: OperatorMutation
) -> models.PersonResponse | JSONResponse:
    body = payload_model.model_dump()
    if action == "deactivate" and username == admin["username"]:
        raise ApiError(409, "You cannot remove yourself.", headers=_NO_STORE)
    try:
        result = await run_in_threadpool(
            people.change,
            username,
            action,
            _authentik_origin(),
            str(body.get("role", "")),
            str(admin["subject_id"] or admin["username"]),
        )
    except people.PeopleError as exc:
        raise ApiError(409, str(exc), headers=_NO_STORE) from exc
    _audit(str(admin["username"]), f"{action} for {username}.")
    person = result.get("person") or {}
    uid = str(person.get("uid") or "")
    if uid and person.get("access", {}).get("state") == "pending":
        # Chat tool access is local and ends before this answer; everything that
        # calls another service is retried by the worker until it succeeds.
        await run_in_threadpool(access.run, _audit_log(admin), subject=uid, targets=("gateway",))
        threading.Thread(target=access.run, args=(_audit_log(admin),), kwargs={"subject": uid}, daemon=True).start()
        result["person"] = next(
            (item for item in await run_in_threadpool(people.list_people) if item["uid"] == uid), person
        )
    return JSONResponse(
        models.PersonResponse.model_validate({"ok": True, **result}).model_dump(mode="json", exclude_none=True),
        headers=_NO_STORE,
    )
