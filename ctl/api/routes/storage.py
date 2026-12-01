"""Settings > Storage: drives, shared folders and who sees each in Nextcloud. Administrators only."""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator, OperatorMutation
from ctl.drives import libraries, storage
from ctl.host.runtime import RuntimePaths
from ctl.household import people
from ctl.store import records

router = APIRouter(prefix="/api/v1/system/storage", tags=["storage"], route_class=ContractRoute)


def _people() -> list[dict[str, Any]]:
    try:
        return [person for person in people.list_people() if person.get("active", True)]
    except people.PeopleError as exc:
        raise ApiError(503, str(exc)) from exc


def _files_app_installed(paths: RuntimePaths) -> bool:
    try:
        service = storage._nextcloud()
    except Exception:
        return False
    return (paths.projects / service.id / "docker-compose.yml").is_file()


def _status(household: list[dict[str, Any]]) -> models.StorageStatus:
    paths = RuntimePaths()
    try:
        drives = storage.drives(paths)
    except Exception as exc:  # lsblk missing or failing: the folders still list
        raise ApiError(503, f"The drives could not be listed: {exc}") from exc
    store = runtime.job_store()
    jobs = store.jobs_for_service(storage.SERVICE_ID, limit=1) if store else []
    return models.StorageStatus.model_validate(
        {
            "ok": True,
            "drives": drives,
            "folders": storage.folders(household, paths),
            "people": [
                {"username": p["username"], "name": p.get("name") or p["username"], "role": p.get("role") or ""}
                for p in household
            ],
            "files_app": _files_app_installed(paths),
            "job": jobs[0] if jobs else None,
        }
    )


def _apply(operator, detail: str) -> None:
    """Queue the job that brings disk access and Nextcloud in line, unless one is already waiting."""
    store = runtime.job_store()
    latest = store.jobs_for_service(storage.SERVICE_ID, limit=1)
    if latest and latest[0].get("state") == "queued":
        return
    store.create(
        kind="lifecycle",
        service_id=storage.SERVICE_ID,
        action=storage.ACTION,
        actor=operator["username"],
        actor_subject=runtime.mutation_subject(operator),
        namespace="system.storage",
        request={},
        params={},
        detail=detail,
    )


def _audit(operator, detail: str) -> None:
    store = runtime.job_store()
    if store:
        store.record_audit(actor=str(operator["username"]), event="storage.changed", detail=detail)


@router.get("", response_model=models.StorageStatus, response_model_exclude_none=True)
async def storage_status(_operator: Operator) -> models.StorageStatus:
    household = await run_in_threadpool(_people)
    return await run_in_threadpool(_status, household)


@router.put("/folders/{item_id}", response_model=models.StorageStatus, response_model_exclude_none=True)
async def set_folder_access(
    item_id: str, payload: models.StorageAccessRequest, operator: OperatorMutation
) -> models.StorageStatus:
    household = await run_in_threadpool(_people)
    try:
        await run_in_threadpool(
            storage.set_access, item_id, payload.everyone, dict(payload.people), household, RuntimePaths()
        )
    except storage.StorageError as exc:
        raise ApiError(409, str(exc)) from exc
    _audit(operator, f"Changed who sees shared folder {item_id}.")
    _apply(operator, "Updating who sees a shared folder.")
    return await run_in_threadpool(_status, household)


@router.post("/folders", response_model=models.StorageStatus, response_model_exclude_none=True)
async def create_folder(payload: models.StorageFolderRequest, operator: OperatorMutation) -> models.StorageStatus:
    household = await run_in_threadpool(_people)
    try:
        await run_in_threadpool(storage.create_folder, payload.drive, payload.name)
    except storage.StorageError as exc:
        raise ApiError(409, str(exc)) from exc
    _audit(operator, f"Made shared folder {payload.name}.")
    return await run_in_threadpool(_status, household)


@router.put("/people/{username}", response_model=models.StorageStatus, response_model_exclude_none=True)
async def set_person_access(
    username: str, payload: models.StoragePersonRequest, operator: OperatorMutation
) -> models.StorageStatus:
    household = await run_in_threadpool(_people)
    if username not in {str(p["username"]) for p in household}:
        raise ApiError(404, "That person isn't in the household.")
    try:
        await run_in_threadpool(storage.set_person, username, dict(payload.folders), household, RuntimePaths())
    except storage.StorageError as exc:
        raise ApiError(409, str(exc)) from exc
    _audit(operator, f"Changed which shared folders {username} sees.")
    _apply(operator, f"Updating which shared folders {username} sees.")
    return await run_in_threadpool(_status, household)


@router.post("/drives/seen", response_model=models.OkResponse, response_model_exclude_none=True)
async def drives_seen(_operator: OperatorMutation) -> models.OkResponse:
    """The Storage page was opened: drives found until now are no longer announced on Home."""
    await run_in_threadpool(storage.mark_seen)
    return models.OkResponse(ok=True)


# ---------------------------------------------------------------- big libraries on any drive

_measuring = threading.Lock()


def _measure() -> None:
    if not _measuring.acquire(blocking=False):
        return
    try:
        libraries.sizes(fresh=True)
    except (libraries.LibraryError, OSError):
        pass  # sizes stay unknown; the page still works
    finally:
        _measuring.release()


def _libraries() -> models.StorageLibraries:
    paths = RuntimePaths()
    stale = not storage_sizes_fresh(paths)
    if stale and not _measuring.locked():
        threading.Thread(target=_measure, name="mu3lab-library-sizes", daemon=True).start()
    drives = [
        {
            "id": drive["id"],
            "name": drive["name"],
            "free_bytes": int(drive.get("free_bytes") or 0),
            "size_bytes": int(drive.get("size_bytes") or 0),
        }
        for drive in storage.drives(paths)
        if drive.get("state") == "ok" and not drive.get("problem")
    ]
    store = runtime.job_store()
    jobs = store.jobs_for_service(libraries.SERVICE_ID, limit=1) if store else []
    return models.StorageLibraries.model_validate(
        {
            "libraries": libraries.overview(paths),
            "drives": drives,
            "measuring": stale or _measuring.locked(),
            "job": jobs[0] if jobs else None,
        }
    )


def storage_sizes_fresh(paths: RuntimePaths) -> bool:
    saved = records.get(*libraries.SIZES, paths)
    return time.time() - float(saved.get("at") or 0) < libraries.SIZE_MAX_AGE


@router.get("/libraries", response_model=models.StorageLibraries, response_model_exclude_none=True)
async def library_status(_operator: Operator) -> models.StorageLibraries:
    """The big libraries, where each is, its size, its apps and any old copies kept after a move."""
    return await run_in_threadpool(_libraries)


def _library_job(request: Request, operator, action: str, params: dict[str, str], detail: str) -> models.JobResponse:
    store = runtime.job_store()
    key = runtime.idempotency_key(request)
    previous = store.by_idempotency_key(
        key or "",
        kind="lifecycle",
        service_id=libraries.SERVICE_ID,
        action=action,
        actor=operator["username"],
        actor_subject=runtime.mutation_subject(operator),
        namespace=f"storage.library.{action}",
        request=params,
    )
    if previous:
        return models.JobResponse.model_validate({"ok": True, "duplicate": True, "job": previous})
    if store.active_jobs():
        raise ApiError(409, "Wait for the running tasks to finish first.", code="busy")
    job = store.create(
        kind="lifecycle",
        service_id=libraries.SERVICE_ID,
        action=action,
        actor=operator["username"],
        actor_subject=runtime.mutation_subject(operator),
        namespace=f"storage.library.{action}",
        request=params,
        params=params,
        detail=detail,
        idempotency_key=key,
    )
    _audit(operator, detail)
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/libraries/{library_id}/move", response_model=models.JobResponse, response_model_exclude_none=True)
def move_library(
    library_id: str, payload: models.LibraryMoveRequest, request: Request, operator: OperatorMutation
) -> models.JobResponse:
    """Move a library to another drive: copy while its apps work, stop them for the last copy, check, switch."""
    if library_id not in {item.id for item in libraries.catalog()}:
        raise ApiError(404, "That library is not installed.", code="unknown_library")
    return _library_job(
        request,
        operator,
        "move",
        {"library": library_id, "drive": payload.drive},
        f"Moving {library_id} to {payload.drive}.",
    )


@router.post("/libraries/{library_id}/delete-old", response_model=models.JobResponse, response_model_exclude_none=True)
def delete_old_copy(
    library_id: str, payload: models.LibraryDeleteRequest, request: Request, operator: OperatorMutation
) -> models.JobResponse:
    """Delete an old copy kept after a move (only one on Mu3Lab's list, never the library in use)."""
    kept = (libraries.locations().get(library_id) or {}).get("old", [])
    if not any(item.get("path") == payload.path for item in kept):
        raise ApiError(404, "That old copy is not on Mu3Lab's list.", code="unknown_copy")
    return _library_job(
        request,
        operator,
        "delete-old",
        {"library": library_id, "path": payload.path},
        f"Deleting the old copy of {library_id} in {payload.path}.",
    )
