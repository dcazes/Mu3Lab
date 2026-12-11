"""Settings > Storage: drives, shared folders and who sees each in Nextcloud. Administrators only."""

from __future__ import annotations

import threading
import time
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ctl.api import machine_view, models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Operator, OperatorMutation
from ctl.drives import libraries, storage
from ctl.host.runtime import RuntimePaths
from ctl.household import people
from ctl.machines import agent_client, drive_list, registry
from ctl.store import records

router = APIRouter(prefix="/api/v1/system/storage", tags=["storage"], route_class=ContractRoute)

# Whose drives and libraries: a machine's id; empty is the home machine's.
MachineId = Annotated[str, Query(max_length=60)]


def _other_machine(machine: str, operator) -> registry.Machine | None:
    """The machine asked for when it isn't home (404 when there is none, from ``require_visible``); None means home's."""
    machine_view.require_visible(machine, operator)
    if not machine:
        return None
    found = registry.get(machine)
    return None if found.is_home else found


def _drives_of(machine: registry.Machine) -> list[dict[str, Any]]:
    """Another machine's drives: asked of its agent when it is on, else what it reported at joining."""
    try:
        return drive_list.as_storage(drive_list.of_machine(machine, RuntimePaths(), live=machine.state == "on"))
    except agent_client.MachineUnreachable as exc:
        raise ApiError(503, f"The drives could not be listed: {exc}") from exc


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


def _other_status(machine: registry.Machine) -> models.StorageStatus:
    """Another machine: its drives only. Shared folders and people are the household's, shown for home."""
    return models.StorageStatus.model_validate(
        {"ok": True, "drives": _drives_of(machine), "folders": [], "people": [], "files_app": False}
    )


@router.get("", response_model=models.StorageStatus, response_model_exclude_none=True)
async def storage_status(operator: Operator, machine: MachineId = "") -> models.StorageStatus:
    other = _other_machine(machine, operator)
    if other is not None:
        return await run_in_threadpool(_other_status, other)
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


def _libraries(other: registry.Machine | None) -> models.StorageLibraries:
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
        for drive in (storage.drives(paths) if other is None else _drives_of(other))
        if drive.get("state") == "ok" and not drive.get("problem")
    ]
    holder = other.id if other else libraries.record_machine({}, paths)  # the home machine's id
    store = runtime.job_store()
    jobs = store.jobs_for_service(libraries.SERVICE_ID, limit=1) if store else []
    return models.StorageLibraries.model_validate(
        {
            "libraries": libraries.overview(paths, holder),
            "drives": drives,
            "measuring": stale or _measuring.locked(),
            "job": jobs[0] if jobs else None,
        }
    )


def storage_sizes_fresh(paths: RuntimePaths) -> bool:
    saved = records.get(*libraries.SIZES, paths)
    return time.time() - float(saved.get("at") or 0) < libraries.SIZE_MAX_AGE


@router.get("/libraries", response_model=models.StorageLibraries, response_model_exclude_none=True)
async def library_status(operator: Operator, machine: MachineId = "") -> models.StorageLibraries:
    """The big libraries on a machine (empty: home), where each is, its size, its apps and any old copies kept."""
    other = _other_machine(machine, operator)
    return await run_in_threadpool(_libraries, other)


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
    library = next((item for item in libraries.catalog() if item.id == library_id), None)
    if library is None:
        raise ApiError(404, "That library is not installed.", code="unknown_library")
    holder = libraries.machine_holding(library, RuntimePaths())
    if holder is not None and not holder.is_home and holder.state != "on":
        raise ApiError(409, f"{holder.name} isn't available ({holder.state.replace('_', ' ')}). Wake it first.")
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


def _lost_library(library_id: str) -> None:
    if not (libraries.locations().get(library_id) or {}).get("lost_from"):
        raise ApiError(409, "That library doesn't need a restore.", code="not_lost")


@router.post(
    "/libraries/{library_id}/restore-lost", response_model=models.JobResponse, response_model_exclude_none=True
)
def restore_lost_library(library_id: str, request: Request, operator: OperatorMutation) -> models.JobResponse:
    """Restore a library whose machine was removed from that machine's newest media backup, into home's folder."""
    _lost_library(library_id)
    try:
        found = libraries.lost_backup(library_id)
    except libraries.LibraryError as exc:
        raise ApiError(503, str(exc), code="backups_unavailable") from exc
    if found is None:
        raise ApiError(
            409,
            "There is no backup of this library from its old computer. You can start it empty instead.",
            code="no_backup",
        )
    return _library_job(
        request, operator, "restore-lost", {"library": library_id}, f"Restoring {library_id} from a backup."
    )


@router.post("/libraries/{library_id}/start-empty", response_model=models.JobResponse, response_model_exclude_none=True)
def start_library_empty(library_id: str, request: Request, operator: OperatorMutation) -> models.JobResponse:
    """Stop waiting for a restore: the library stays as it is on home, empty or as filled since."""
    _lost_library(library_id)
    return _library_job(request, operator, "start-empty", {"library": library_id}, f"Starting {library_id} empty.")
