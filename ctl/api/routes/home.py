"""Home: each person's widget board, and the outside data its widgets show."""

from __future__ import annotations

import asyncio
import hashlib
import json
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ctl.api import machine_view, models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import IdentityData, Member, MemberMutation, Operator, OperatorMutation, Owner, OwnerMutation
from ctl.chat import chat_ops, chat_recent
from ctl.home import app_widgets, home_board, home_search, home_widgets, thermostat, voice
from ctl.host.runtime import RuntimePaths


def _length(request: Request) -> int:
    """The body's declared size (0 when not given or not a number; the body is checked again once read)."""
    try:
        return int(request.headers.get("content-length") or 0)
    except ValueError:
        return 0


router = APIRouter(prefix="/api/v1/home", tags=["home"], route_class=ContractRoute)


# Whose boards: a machine's id; empty is the home machine's.
Machine = Annotated[str, Query(max_length=60)]


def _machine(machine: str, person: IdentityData) -> str:
    machine_view.require_visible(machine, person)
    return machine


def _board(uid: str, is_admin: bool, tab: str = "", machine: str = "") -> models.HomeBoard:
    board = home_board.load(uid, is_admin=is_admin, tab=tab, machine=machine)
    return models.HomeBoard.model_validate(
        {
            "widgets": board.widgets,
            "customized": board.customized,
            "columns": board.columns,
            "placement": board.placement,
            "column_choices": list(home_board.COLUMN_CHOICES),
            "base_columns": home_board.BASE_COLUMNS,
            "kinds": home_board.kinds(is_admin=is_admin),
            "tab": board.tab,
            "tabs": list(board.tabs),
            "look": board.look or {},
            "household": board.household,
            "addable": list(board.addable),
            "new_layout": board.new_layout,
        }
    )


@router.get("/board", response_model=models.HomeBoard)
def read_board(person: Owner, tab: str = Query(default="", max_length=40), machine: Machine = "") -> models.HomeBoard:
    return _board(str(person["subject_id"]), bool(person.get("is_admin")), tab, _machine(machine, person))


@router.put("/board", response_model=models.HomeBoard)
def save_board(payload: models.HomeBoardRequest, person: OwnerMutation, machine: Machine = "") -> models.HomeBoard:
    uid, is_admin = str(person["subject_id"]), bool(person.get("is_admin"))
    machine = _machine(machine, person)
    try:
        home_board.save(
            uid,
            payload.widgets,
            is_admin=is_admin,
            columns=payload.columns,
            placement=payload.placement,
            tab=payload.tab,
            look=payload.look,
            machine=machine,
        )
    except home_board.BoardError as exc:
        raise ApiError(400, str(exc), code="board_invalid") from None
    return _board(uid, is_admin, payload.tab, machine)


@router.delete("/board", response_model=models.HomeBoard)
def reset_board(
    person: OwnerMutation, tab: str = Query(default="", max_length=40), machine: Machine = ""
) -> models.HomeBoard:
    """Back to the household board, or the starter set when there is none (that board only, when the
    person keeps several)."""
    machine = _machine(machine, person)
    home_board.reset(str(person["subject_id"]), tab, machine, is_admin=bool(person.get("is_admin")))
    return _board(str(person["subject_id"]), bool(person.get("is_admin")), tab, machine)


@router.post("/board/layout", response_model=models.HomeBoard)
def board_layout(payload: models.HomeBoardLayoutRequest, person: OwnerMutation) -> models.HomeBoard:
    """The person's answer to the new ready-made layout for a board they had arranged: use it, or keep theirs."""
    uid, is_admin = str(person["subject_id"]), bool(person.get("is_admin"))
    home_board.answer_layout(uid, payload.tab, use=payload.use, is_admin=is_admin)
    return _board(uid, is_admin, payload.tab)


@router.put("/board/tabs", response_model=models.HomeBoardTabs)
def save_board_tabs(
    payload: models.HomeBoardTabsRequest, person: OwnerMutation, machine: Machine = ""
) -> models.HomeBoardTabs:
    """The person's boards renamed, reordered, added or removed, all at once."""
    try:
        tabs, addable = home_board.save_tabs(
            str(person["subject_id"]),
            [tab.model_dump() for tab in payload.tabs],
            _machine(machine, person),
            is_admin=bool(person.get("is_admin")),
        )
    except home_board.BoardError as exc:
        raise ApiError(400, str(exc), code="board_invalid") from None
    return models.HomeBoardTabs.model_validate({"tabs": list(tabs), "addable": list(addable)})


def _read(
    kind: str, settings: dict[str, Any], person: IdentityData, states: dict[str, str], *, wait: bool = True
) -> dict[str, Any] | None:
    """One widget's data: Mu3Lab's own kinds and app widgets alike (None for a kind with no data).
    ``wait`` false: what is known now, while anything out of date is read in the background."""
    own = home_board.KINDS.get(kind)
    if own is not None:
        if own.read is None:
            return None
        return app_widgets.read_own(
            kind,
            own.read,
            refresh_seconds=own.refresh_seconds,
            settings=home_board.settings(kind, settings),
            wait=wait,
        )
    is_admin = bool(person.get("is_admin"))
    widget = app_widgets.find(kind, is_admin=is_admin)
    if widget is None:
        return None
    return app_widgets.read(
        widget,
        service_state=states.get(widget.app.id, "not_installed"),
        is_admin=is_admin,
        uid=str(person["subject_id"]),
        email=str(person.get("email") or ""),
        settings=settings,
        wait=wait,
    )


def _forget(kind: str) -> None:
    own = home_board.KINDS.get(kind)
    if own is None or own.read is not None:
        app_widgets.forget(kind)


@router.get("/widgets/{kind}/data", response_model=models.HomeWidgetData)
async def widget_data(
    kind: str, person: Member, fresh: bool = False, settings: str = Query(default="", max_length=4000)
) -> models.HomeWidgetData:
    """One widget's data, for a widget being set up (the board's own come from ``/board/data``);
    ``fresh`` asks again (Refresh). ``settings``: that widget's own settings as JSON."""
    from ctl.api.service_view import service_states

    if home_board.kind_of(kind, is_admin=bool(person.get("is_admin"))) is None:
        raise ApiError(404, "This widget is not available to you.", code="widget_unavailable")
    if fresh:
        _forget(kind)
    states = await run_in_threadpool(service_states, person)
    data = await run_in_threadpool(_read, kind, _settings_of(settings), person, states)
    if data is None:
        raise ApiError(404, "This widget has no data of its own.", code="widget_unavailable")
    return models.HomeWidgetData.model_validate(data)


@router.get("/widgets/known", response_model=models.HomeWidgetsKnown)
def widgets_known(person: Owner) -> models.HomeWidgetsKnown:
    """The last figures of each app widget this person may add, for the gallery's previews. No app is asked."""
    is_admin = bool(person.get("is_admin"))
    found = {
        widget.kind: app_widgets.known(widget, is_admin=is_admin, uid=str(person["subject_id"]))
        for widget in app_widgets.offered(is_admin=is_admin)
    }
    return models.HomeWidgetsKnown.model_validate({"widgets": {kind: data for kind, data in found.items() if data}})


@router.get("/board/data", response_model=models.HomeBoardData)
async def board_data(
    person: Owner, tab: str = Query(default="", max_length=40), machine: Machine = ""
) -> models.HomeBoardData:
    """Every widget's data on one of the person's boards, at once: what is known now, without waiting for
    any app. Each widget's data is kept for its own time (an app widget's ``refresh_seconds``); one that
    is out of date is read in the background and marked ``refreshing``, and the next ask has it."""
    from ctl.api.service_view import service_states

    uid, is_admin = str(person["subject_id"]), bool(person.get("is_admin"))
    board = await run_in_threadpool(
        lambda: home_board.load(uid, is_admin=is_admin, tab=tab, machine=_machine(machine, person))
    )
    states = await run_in_threadpool(service_states, person)
    widgets = [child for widget in board.widgets for child in [widget, *widget.get("children", [])]]
    found = await asyncio.gather(
        *(
            run_in_threadpool(partial(_read, widget["kind"], widget["settings"], person, states, wait=False))
            for widget in widgets
        )
    )
    return models.HomeBoardData.model_validate(
        {"widgets": {widget["id"]: data for widget, data in zip(widgets, found, strict=True) if data is not None}}
    )


@router.put("/board/shown", response_model=models.HomeBoardShown)
def show_board(payload: models.HomeBoardShown, person: OwnerMutation, machine: Machine = "") -> models.HomeBoardShown:
    """The board the person has open: Home opens on it next time, on any device."""
    home_board.show(
        str(person["subject_id"]), payload.tab, _machine(machine, person), is_admin=bool(person.get("is_admin"))
    )
    return payload


@router.post("/board/household", response_model=models.HomeBoard)
def share_household(
    admin: OperatorMutation, tab: str = Query(default="", max_length=40), machine: Machine = ""
) -> models.HomeBoard:
    """Share one of this administrator's boards with the household: new people start from it, and
    anyone can go back to it. Only its layout and settings are shared; each person's widgets still
    show only what that person may see."""
    uid = str(admin["subject_id"])
    machine = _machine(machine, admin)
    home_board.share_household(uid, tab, machine)
    look = home_board.load(uid, is_admin=True, tab=tab, machine=machine).look or {}
    if look.get("picture"):
        _share_picture(uid, str(look["picture"]))
    _audit(admin, "home.household_shared", "Shared a board as the household board.")
    return _board(uid, True, tab, machine)


@router.delete("/board/household", response_model=models.HomeBoard)
def stop_household(admin: OperatorMutation, machine: Machine = "") -> models.HomeBoard:
    machine = _machine(machine, admin)
    home_board.stop_household(machine)
    _audit(admin, "home.household_stopped", "Stopped sharing the household board.")
    return _board(str(admin["subject_id"]), True, machine=machine)


# --- Pictures behind a board ------------------------------------------------------------

PICTURE_BYTES = 4_000_000
PICTURE_TYPES = {b"\xff\xd8\xff": "jpg", b"\x89PNG": "png", b"RIFF": "webp"}
MEDIA = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def _pictures(owner: str) -> Path:
    """Each person's board pictures (and the household board's), kept with Mu3Lab's state."""
    folder = "household" if owner == home_board.HOUSEHOLD else hashlib.sha256(owner.encode()).hexdigest()[:24]
    return RuntimePaths().state / "home-pictures" / folder


def _share_picture(uid: str, picture: str) -> None:
    source = _pictures(uid) / picture
    if source.is_file():
        target = _pictures(home_board.HOUSEHOLD)
        target.mkdir(parents=True, exist_ok=True)
        (target / picture).write_bytes(source.read_bytes())


@router.post("/board/pictures", response_model=models.HomeBoardPicture)
async def upload_picture(request: Request, person: OwnerMutation) -> models.HomeBoardPicture:
    """A picture for behind a board (the dashboard makes it small first): JPEG, PNG or WebP."""
    body = await request.body()
    if not body or len(body) > PICTURE_BYTES:
        raise ApiError(400, "Choose a picture smaller than 4 MB.", code="picture_invalid")
    kind = next((name for magic, name in PICTURE_TYPES.items() if body.startswith(magic)), "")
    if not kind or (kind == "webp" and body[8:12] != b"WEBP"):
        raise ApiError(400, "Choose a JPEG, PNG or WebP picture.", code="picture_invalid")
    name = f"{hashlib.sha256(body).hexdigest()[:32]}.{kind}"
    folder = _pictures(str(person["subject_id"]))

    def keep() -> None:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(body)

    await run_in_threadpool(keep)
    return models.HomeBoardPicture(picture=name)


@router.get(
    "/board/pictures/{picture}",
    response_class=Response,
    responses={200: {"content": {"image/*": {}}, "description": "A picture behind one of the person's boards."}},
)
def board_picture(picture: str, person: Owner) -> Response:
    if not home_board.PICTURE_ID.match(picture):
        raise ApiError(404, "not found")
    for owner in (str(person["subject_id"]), home_board.HOUSEHOLD):
        path = _pictures(owner) / picture
        if path.is_file():
            return Response(
                path.read_bytes(),
                media_type=MEDIA[picture.rsplit(".", 1)[1]],
                headers={"Cache-Control": "private, max-age=86400, immutable"},
            )
    raise ApiError(404, "not found")


def _settings_of(text: str) -> dict:
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _widget(kind: str, person: IdentityData) -> app_widgets.Offered:
    widget = app_widgets.find(kind, is_admin=bool(person.get("is_admin")))
    if widget is None:
        raise ApiError(404, "This widget is not available to you.", code="widget_unavailable")
    return widget


@router.post("/widgets/{kind}/action", response_model=models.HomeWidgetActionResult)
async def widget_action(
    kind: str, payload: models.HomeWidgetAction, person: MemberMutation
) -> models.HomeWidgetActionResult:
    """A ticked box in an app widget (a habit done, a chore finished), or a view's change (a note
    saved): the app records it, as the person."""
    widget = _widget(kind, person)
    try:
        result = await run_in_threadpool(
            lambda: app_widgets.act(
                widget,
                payload.action,
                is_admin=bool(person.get("is_admin")),
                uid=str(person["subject_id"]),
                email=str(person.get("email") or ""),
                settings=dict(payload.settings),
                payload=dict(payload.data),
            )
        )
    except app_widgets.WidgetError as exc:
        raise ApiError(502, str(exc), code="widget_action_failed") from None
    return models.HomeWidgetActionResult.model_validate({"result": result})


@router.get(
    "/widgets/{kind}/file/{name}",
    response_class=Response,
    responses={200: {"content": {"image/*": {}}, "description": "The file, read from the app as the viewer."}},
)
async def widget_file(
    kind: str, name: str, person: Member, settings: str = Query(default="", max_length=4000)
) -> Response:
    """One file an app widget shows (a slideshow's photo), read from the app with the viewer's own access."""
    widget = _widget(kind, person)
    try:
        content, media = await run_in_threadpool(
            lambda: app_widgets.file(
                widget,
                name,
                is_admin=bool(person.get("is_admin")),
                uid=str(person["subject_id"]),
                email=str(person.get("email") or ""),
                settings=_settings_of(settings),
            )
        )
    except app_widgets.WidgetError as exc:
        raise ApiError(502, str(exc), code="widget_file_failed") from None
    # The viewer's own photo: kept by their browser only, never by anything in between.
    return Response(content, media_type=media, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/widgets/{kind}/key", response_model=models.HomeWidgetKeyStatus)
def widget_key_status(kind: str, person: Member) -> models.HomeWidgetKeyStatus:
    """Whether a key is saved for this widget; the key itself is never sent back."""
    widget = _widget(kind, person)
    return models.HomeWidgetKeyStatus(saved=app_widgets.has_key(widget, uid=str(person["subject_id"])))


@router.put("/widgets/{kind}/key", response_model=models.HomeWidgetKeyStatus)
def save_widget_key(
    kind: str, payload: models.HomeWidgetKeyRequest, person: MemberMutation
) -> models.HomeWidgetKeyStatus:
    widget = _widget(kind, person)
    if widget.spec.key is None:
        raise ApiError(400, "This widget does not take a key.", code="widget_key_unused")
    # Administrators-only widgets share one key, which only administrators may change.
    app_widgets.save_key(widget, payload.key, uid=str(person["subject_id"]))
    return models.HomeWidgetKeyStatus(saved=bool(payload.key.strip()))


@router.get("/places", response_model=models.PlacesResponse)
async def search_places(_member: Member, q: str = "") -> models.PlacesResponse:
    try:
        found = await run_in_threadpool(home_widgets.places, q)
    except home_widgets.WidgetError as exc:
        raise ApiError(503, str(exc), code="places_unavailable") from None
    return models.PlacesResponse.model_validate({"places": found})


@router.get("/rates", response_model=models.RatesResponse)
async def read_rates(_member: Member, base: str = Query("USD", max_length=3)) -> models.RatesResponse:
    """Today's currency reference rates (the European Central Bank's), for the conversion widget."""
    try:
        data = await run_in_threadpool(home_widgets.rates, base)
    except home_widgets.WidgetError as exc:
        raise ApiError(503, str(exc), code="rates_unavailable") from None
    return models.RatesResponse.model_validate(data)


@router.post("/ask", response_model=models.AskResponse)
async def ask(payload: models.AskRequest, person: OwnerMutation) -> models.AskResponse:
    name = str(person.get("display_name") or person.get("username") or "").split(" ")[0]
    try:
        answer = await run_in_threadpool(
            lambda: home_widgets.ask(payload.question, person=name, uid=str(person["subject_id"]))
        )
    except home_widgets.WidgetError as exc:
        raise ApiError(503, str(exc), code="ask_unavailable") from None
    return models.AskResponse(answer=answer)


@router.post(
    "/transcribe",
    response_model=models.TranscriptResponse,
    openapi_extra={"requestBody": {"content": {"audio/webm": {"schema": {"type": "string", "format": "binary"}}}}},
)
async def transcribe(request: Request, person: OwnerMutation) -> models.TranscriptResponse:
    """The words in a short recording (the body: audio/webm, ogg, mp4 or wav), from the speech model."""
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if not media_type.startswith("audio/"):
        raise ApiError(415, "Send the recording as audio.", code="not_audio")
    if _length(request) > voice.MAX_AUDIO:
        raise ApiError(413, "That recording is too long; keep it to a few minutes.", code="too_long")
    audio = await request.body()
    try:
        text = await run_in_threadpool(lambda: voice.transcribe(audio, media_type, uid=str(person["subject_id"])))
    except home_widgets.WidgetError as exc:
        raise ApiError(503, str(exc), code="transcribe_unavailable") from None
    return models.TranscriptResponse(text=text)


@router.post("/talk", response_model=models.TalkResponse)
async def talk(person: OwnerMutation) -> models.TalkResponse:
    """A new call with the voice assistant, as this person (the Talk widget)."""
    try:
        details = voice.talk_token(str(person.get("email") or ""), str(person.get("display_name") or ""))
    except home_widgets.WidgetError as exc:
        raise ApiError(503, str(exc), code="talk_unavailable") from None
    return models.TalkResponse.model_validate(details)


@router.get("/ask/chats", response_model=models.AskChats)
async def ask_chats(person: Owner, app: str = "") -> models.AskChats:
    """The chat apps the Ask widget can switch between, and the person's newest chats in one."""
    apps = await run_in_threadpool(chat_recent.choices)
    household = await run_in_threadpool(chat_ops.selected)
    chosen = next((item for item in apps if item.id == app), None) or (apps[0] if apps else None)
    reply: dict = {
        "apps": [{"id": item.id, "name": item.manifest.name} for item in apps],
        "household_id": household.id,
    }
    if chosen is None:
        return models.AskChats.model_validate(reply | {"detail": "No chat app is installed yet."})
    uid = str(person["subject_id"])
    reply |= {
        "app_id": chosen.id,
        "app_name": chosen.manifest.name,
        "prompt_url": await run_in_threadpool(chat_recent.prompt_url, chosen),
    }
    try:
        reply["chats"] = await run_in_threadpool(
            lambda: chat_recent.recent(chosen, uid=uid, email=str(person.get("email") or ""))
        )
    except chat_recent.RecentError as exc:
        reply["detail"] = str(exc)
    return models.AskChats.model_validate(reply)


@router.get("/search", response_model=models.SearchModes)
def search_modes(_member: Member) -> models.SearchModes:
    """Which halves of the Search widget work now."""
    return models.SearchModes.model_validate(home_search.available())


@router.post("/search", response_model=models.SearchResponse)
async def search(payload: models.SearchRequest, _person: MemberMutation) -> models.SearchResponse:
    """The Search widget: SearXNG's results, or a page or a deep search through Firecrawl."""
    try:
        found = await run_in_threadpool(home_search.search, payload.query, payload.mode)
    except home_search.SearchError as exc:
        raise ApiError(503, str(exc), code="search_unavailable") from None
    return models.SearchResponse.model_validate(found)


def _audit(admin: IdentityData, event: str, detail: str) -> None:
    runtime.job_store().record_audit(actor=str(admin["username"]), event=event, detail=detail)


def _thermostat_error(exc: thermostat.ThermostatError) -> ApiError:
    return ApiError(503, str(exc), code="thermostat_unavailable")


@router.get("/thermostat", response_model=models.ThermostatStatus)
async def read_thermostat(_member: Member) -> models.ThermostatStatus:
    try:
        return models.ThermostatStatus.model_validate(await thermostat.status())
    except thermostat.ThermostatError as exc:
        raise _thermostat_error(exc) from None


@router.post("/thermostat", response_model=models.ThermostatStatus)
async def change_thermostat(payload: models.ThermostatChange, admin: OperatorMutation) -> models.ThermostatStatus:
    """Everyone sees the thermostat; administrators change it."""
    try:
        reading = await thermostat.change(**payload.model_dump(exclude_none=True))
    except thermostat.ThermostatError as exc:
        raise _thermostat_error(exc) from None
    _audit(admin, "thermostat.changed", _said(payload))
    return models.ThermostatStatus.model_validate(reading)


def _said(change: models.ThermostatChange) -> str:
    parts = [f"mode {change.mode}" if change.mode else "", f"{change.comfort}" if change.comfort else ""]
    parts.append("resume schedule" if change.resume else "")
    if change.comfort_temps:
        temps = change.comfort_temps
        parts += [
            f"{temps.name} {side} {value:g} °C"
            for side, value in (("heat to", temps.heat_to), ("cool to", temps.cool_to))
            if value is not None
        ]
    parts += [
        f"{label} {value:g} °C"
        for label, value in (("target", change.target), ("heat to", change.heat_to), ("cool to", change.cool_to))
        if value is not None
    ]
    return "Thermostat: " + ", ".join(part for part in parts if part) + "."


@router.get("/devices/thermostat", response_model=models.HomeKitDevices)
async def find_thermostats(_admin: Operator) -> models.HomeKitDevices:
    """HomeKit thermostats on the home network (takes several seconds)."""
    try:
        return models.HomeKitDevices.model_validate({"devices": await thermostat.discover()})
    except thermostat.ThermostatError as exc:
        raise _thermostat_error(exc) from None


@router.post("/devices/thermostat", response_model=models.ThermostatStatus)
async def pair_thermostat(payload: models.ThermostatPairRequest, admin: OperatorMutation) -> models.ThermostatStatus:
    try:
        paired = await thermostat.pair(payload.device_id, payload.code)
        reading = await thermostat.status()
    except thermostat.ThermostatError as exc:
        raise ApiError(409, str(exc), code="thermostat_pairing_failed") from None
    _audit(admin, "thermostat.paired", f"Paired {paired['name']} with Mu3Lab.")
    return models.ThermostatStatus.model_validate(reading)


@router.delete("/devices/thermostat", response_model=models.ThermostatStatus)
async def unpair_thermostat(admin: OperatorMutation) -> models.ThermostatStatus:
    await thermostat.unpair()
    _audit(admin, "thermostat.removed", "Removed the thermostat from Mu3Lab.")
    return models.ThermostatStatus(paired=False)
