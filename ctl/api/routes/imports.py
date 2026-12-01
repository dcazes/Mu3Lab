"""Move in: anyone in the household brings their own data from another service (ctl/imports)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ctl import imports
from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import IdentityData, Owner, OwnerMutation
from ctl.host.runtime import RuntimePaths

router = APIRouter(prefix="/api/v1/imports", tags=["imports"], route_class=ContractRoute)


def _person(identity: IdentityData) -> dict[str, str]:
    return {
        "uid": str(identity["subject_id"]),
        "username": str(identity.get("username") or ""),
        "email": str(identity.get("email") or ""),
        "name": str(identity.get("display_name") or identity.get("username") or ""),
    }


def _overview(uid: str) -> models.ImportsResponse:
    paths = RuntimePaths()
    owner = imports.files_app()
    store = runtime.job_store()
    return models.ImportsResponse.model_validate(
        {
            "files_app": bool(
                owner
                and (owner.manifest.tier != "optional" or (paths.projects / owner.id / "docker-compose.yml").is_file())
            ),
            "imports": imports.available(paths),
            "recent": imports.recent(store, uid) if store else [],
        }
    )


@router.get("", response_model=models.ImportsResponse, response_model_exclude_none=True)
async def overview(identity: Owner) -> models.ImportsResponse:
    """What can be brought in, and your own imports so far."""
    return await run_in_threadpool(_overview, str(identity["subject_id"]))


@router.post("", response_model=models.JobResponse, response_model_exclude_none=True)
def start(payload: models.ImportRequest, request: Request, identity: OwnerMutation) -> models.JobResponse:
    """Import an export you put in your Nextcloud, into the app chosen. Runs as you, for you only."""
    store = runtime.job_store()
    try:
        job = imports.start(
            store,
            _person(identity),
            payload.app,
            payload.importer,
            payload.files,
            idempotency_key=runtime.idempotency_key(request),
        )
    except imports.ImportFailed as exc:
        raise ApiError(422, str(exc), code="import_refused") from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})
