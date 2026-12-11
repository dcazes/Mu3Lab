"""Leaving for good, and coming back (ctl/household/departures.py). Administrators only."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.routes.people import _NO_STORE, _audit, _authentik_origin
from ctl.api.security import Operator, OperatorMutation
from ctl.household import departures

router = APIRouter(prefix="/api/v1/departures", tags=["people"], route_class=ContractRoute)


def _actor(admin) -> dict[str, str]:
    return {"username": str(admin["username"]), "uid": str(admin["subject_id"] or "")}


@router.get("", response_model=models.DeparturesResponse, response_model_exclude_none=True)
async def overview(_admin: Operator) -> models.DeparturesResponse:
    """Every export, and what an export covers here."""
    found = await run_in_threadpool(departures.exports)
    covers = await run_in_threadpool(departures.overview)
    return models.DeparturesResponse.model_validate({"ok": True, "exports": found, **covers})


@router.post("/export", response_model=models.JobResponse, response_model_exclude_none=True)
def export(payload: models.DepartureExportRequest, admin: OperatorMutation) -> models.JobResponse:
    """Export everything one person keeps, into a new export."""
    try:
        job = departures.start(runtime.job_store(), "export", _actor(admin), username=payload.username)
    except departures.DepartureError as exc:
        raise ApiError(409, str(exc), code="departure_refused") from exc
    _audit(str(admin["username"]), f"Exporting {payload.username}'s data.")
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/delete", response_model=models.JobResponse, response_model_exclude_none=True)
def delete(payload: models.DepartureDeleteRequest, admin: OperatorMutation) -> models.JobResponse:
    """Delete someone already removed, and everything they keep, once an export holds it."""
    try:
        job = departures.start(
            runtime.job_store(),
            "delete",
            _actor(admin),
            username=payload.username,
            export_id=payload.export,
            accept_missing=payload.accept_missing,
        )
    except departures.DepartureError as exc:
        raise ApiError(409, str(exc), code="departure_refused") from exc
    _audit(str(admin["username"]), f"Deleting {payload.username} for good.")
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/{export_id}/bring-back", response_model=models.PersonResponse, response_model_exclude_none=True)
async def bring_back(export_id: str, admin: OperatorMutation) -> JSONResponse:
    """Re-add the person in an export, with an invitation; their apps' data goes back as they sign in."""
    origin = _authentik_origin()
    try:
        added = await run_in_threadpool(departures.bring_back, export_id, origin)
    except departures.DepartureError as exc:
        raise ApiError(409, str(exc), code="departure_refused", headers=_NO_STORE) from exc
    _audit(str(admin["username"]), f"Bringing back {added['person']['username']} from an export.")
    return JSONResponse(
        models.PersonResponse.model_validate({"ok": True, **added}).model_dump(mode="json", exclude_none=True),
        headers=_NO_STORE,
    )


@router.get("/{export_id}/download")
def download(export_id: str, _admin: Operator) -> StreamingResponse:
    """The export as one zip, made while it downloads."""
    try:
        name, pieces = departures.zipped(export_id)
    except departures.DepartureError as exc:
        raise ApiError(404, str(exc), code="export_missing") from exc
    return StreamingResponse(
        pieces,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"', **_NO_STORE},
    )


@router.delete("/{export_id}", response_model=models.OkResponse)
def remove(export_id: str, admin: OperatorMutation) -> models.OkResponse:
    """Delete an export for good."""
    try:
        departures.remove_export(export_id)
    except departures.DepartureError as exc:
        raise ApiError(409, str(exc), code="departure_refused") from exc
    _audit(str(admin["username"]), f"Deleted the export {export_id}.")
    return models.OkResponse(ok=True)
