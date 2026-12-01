"""Sharing: send files to people outside the household, over Tailscale and Nextcloud links.

Everyone in the household sends files to the outside people on the list; administrators add and
remove those people and connect Tailscale (``ctl.sharing.outside_sharing``).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ctl.api import models
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator, OperatorMutation, Owner, OwnerMutation
from ctl.household import guests
from ctl.sharing import nextcloud_shares, outside_sharing, tailscale_share
from ctl.tasks.jobs import JobStore

router = APIRouter(prefix="/api/v1/sharing", tags=["sharing"], route_class=ContractRoute)


def _audit(actor: str, detail: str) -> None:
    store = JobStore.runtime()
    if store:
        store.record_audit(actor=actor, event="sharing.changed", detail=detail)


def _fail(exc: Exception) -> ApiError:
    if isinstance(exc, nextcloud_shares.SharingError):
        return ApiError(exc.status, str(exc))
    return ApiError(503, str(exc))


_ERRORS = (nextcloud_shares.SharingError, tailscale_share.TailscaleError)


def _who(identity) -> tuple[str, str]:
    return str(identity["subject_id"]), str(identity.get("username") or "")


def _person_view(person_id: str, identity) -> models.SharingPerson:
    found = next(
        (
            item
            for item in outside_sharing.list_people(_who(identity)[0], bool(identity.get("is_admin")), refresh=False)
            if item["id"] == person_id
        ),
        None,
    )
    if not found:
        raise ApiError(404, "That person is not on the list any more.")
    return models.SharingPerson.model_validate(found)


def _overview(identity) -> dict:
    uid, username = _who(identity)
    admin = bool(identity.get("is_admin"))
    links: list[dict] = []
    if nextcloud_shares.installed():
        try:
            links = outside_sharing.my_links(uid, username)
        except _ERRORS:
            links = []
    return {
        "ok": True,
        "files_app": nextcloud_shares.installed(),
        "tailscale_connected": tailscale_share.connected(),
        "machine_page": tailscale_share.machine_page() if admin else "",
        "days": list(outside_sharing.DAYS),
        "default_days": outside_sharing.DEFAULT_DAYS,
        "people": outside_sharing.list_people(uid, admin),
        "links": links,
    }


@router.get("", response_model=models.SharingOverview, response_model_exclude_none=True)
async def overview(identity: Owner) -> models.SharingOverview:
    """The outside people, and the links you sent them."""
    return models.SharingOverview.model_validate(await run_in_threadpool(_overview, identity))


@router.get("/files", response_model=models.SharingFilesResponse, response_model_exclude_none=True)
async def files(identity: Owner, path: str = "") -> models.SharingFilesResponse:
    """One folder of your Nextcloud files, to pick what to send."""
    uid, username = _who(identity)

    def browse() -> dict:
        session = nextcloud_shares.Session(uid, username)
        clean = nextcloud_shares.clean_path(path)
        return {"ok": True, "path": clean, "items": session.browse(clean)}

    try:
        return models.SharingFilesResponse.model_validate(await run_in_threadpool(browse))
    except _ERRORS as exc:
        raise _fail(exc) from exc


@router.post(
    "/files/upload",
    response_model=models.SharingUploadResponse,
    response_model_exclude_none=True,
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string"}}}}
    },
)
async def upload(request: Request, identity: OwnerMutation, name: str, path: str = "") -> models.SharingUploadResponse:
    """Save one file from your device into a folder of your Nextcloud, ready to send.

    The body is the file itself, passed on to Nextcloud in pieces as it arrives; a name already in
    the folder gets "(2)" added, so nothing there is replaced.
    """
    uid, username = _who(identity)

    def prepare() -> tuple[nextcloud_shares.Session, str, str]:
        session = nextcloud_shares.Session(uid, username)
        return session, *session.upload_target(path, name)

    try:
        session, folder, saved = await run_in_threadpool(prepare)
        await session.upload(folder, saved, request.stream())
        items = await run_in_threadpool(session.browse, folder)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    item = next((entry for entry in items if entry["name"] == saved), None)
    if not item:
        raise ApiError(503, "Nextcloud saved the file but doesn’t list it yet. Look in the folder again.")
    return models.SharingUploadResponse(ok=True, item=models.SharingFile.model_validate(item))


@router.post("/links", response_model=models.SharingLinksResponse, response_model_exclude_none=True)
async def send(payload: models.SharingLinksRequest, identity: OwnerMutation) -> models.SharingLinksResponse:
    """Make one Nextcloud link per chosen file or folder, for one outside person."""
    uid, username = _who(identity)
    try:
        made = await run_in_threadpool(
            outside_sharing.share,
            uid,
            username,
            str(identity.get("display_name") or username),
            payload.person_id,
            [item.model_dump() for item in payload.items],
            payload.mode,
        )
    except _ERRORS as exc:
        raise _fail(exc) from exc
    person = _person_view(payload.person_id, identity)
    # Counted, not named: administrators manage sharing without reading others' file names.
    _audit(username, f"Sent {len(made)} link{'s' if len(made) != 1 else ''} to {person.name}.")
    return models.SharingLinksResponse(
        ok=True, links=[models.SharingLink.model_validate(m) for m in made], person=person
    )


@router.delete("/links/{link_id}", response_model=models.OkResponse, response_model_exclude_none=True)
async def stop(link_id: str, identity: OwnerMutation) -> models.OkResponse:
    uid, username = _who(identity)
    try:
        await run_in_threadpool(outside_sharing.stop_link, uid, link_id)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _audit(username, "Stopped a link shared outside the household.")
    return models.OkResponse(ok=True)


# --------------------------------------------------------------------------- outside people (administrators)


@router.post("/people", response_model=models.SharingPersonResponse, response_model_exclude_none=True)
async def add_person(payload: models.SharingPersonRequest, admin: OperatorMutation) -> models.SharingPersonResponse:
    try:
        person = await run_in_threadpool(
            outside_sharing.add_person, payload.name, payload.days, str(admin.get("username") or "")
        )
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _audit(str(admin["username"]), f"Added {person['name']} to share files with from outside the household.")
    return models.SharingPersonResponse(ok=True, person=_person_view(person["id"], admin))


@router.post(
    "/people/{person_id}/invite", response_model=models.SharingPersonResponse, response_model_exclude_none=True
)
async def find_invite(person_id: str, admin: OperatorMutation) -> models.SharingPersonResponse:
    """Look for the Tailscale share link just made for this person (asked every few seconds while waiting)."""
    try:
        await run_in_threadpool(outside_sharing.find_invite, person_id)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    return models.SharingPersonResponse(ok=True, person=_person_view(person_id, admin))


@router.post(
    "/people/{person_id}/new-invite", response_model=models.SharingPersonResponse, response_model_exclude_none=True
)
async def new_invite(person_id: str, admin: OperatorMutation) -> models.SharingPersonResponse:
    """Withdraw their share link so a fresh one can be made."""
    try:
        await run_in_threadpool(outside_sharing.new_invite, person_id)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    person = _person_view(person_id, admin)
    _audit(str(admin["username"]), f"Withdrew {person.name}'s Tailscale share link to make a new one.")
    return models.SharingPersonResponse(ok=True, person=person)


@router.put("/people/{person_id}", response_model=models.SharingPersonResponse, response_model_exclude_none=True)
async def change_days(
    person_id: str, payload: models.SharingDaysRequest, admin: OperatorMutation
) -> models.SharingPersonResponse:
    try:
        await run_in_threadpool(outside_sharing.set_days, person_id, payload.days)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    person = _person_view(person_id, admin)
    _audit(str(admin["username"]), f"Changed how long {person.name} can open shared files.")
    return models.SharingPersonResponse(ok=True, person=person)


@router.delete("/people/{person_id}", response_model=models.OkResponse, response_model_exclude_none=True)
async def remove_person(person_id: str, admin: OperatorMutation) -> models.OkResponse:
    """End their access now: their Tailscale share, then every link sent to them."""
    try:
        name = _person_view(person_id, admin).name
    except ApiError:
        return models.OkResponse(ok=True)
    try:
        await run_in_threadpool(outside_sharing.remove_person, person_id)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    _audit(str(admin["username"]), f"Removed {name} from sharing outside the household.")
    return models.OkResponse(ok=True)


@router.get("/guest-apps", response_model=models.GuestAppsResponse, response_model_exclude_none=True)
async def guest_apps(_admin: Operator) -> models.GuestAppsResponse:
    """Installed apps that can be given to someone outside the household, and what they see there."""
    return models.GuestAppsResponse.model_validate({"apps": await run_in_threadpool(guests.available)})


@router.put("/people/{person_id}/apps", response_model=models.GuestAppsSaved, response_model_exclude_none=True)
async def set_guest_apps(person_id: str, payload: models.GuestAppsRequest, admin: OperatorMutation) -> JSONResponse:
    """Let an outside person sign in to these apps (none: links only). The first time, the answer holds
    the link that lets them choose a password; it is never stored or shown again."""
    try:
        _record, invite = await run_in_threadpool(outside_sharing.set_apps, person_id, payload.email, payload.apps)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    person = _person_view(person_id, admin)
    _audit(
        str(admin["username"]),
        f"{person.name} may sign in to: {', '.join(payload.apps) or 'no apps (links only)'}.",
    )
    body = models.GuestAppsSaved(person=person, invite=models.GuestInvite.model_validate(invite) if invite else None)
    return JSONResponse(body.model_dump(mode="json", exclude_none=True), headers={"Cache-Control": "no-store"})


@router.post("/people/{person_id}/apps/invite", response_model=models.GuestAppsSaved, response_model_exclude_none=True)
async def guest_invite(person_id: str, admin: OperatorMutation) -> JSONResponse:
    """A new link for a guest whose last one ran out before they chose a password."""
    try:
        invite = await run_in_threadpool(outside_sharing.app_invite, person_id)
    except _ERRORS as exc:
        raise _fail(exc) from exc
    body = models.GuestAppsSaved(
        person=_person_view(person_id, admin), invite=models.GuestInvite.model_validate(invite)
    )
    return JSONResponse(body.model_dump(mode="json", exclude_none=True), headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- Tailscale (administrators)


@router.get("/tailscale", response_model=models.SharingTailscaleResponse, response_model_exclude_none=True)
async def tailscale(_admin: Operator) -> models.SharingTailscaleResponse:
    """Whether Tailscale is connected for sharing, and whether outside people reach only Nextcloud."""
    status = await run_in_threadpool(outside_sharing.tailscale_status)
    return models.SharingTailscaleResponse(ok=True, tailscale=models.SharingTailscale.model_validate(status))


@router.put("/tailscale", response_model=models.SharingTailscaleResponse, response_model_exclude_none=True)
async def connect_tailscale(
    payload: models.TailscaleConnectRequest, admin: OperatorMutation
) -> models.SharingTailscaleResponse:
    try:
        await run_in_threadpool(tailscale_share.save, payload.client_id, payload.client_secret)
    except tailscale_share.TailscaleError as exc:
        raise ApiError(422, str(exc)) from exc
    _audit(str(admin["username"]), "Connected Tailscale for sharing outside the household.")
    status = await run_in_threadpool(outside_sharing.tailscale_status)
    return models.SharingTailscaleResponse(ok=True, tailscale=models.SharingTailscale.model_validate(status))


@router.delete("/tailscale", response_model=models.OkResponse, response_model_exclude_none=True)
async def disconnect_tailscale(admin: OperatorMutation) -> models.OkResponse:
    await run_in_threadpool(tailscale_share.forget)
    _audit(str(admin["username"]), "Disconnected Tailscale from sharing outside the household.")
    return models.OkResponse(ok=True)
