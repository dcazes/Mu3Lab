"""Curated service status, lifecycle actions, configuration, and logs."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import (
    IdentityData,
    Member,
    MemberMutation,
    Operator,
    OperatorMutation,
)
from ctl.api.service_view import ACTIVE_WORKFLOW_STATES, INSTALLED_STATES, service_snapshot
from ctl.backup import backup_service
from ctl.backup.backups import BackupError
from ctl.backup.backups import protection as backup_protection
from ctl.backup.backups import readiness as backup_readiness
from ctl.backup.backups import snapshots as list_backups
from ctl.catalog import service_config
from ctl.catalog.registry import Service
from ctl.engine import machine_layout
from ctl.engine.service_ops import SUPPORTED_ACTIONS, UNINSTALL_ACTIONS, allowed_actions, project_path
from ctl.engine.service_state import status as service_status
from ctl.engine.service_state import tailnet_dns_name
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_releases, compute_switch, in_progress, upstream
from ctl.lifecycle import restore as app_restore
from ctl.lifecycle.maintenance import MAINTENANCE_ACTIONS
from ctl.machines import SERVICE_ID as MACHINES_SERVICE_ID
from ctl.machines import moves, placement, versions
from ctl.machines import registry as machine_registry
from ctl.rules import rules_for
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobConflict, JobStore, redact

ROOT = Path(__file__).resolve().parents[3]
MANUAL_INITIALIZATION_MODES = frozenset(
    {"oidc_first_login", "browser_registration", "local_account_manual", "manual_owner", "trusted_header"}
)

# An app must be installed (running or stopped) to be backed up, restored or updated. One stuck
# "starting" (running, never healthy) qualifies too: a restore or update is often its way out, as
# when an older release put back after a failed update is checked at the new release's health path.
MAINTENANCE_STATES = frozenset({"ready", "needs_setup", "needs_attention", "stopped", "starting"})
# While an app's earlier restore or update was interrupted, only these may run.
RECOVERY_ACTIONS = frozenset({"recover", "keep_update"})
SNAPSHOT_ID = re.compile(r"^[0-9a-f]{8,64}$")

router = APIRouter(prefix="/api/v1/services", tags=["services"], route_class=ContractRoute)


@router.get("", response_model=models.ServicesResponse, response_model_exclude_none=True)
def list_services(identity: Member) -> models.ServicesResponse:
    return models.ServicesResponse.model_validate(service_snapshot(identity))


def _effective_state(service: Service, control: ControlState | None) -> str:
    current_state = str(service_status(service, tailnet_dns_name(), ROOT)["state"])
    installed = control.installation(service.id) if control else None
    if installed and str(installed["state"]) in ACTIVE_WORKFLOW_STATES:
        current_state = str(installed["state"])
    elif installed and str(installed["state"]) == "failed" and current_state not in INSTALLED_STATES:
        current_state = "failed"
    if service_config.missing_required(service):
        current_state = "config_required"
    return current_state


# Household members may add apps; running, stopping and removing them is administration.
MEMBER_ACTIONS = frozenset({"install", "retry_setup"})


@router.post("/{service_id}/actions", response_model=models.JobResponse, response_model_exclude_none=True)
async def service_action(
    payload_model: models.ServiceActionRequest, service_id: str, request: Request, operator: MemberMutation
) -> models.JobResponse:
    """Queue one allowlisted service lifecycle action for the durable worker."""
    body = payload_model.model_dump()
    # State checks probe apps and read stores; keep them off the event loop.
    return models.JobResponse.model_validate(
        await run_in_threadpool(_queue_service_action, service_id, body, request, operator)
    )


def _queue_service_action(service_id: str, body: dict, request: Request, operator: IdentityData) -> dict[str, object]:
    action = str(body.get("action", ""))
    if action not in MEMBER_ACTIONS and not operator.get("is_admin"):
        raise ApiError(403, "Only a Mu3Lab administrator can do this.", code="admin_required")
    if action not in SUPPORTED_ACTIONS:
        raise ApiError(400, "unsupported service action")
    service = runtime.service(service_id)
    store = runtime.job_store()
    key = runtime.idempotency_key(request)
    subject = runtime.mutation_subject(operator)
    active = {str(job["id"]) for job in store.active_jobs()}
    note = in_progress.interrupted(service.id, active)
    blocking = bool(note) or bool(app_restore.leftovers(service, ROOT))
    if blocking and action not in RECOVERY_ACTIONS:
        raise ApiError(
            409,
            {
                "code": "recovery_required",
                "stage": "recovery",
                "message": f"A restore or update of {service.name} was interrupted; choose what happens first.",
                "retryable": False,
                "recommended_action": "Put the app back as it was, from its Backups card.",
            },
        )
    if backup_service.holding(service.id):
        raise ApiError(
            409,
            {
                "code": "backup_running",
                "stage": "backup",
                "message": f"{service.name} is being backed up; try again in a few minutes.",
                "retryable": True,
                "recommended_action": "Wait for the backup to finish.",
            },
        )
    previous = store.by_idempotency_key(
        key or "",
        kind="lifecycle",
        service_id=service.id,
        action=action,
        actor=operator["username"],
        actor_subject=subject,
        namespace="services.actions",
        request=body,
    )
    if previous:
        return {"ok": True, "duplicate": True, "job": previous}
    # Deleting data cannot be undone: the request must repeat the app's name,
    # so a replayed or scripted "uninstall" can never escalate to it.
    if action == "uninstall_delete_data" and str(body.get("confirm", "")).strip().casefold() != service.name.casefold():
        raise ApiError(400, f"type {service.name} to confirm deleting its data")
    provisions_account = action in {"install", "retry_setup"}
    if (
        provisions_account
        and (
            (
                service.account.get("mode") in {"environment_bootstrap", "api_bootstrap"}
                and service.manifest.account.needs_owner
            )
            or any(rule.needs_owner for rule in rules_for(service.manifest))
        )
        and (not operator.get("subject_id") or not operator.get("email"))
    ):
        raise ApiError(
            409,
            {
                "code": "identity_email_missing",
                "stage": "account_preflight",
                "message": "A verified Authentik email is required. Sign out, sign back in, and retry.",
                "retryable": True,
                "recommended_action": "Refresh the Authentik session and retry installation.",
            },
        )
    if action == "stop" and service.lifecycle == "always_on":
        raise ApiError(409, "always-on infrastructure cannot be stopped")
    if not (service.compose_path(ROOT) / "docker-compose.yml").is_file():
        raise ApiError(409, "service manifest is not deployable")
    control = ControlState.runtime()
    params: dict[str, str] = {}
    if action == "install" and service.stage == "optional":
        params = _install_params(service, body)
    if action in RECOVERY_ACTIONS:
        if not blocking:
            raise ApiError(409, f"{service.name} has nothing to put back.")
        if action == "keep_update" and not (note.get("kind") == "update" and note.get("applied")):
            raise ApiError(409, f"{service.name} has no interrupted update to keep.")
    elif action in MAINTENANCE_ACTIONS:
        params = _maintenance_params(service, action, body, _effective_state(service, control))
    elif action == "switch_compute":
        compute = compute_switch.info(service, ROOT)
        if not compute or compute["running"] == compute["wanted"]:
            raise ApiError(409, f"{service.name} already runs the version this computer's compute mode asks for.")
    else:
        required = "uninstall" if action in UNINSTALL_ACTIONS else action
        if required not in allowed_actions(service, _effective_state(service, control)):
            raise ApiError(409, "action is not valid for the current service state")
        if action in {"start", "restart"} and body.get("dependencies") is not None:
            params = {"dependencies": ",".join(sorted(set(body["dependencies"])))}
    try:
        job = store.create(
            kind="lifecycle",
            service_id=service.id,
            action=action,
            actor=operator["username"],
            actor_subject=subject,
            namespace="services.actions",
            request=body,
            commit_state=(
                lambda job_id: control.set_installation(
                    service.id, "uninstalling" if action in UNINSTALL_ACTIONS else "queued", job_id=job_id
                )
            )
            if control and action not in MAINTENANCE_ACTIONS
            else None,
            detail=f"Operator requested {action} for {service.name}.",
            idempotency_key=key,
            prepare=runtime.identity_for_job(operator)
            if provisions_account and operator.get("subject_id") and operator.get("email")
            else None,
            params=params,
        )
    except ValueError as exc:
        raise ApiError(409, str(exc)) from exc
    return {"ok": True, "job": job}


def _install_params(service: Service, body: dict) -> dict[str, str]:
    """The machine a new install goes to, settled now so a refusal reaches the person before anything is queued."""
    try:
        machine = machine_layout.chooser()(service.id, str(body.get("machine") or ""))
    except ValueError as exc:
        raise ApiError(409, str(exc), code="machine_not_allowed") from exc
    return {"machine": machine} if machine else {}


def _machine_refusal(service: Service) -> str:
    """Why an update or restore can't go to the machine the app runs on now (asleep, or being updated); empty when it can."""
    try:
        return versions.refusal(machine_registry.machine_of(service.id))
    except LookupError:
        return ""


def _maintenance_params(service: Service, action: str, body: dict, state: str) -> dict[str, str]:
    """Check a restore or update request before it is queued."""
    if action == "restore" and service.stage != "optional":
        raise ApiError(409, "Only apps installed from the catalog can be restored here.")
    if not app_releases.updatable(service):
        raise ApiError(409, f"{service.name} is updated by ./install.sh, not from here.")
    if state not in MAINTENANCE_STATES:
        raise ApiError(409, "Finish setting up the app first.")
    if why := _machine_refusal(service):
        raise ApiError(409, why, code="machine_not_ready")
    if action == "restore":
        # Restoring replaces the app's current data: repeat its name, as for deleting data.
        if str(body.get("confirm", "")).strip() != service.name:
            raise ApiError(400, f"type {service.name} to confirm replacing its data")
        snapshot_id = str(body.get("snapshot_id", ""))
        if not SNAPSHOT_ID.fullmatch(snapshot_id):
            raise ApiError(400, "choose a backup to restore")
        return {"snapshot_id": snapshot_id}
    # The target is the release checked in as approved, never one from the browser.
    release = _release(service)
    if not release["update_available"]:
        raise ApiError(409, f"{service.name} is already on the release Mu3Lab approves.")
    if not release["update_enabled"]:
        raise ApiError(409, str(release["blocked_reason"]))
    return {"target_version": str(release["approved_version"])}


@router.get("/{service_id}/logs", response_model=models.ServiceLogsResponse, response_model_exclude_none=True)
def service_logs(
    service_id: str, _operator: Operator, tail: int = 120, container: str = ""
) -> models.ServiceLogsResponse | JSONResponse:
    """Bounded, redacted logs for a curated Compose service."""
    service = runtime.service(service_id)
    project = project_path(service, ROOT)
    compose_path = project / "docker-compose.yml"
    if not compose_path.is_file():
        raise ApiError(409, "service manifest is not deployable")
    try:
        definition = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}
        known = set((definition.get("services") or {}).keys())
    except (OSError, yaml.YAMLError, AttributeError):
        known = set()
    if container and container not in known:
        raise ApiError(400, "unknown service container")
    rc, output = actions.compose_logs(project, lambda _line: None, tail=max(20, min(tail, 500)), container=container)
    return JSONResponse(
        models.ServiceLogsResponse.model_validate(
            {
                "ok": rc == 0,
                "service_id": service.id,
                "container": container,
                "lines": [redact(line) for line in output[-40000:].splitlines()],
            }
        ).model_dump(mode="json", exclude_none=True),
        status_code=200 if rc == 0 else 500,
    )


@router.post(
    "/{service_id}/initialization/confirm",
    response_model=models.ServiceInitializationResponse,
    response_model_exclude_none=True,
)
def confirm_service_initialization(service_id: str, operator: OperatorMutation) -> models.ServiceInitializationResponse:
    service = runtime.service(service_id)
    mode = str(service.account.get("mode", "none"))
    if mode not in MANUAL_INITIALIZATION_MODES:
        raise ApiError(409, "this application does not use manual initialization")
    control = runtime.control_state()
    installation = control.installation(service.id)
    if not installation or installation["state"] not in {"running", "stopped", "degraded"}:
        raise ApiError(409, "install the application before confirming setup")
    result = control.set_initialization(
        service.id,
        mode,
        "ready",
        job_id=str(installation.get("last_job_id", "")),
        owner_uid=str(operator.get("subject_id") or ""),
    )
    store = JobStore.runtime()
    if store:
        store.record_audit(
            actor=str(operator["username"]),
            event="service.initialization.confirmed",
            detail=f"Operator confirmed supported first-user setup for {service.id}.",
        )
    return models.ServiceInitializationResponse.model_validate({"ok": True, "initialization": result})


def _managed_keys(service: Service) -> set[str]:
    return service_config.managed_keys(service) | {
        str(field["key"]) for field in service.configuration if field.get("managed")
    }


@router.get(
    "/{service_id}/configuration", response_model=models.ServiceConfigResponse, response_model_exclude_none=True
)
def get_service_configuration(service_id: str, _operator: Member) -> models.ServiceConfigResponse:
    service = runtime.service(service_id)
    managed = _managed_keys(service)
    return models.ServiceConfigResponse.model_validate(
        {
            "ok": True,
            "service_id": service.id,
            "fields": [
                field
                for field in service_config.read(service, machine_registry.card_of(service.id))
                if str(field["key"]) not in managed
            ],
            "revision": service_config.revision(service),
        }
    )


@router.put(
    "/{service_id}/configuration", response_model=models.ServiceConfigResponse, response_model_exclude_none=True
)
async def put_service_configuration(
    payload_model: models.ConfigurationRequest, service_id: str, request: Request, operator: OperatorMutation
) -> models.ServiceConfigResponse:
    body = payload_model.model_dump()
    return models.ServiceConfigResponse.model_validate(
        await run_in_threadpool(
            _write_service_configuration, service_id, body.get("values", {}), operator, body.get("expected_revision")
        )
    )


def _write_service_configuration(
    service_id: str,
    values: dict[str, str | bool | int | None],
    operator: IdentityData,
    expected_revision: int | None = None,
) -> dict[str, object]:
    service = runtime.service(service_id)
    managed = _managed_keys(service)
    if isinstance(values, dict) and set(values).intersection(managed):
        raise ApiError(422, "managed account fields cannot be changed here")
    try:
        written = service_config.write(
            service, values, expected_revision=expected_revision, card=machine_registry.card_of(service.id)
        )
    except service_config.RevisionConflict as conflict:
        raise ApiError(
            409,
            {
                "code": "configuration_changed",
                "stage": "configuration",
                "message": str(conflict),
                "retryable": True,
                "recommended_action": "Reload the settings and make your change again.",
            },
        ) from conflict
    except service_config.ConfigurationBusy as busy:
        raise ApiError(409, str(busy)) from busy
    except (ValueError, TypeError, AttributeError, OSError) as exc:
        raise ApiError(422, str(exc)) from exc
    fields = [field for field in written if str(field["key"]) not in managed]
    store = JobStore.runtime()
    if store:
        store.record_audit(
            actor=operator["username"],
            event="service.configuration.changed",
            detail=f"Typed configuration updated for {service.id}.",
        )
    return {
        "ok": True,
        "service_id": service.id,
        "fields": fields,
        "revision": service_config.revision(service),
        "restart_required": (RuntimePaths().projects / service.id / "docker-compose.yml").is_file(),
    }


def _release(service: Service) -> dict[str, object]:
    """The release Mu3Lab approves for this app, and whether this machine can move to it."""
    if not app_releases.updatable(service):
        approved = str(service.update.get("approved_version", ""))
        release: dict[str, object] = {
            "installed_version": approved,
            "approved_version": approved,
            "update_available": False,
            "supporting_only": False,
            "files_only": False,
        }
    else:
        release = app_releases.status(service, ROOT)
    reason = ""
    if not app_releases.updatable(service):
        reason = f"{service.name} is part of Mu3Lab's foundation and is updated by ./install.sh."
    elif _effective_state(service, runtime.control_state()) not in MAINTENANCE_STATES:
        reason = f"Install {service.name} before updating it."
    elif machine_why := _machine_refusal(service):
        reason = machine_why
    elif not backup_readiness().get("available"):
        reason = "Updates need Docker to save a backup first."
    repository = str(service.update.get("repository", ""))
    found = upstream.record(service.id) if upstream.eligible(service) else {}
    notes = (
        str(found.get("release_url") or "")
        if release.get("source") == "upstream"
        else f"https://github.com/{repository}/releases/tag/{release['approved_version']}"
        if repository and release["approved_version"]
        else ""
    )
    return {
        "source": "mu3lab",
        **release,
        "repository": repository,
        "release_url": notes,
        "update_enabled": release["update_available"] and not reason,
        "blocked_reason": reason,
        # What this server last found from the app's makers (ctl/lifecycle/upstream.py).
        "upstream": (
            {
                "version": str(found.get("version") or ""),
                "state": str(found.get("state") or ""),
                "reasons": [str(item) for item in found.get("reasons") or []][:8],
                "checked_at": str(found.get("checked_at") or ""),
                "release_url": str(found.get("release_url") or ""),
            }
            if found
            else None
        ),
    }


@router.get("/{service_id}/updates", response_model=models.UpdateResponse, response_model_exclude_none=True)
def service_updates(service_id: str, _operator: Member) -> models.UpdateResponse:
    """Compare the installed release with the one Mu3Lab approves; no network needed."""
    return models.UpdateResponse.model_validate({"ok": True, **_release(runtime.service(service_id))})


@router.post("/{service_id}/updates/check", response_model=models.UpdateResponse, response_model_exclude_none=True)
def check_service_updates(service_id: str, operator: OperatorMutation) -> models.UpdateResponse:
    """Look for a newer release from the app's makers now, and screen it, instead of waiting for the daily check."""
    if not operator.get("is_admin"):
        raise ApiError(403, "Only a Mu3Lab administrator can do this.", code="admin_required")
    service = runtime.service(service_id)
    if not upstream.eligible(service):
        raise ApiError(409, f"Mu3Lab doesn't look for newer releases of {service.name} itself.")
    if app_releases.installed(service, ROOT) is None:
        raise ApiError(409, f"Install {service.name} first.")
    try:
        upstream.check(service, ROOT, lambda _line: None, force=True)
    except upstream.CheckFailed as exc:
        raise ApiError(503, f"Mu3Lab could not check for a newer release right now: {exc}") from exc
    return models.UpdateResponse.model_validate({"ok": True, **_release(service)})


@router.get("/{service_id}/backups", response_model=models.BackupsResponse, response_model_exclude_none=True)
def service_backups(service_id: str, _operator: Operator) -> models.BackupsResponse:
    """The app's local backups, newest first."""
    service = runtime.service(service_id)
    if service.stage != "optional":
        raise ApiError(409, "Only apps installed from the catalog are backed up here.")
    try:
        snapshots = list_backups(service.id)
    except BackupError as exc:
        raise ApiError(503, str(exc)) from exc
    return models.BackupsResponse.model_validate(
        {
            "ok": True,
            "service_id": service.id,
            "backups": snapshots,
            "readiness": backup_readiness(),
            "protection": backup_protection(service.id),
            **_backup_machine(service.id),
        }
    )


def _backup_machine(app_id: str) -> dict[str, str]:
    """The app's machine id and name, only when there are several machines to tell apart."""
    try:
        if len(machine_registry.all_machines()) < 2:
            return {}
        machine = machine_registry.machine_of(app_id)
    except LookupError:
        return {}
    return {"machine_id": machine.id, "machine": machine.name}


@router.post("/{service_id}/backups", response_model=models.BackupStarted, response_model_exclude_none=True)
def back_up_service(service_id: str, operator: OperatorMutation) -> models.BackupStarted:
    """Ask Kopia's backup service to back the app up now, exactly as a scheduled run does."""
    if not operator.get("is_admin"):
        raise ApiError(403, "Only a Mu3Lab administrator can do this.", code="admin_required")
    service, store = runtime.service(service_id), runtime.job_store()
    if service.stage != "optional":
        raise ApiError(409, "Only apps installed from the catalog are backed up here.")
    if not backup_service.installed():
        raise ApiError(409, "Backups are off. Install Kopia backups from Apps first.", code="backup_service_missing")
    if backup_service.holding(service.id):
        raise ApiError(409, f"{service.name} is already being backed up.")
    if not backup_service.available(service.id, ROOT):
        raise ApiError(409, f"{service.name} has no data on its machine to back up yet.")
    try:
        backup_service.trigger([service.id])
    except OSError as exc:
        raise ApiError(503, f"The backup service is not running, so nothing was backed up ({exc}).") from exc
    store.record_audit(actor=str(operator["username"]), event="backup.requested", detail=f"Back up {service.name} now.")
    return models.BackupStarted(
        ok=True, detail=f"{service.name} stops for a moment while its data is copied, then starts again."
    )


# ---------------------------------------------------------------- moving an app to another machine


def _move_plan(
    service_id: str, machine_id: str, *, measure: bool, drives: dict[str, str] | None = None
) -> placement.MovePlan:
    """The plan for moving an app, every refusal a sentence."""
    runtime.service(service_id)  # 404 for an app that isn't in the catalog
    try:
        return moves.move_plan(service_id, machine_id, measure=measure, drives=drives)
    except LookupError as exc:
        raise ApiError(404, str(exc), code="machine_not_found") from exc
    except moves.MoveFailed as exc:
        raise ApiError(409, str(exc), code="move_not_possible") from exc


@router.get("/{service_id}/move-plan", response_model=models.MovePlanResponse, response_model_exclude_none=True)
def move_plan(service_id: str, machine: str, _admin: Operator) -> models.MovePlanResponse:
    """What moving the app (and the apps that move with it) to a machine would copy, change and need."""
    plan = _move_plan(service_id, machine, measure=True)
    return models.MovePlanResponse.model_validate(
        {
            "app": plan.app_id,
            "target": plan.target,
            "group": list(plan.group),
            "blockers": list(plan.blockers),
            "warnings": list(plan.warnings),
            "data": [
                {"app": item.app_id, "kind": item.kind, "place": item.place, "label": item.label, "bytes": item.bytes}
                for item in plan.data
            ],
            "total_bytes": plan.total_bytes,
            "target_free_bytes": plan.target_free_bytes,
            "gpu_switch": plan.gpu_switch,
            "home_port_changes": list(plan.home_port_changes),
            "downtime_seconds": plan.downtime_seconds,
            "libraries": [_move_library(library) for library in plan.libraries],
        }
    )


def _move_library(library: placement.LibraryMove) -> dict[str, object]:
    return {
        "id": library.id,
        "title": library.title,
        "bytes": library.bytes,
        "machine": library.machine,
        "machine_name": machine_registry.get(library.machine).name,
        "drive_name": library.drive_name,
        "choices": [
            {
                "id": choice.id,
                "name": choice.name,
                "free_bytes": choice.free_bytes,
                "allowed": choice.allowed,
                "reason": choice.reason,
            }
            for choice in library.choices
        ],
        "default_drive": library.default,
        "default_reason": library.default_reason,
        "drive": library.drive,
    }


def _queue_machine_job(
    service_id: str, action: str, params: dict[str, str], detail: str, request: Request, operator: IdentityData
) -> models.JobResponse:
    """Queue a machine job; the machines share one lock, so a second one waits for the first."""
    try:
        job = runtime.job_store().create(
            kind="lifecycle",
            service_id=MACHINES_SERVICE_ID,
            action=action,
            actor=str(operator["username"]),
            actor_subject=runtime.mutation_subject(operator),
            namespace=f"services.{action}",
            request={"app": service_id, **params},
            idempotency_key=runtime.idempotency_key(request),
            params={"app": service_id, **params},
            detail=detail,
        )
    except JobConflict as exc:
        raise ApiError(
            409, "Mu3Lab is busy with another computer. Try again in a minute.", code="machine_busy"
        ) from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/{service_id}/move", response_model=models.JobResponse, response_model_exclude_none=True)
def move_service(
    payload: models.MoveRequest, service_id: str, request: Request, operator: OperatorMutation
) -> models.JobResponse:
    """Move the app, with its data and the apps that move with it, to another machine."""
    plan = _move_plan(service_id, payload.machine, measure=False, drives=payload.libraries)
    if plan.blockers:
        raise ApiError(409, plan.blockers[0], code="move_blocked")
    unknown = sorted(set(payload.libraries) - {library.id for library in plan.libraries})
    if unknown:
        raise ApiError(409, f"{unknown[0]} doesn't move with this app.", code="move_blocked")
    source = machine_registry.machine_of(service_id)
    name = runtime.service(service_id).name
    return _queue_machine_job(
        service_id,
        "move-app",
        {
            "apps": ",".join(plan.group),
            "source": source.id,
            "target": plan.target,
            "libraries": json.dumps(payload.libraries, sort_keys=True),
        },
        f"Moving {name} to {machine_registry.get(plan.target).name}.",
        request,
        operator,
    )


@router.post("/{service_id}/old-copy/delete", response_model=models.JobResponse, response_model_exclude_none=True)
def delete_old_copy(service_id: str, request: Request, operator: OperatorMutation) -> models.JobResponse:
    """Delete the data a move left on the app's old machine."""
    runtime.service(service_id)
    record = runtime.control_state().old_copies().get(service_id)
    if record is None:
        raise ApiError(409, "There is no old copy to delete.", code="no_old_copy")
    if runtime.control_state().app_machine(service_id) == record["machine"]:
        raise ApiError(409, "The app runs on that machine again, so its data there is not an old copy.", code="in_use")
    machine = machine_registry.get(str(record["machine"]))
    return _queue_machine_job(
        service_id,
        "delete-old-copy",
        {"machine": machine.id},
        f"Deleting the old copy of {runtime.service(service_id).name} on {machine.name}.",
        request,
        operator,
    )
