"""The computers Mu3Lab runs on: list them, add one, change how one is used (docs/multi-machine-plan.md, 8.6).

Joining, the list, the settings, starting over with a computer that never finished joining (try its
set-up again, or remove it), and sleeping and waking. Removing a machine that did join and making
another machine home arrive with the phases that build them.
"""

from __future__ import annotations

import dataclasses
import secrets
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ctl.alerts import checks as alert_checks
from ctl.alerts import store as alert_store
from ctl.api import machine_view, models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import IdentityData, Member, MemberMutation, Operator, OperatorMutation, trusted_proxy
from ctl.api.service_view import service_snapshot
from ctl.catalog import registry as catalog
from ctl.engine.routes import RETURN_HEADER
from ctl.engine.service_state import tailnet_dns_name, tailnet_node_id
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import restore_onto
from ctl.lifecycle.restore import RestoreFailed
from ctl.machines import (
    agent_client,
    asleep_page,
    hand_back,
    home_address,
    join,
    leaving,
    link,
    make_home,
    moves,
    power,
    registry,
    standby,
    sync,
)
from ctl.sharing import tailscale_share
from ctl.store import records
from ctl.store.control_state import FRESH_COPIES
from ctl.tasks.jobs import JobConflict

router = APIRouter(prefix="/api/v1/machines", tags=["machines"], route_class=ContractRoute)
# Caddy's error page for an app on another machine: plain HTML, so it stays out of the API contract.
asleep = APIRouter(include_in_schema=False)


@asleep.get("/machine-asleep")
def machine_asleep(request: Request, app: str = "") -> HTMLResponse:
    """What someone sees when an app on another machine doesn't answer. Needs the front door's key, no person."""
    if not trusted_proxy(request):
        raise ApiError(401, "This page is shown by Mu3Lab's own web server.", code="unauthorized")
    nonce = secrets.token_urlsafe(16)
    title, text, link = asleep_page.UNAVAILABLE, "", ""
    try:
        name = catalog.load().get(app).name
        machine = registry.machine_of(app)
    except (catalog.RegistryError, LookupError):
        machine = None
    if machine and not machine.is_home:
        host = tailnet_dns_name()
        link = asleep_page.wake_link(host, machine.id, app, request.headers.get(RETURN_HEADER, ""))
        if machine.asleep:
            title, text = f"{name} is asleep", f"{name} runs on {machine.name}, which is asleep to save power."
        else:
            title, text = f"{name} isn't available", f"{machine.name} isn't answering."
    headers = {
        "Content-Security-Policy": asleep_page.POLICY.replace("{nonce}", nonce),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    # 502, so the visitor's own app (a phone app, a TV) sees the same failure it would without this page.
    return HTMLResponse(asleep_page.render(nonce, title, text, link), status_code=502, headers=headers)


def _machine(machine_id: str) -> registry.Machine:
    try:
        return registry.get(machine_id)
    except LookupError:
        raise ApiError(404, "There is no such machine.", code="machine_not_found") from None


def _installed_on(machine_id: str, person: IdentityData) -> list[models.Service]:
    """The installed apps placed on a machine."""
    return [item for item in service_snapshot(person).services if item.installed and item.machine == machine_id]


@router.get("", response_model=models.MachinesResponse, response_model_exclude_none=True)
def machines(person: Member) -> models.MachinesResponse:
    """Every computer, home first. Members see home and the computers holding an app of theirs."""
    try:
        everyone = registry.all_machines()
        home = registry.home()
    except LookupError:
        return models.MachinesResponse(machines=[], home="")
    shown = machine_view.views(everyone, service_snapshot(person).services, is_admin=bool(person.get("is_admin")))
    return models.MachinesResponse(machines=shown, home=home.id)


@router.post("/joins", response_model=models.JoinCode, response_model_exclude_none=True)
def create_join(person: OperatorMutation) -> models.JoinCode:
    """A code, valid for 30 minutes and one computer, and the command to run on that computer."""
    try:
        return models.JoinCode.model_validate(join.create(str(person.get("username") or "admin")))
    except join.JoinRefused as exc:
        raise ApiError(exc.status, exc.message, code="join_refused") from exc


@router.get("/joins/{join_id}", response_model=models.JoinStatus, response_model_exclude_none=True)
def join_status(join_id: str, _admin: Operator) -> models.JoinStatus:
    """Whether the code is still waiting for a computer, has been used, or has expired."""
    try:
        state, machine = join.status(join_id)
    except LookupError:
        raise ApiError(404, "There is no such code.", code="join_not_found") from None
    summary = machine_view.view(machine, 0) if machine else None
    return models.JoinStatus(state=state, machine=summary)


@router.delete("/joins/{join_id}", response_model=models.JoinStatus, response_model_exclude_none=True)
def cancel_join(join_id: str, _admin: OperatorMutation) -> models.JoinStatus:
    """End a code that nobody has used."""
    try:
        join.cancel(join_id)
        state, machine = join.status(join_id)
    except LookupError:
        raise ApiError(404, "There is no such code.", code="join_not_found") from None
    return models.JoinStatus(state=state, machine=machine_view.view(machine, 0) if machine else None)


@router.post("/join", response_model=models.JoinAccepted, response_model_exclude_none=True, include_in_schema=False)
def join_machine(payload: models.JoinRequest, request: Request) -> models.JoinAccepted:
    """A new computer presents its code. Only reached through home's link control port.

    The code is what lets it in; the join key only proves the request came through that port. It is
    the port's own key, so the front door's key can't stand in for it, and the reverse.
    """
    if not link.from_join_port(request.headers.get("x-mu3lab-join-token", "")):
        raise ApiError(401, "Joining goes through the link control port on the home machine.", code="unauthorized")
    source = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else ""
    )
    try:
        answer = join.accept(payload.code, payload.model_dump(exclude={"code"}), source)
    except join.JoinRefused as exc:
        raise ApiError(exc.status, exc.message, code="join_refused") from exc
    return models.JoinAccepted.model_validate(answer)


@router.get("/make-home", response_model=models.MakeHomeStatus, response_model_exclude_none=True)
def make_home_status(_person: Member) -> models.MakeHomeStatus:
    """How the move of Mu3Lab's home is going. Every member may read it: everyone's screen follows the move."""
    return models.MakeHomeStatus.model_validate(make_home.status())


@router.post("/make-home/allow-rename", response_model=models.MakeHomeRenameResult, response_model_exclude_none=True)
def allow_rename(_admin: OperatorMutation) -> models.MakeHomeRenameResult:
    """Prove the saved Tailscale credential may rename machines (so the address can be kept without steps by hand)."""
    try:
        label = home_address.label_of(registry.home().dns_name)
        node_id = tailnet_node_id()
        if not label or not node_id:
            return models.MakeHomeRenameResult(
                allowed=False, message="Mu3Lab can't tell which machine this is in Tailscale."
            )
        tailscale_share.allow_rename(node_id, label)
    except tailscale_share.TailscaleError as exc:
        return models.MakeHomeRenameResult(allowed=False, message=str(exc))
    except LookupError:
        return models.MakeHomeRenameResult(allowed=False, message="Mu3Lab has no home machine yet.")
    return models.MakeHomeRenameResult(allowed=tailscale_share.can_rename_devices())


def _home_status(person: IdentityData) -> models.HomeStatus:
    state = runtime.control_state()
    machines = registry.all_machines()
    home = registry.home()
    names = [home.dns_name] + [m.dns_name for m in machines if not m.is_home and (m.can_stand_in or m.preferred_home)]
    epoch = state.home_epoch()
    is_admin = person.get("role") == "admin"
    return models.HomeStatus.model_validate(
        {
            "home": home.id,
            "preferred_home": next((m.id for m in machines if m.preferred_home), ""),
            "generation": epoch["generation"],
            "since": epoch["since"],
            "reason": epoch["reason"],
            "address_mode": "swap" if tailscale_share.can_rename_devices() else "own",
            "addresses": [home_address.dashboard_url(name) for name in dict.fromkeys(names) if name],
            "stand_ins": standby.status() if is_admin else [],
            "settings": {k: v for k, v in state.home_settings().items() if k != "hand_back_snoozed_until"}
            if is_admin
            else None,
            "hand_back_offer": hand_back.offer() if is_admin else "",
            "backups_on": str(records.get("machines", "backups-on").get("machine") or ""),
        }
    )


@router.get("/generation", response_model=models.HomeGeneration, include_in_schema=False)
def home_generation() -> models.HomeGeneration:
    """The home generation this machine serves, without sign-in: only this machine and its link control port
    (other machines on the tailnet) reach it, and it says nothing private (home_guard, plan 16.7)."""
    epoch = runtime.control_state().home_epoch()
    return models.HomeGeneration(generation=int(epoch["generation"]), machine_id=str(epoch["machine_id"]))


@router.get("/home", response_model=models.HomeStatus, response_model_exclude_none=True)
def home_status(person: Member) -> models.HomeStatus:
    """Which machine serves Mu3Lab's core and every address the dashboard may be at (plan 16.12)."""
    return _home_status(person)


@router.post("/hand-back/snooze", response_model=models.HomeStatus, response_model_exclude_none=True)
def snooze_hand_back(admin: OperatorMutation) -> models.HomeStatus:
    """Not now: the banner asking to move home back stays away for a day."""
    hand_back.snooze(str(admin.get("username") or "admin"))
    return _home_status(admin)


@router.patch("/home-settings", response_model=models.HomeStatus, response_model_exclude_none=True)
def change_home_settings(payload: models.HomeSettingsPatch, admin: OperatorMutation) -> models.HomeStatus:
    """Change Settings > Machines > Home and standby."""
    state = runtime.control_state()
    changes = payload.model_dump(exclude_none=True)
    usual = changes.pop("preferred_home", None)
    if usual is not None:
        try:
            state.set_preferred_home(_machine(usual).id)
        except LookupError as exc:
            raise ApiError(404, "There is no such machine.", code="machine_not_found") from exc
    if changes:
        actor = str(admin.get("username") or "admin")
        if changes.get("stand_in_start") == "auto" and state.home_settings()["copy_every"] not in FRESH_COPIES:
            changes.setdefault("copy_every", "15m")  # nobody is there to judge how old the copy is
        state.set_home_settings(actor, **changes)
        if changes.keys() & {"stand_in_start", "stand_in_after_minutes"}:
            standby.send_settings(actor)
    return _home_status(admin)


@router.get("/{machine_id}", response_model=models.MachineDetail, response_model_exclude_none=True)
def machine_detail(machine_id: str, admin: Operator) -> models.MachineDetail:
    """One computer: its settings, the apps on it and the old copies a move left on it.

    Not here yet: the last backup (Phase 9).
    """
    machine = _machine(machine_id)
    apps = _installed_on(machine.id, admin)
    state = runtime.control_state()
    old = [
        {"app": app, "bytes": int(copy.get("bytes") or 0), "moved_at": str(copy.get("moved_at") or "")}
        for app, copy in state.old_copies().items()
        if copy.get("machine") == machine.id
    ]
    if previous := moves.previous_home_copy(machine):
        old.append({"kind": "home", "app": "", **previous})
    return models.MachineDetail.model_validate(
        machine_view.view(machine, len(apps)).model_dump()
        | {
            "app_list": [{"id": app.id, "name": app.name, "state": app.display_state} for app in apps],
            "agent_version": machine.agent_version,
            "old_copies": old,
            "dns_name": machine.dns_name,
            "tailnet_ip": machine.tailnet_ip,
            "lan_ip": machine.lan_ip,
            "cannot_remove": leaving.remove_refusal(machine),
            "remove_deletes": leaving.removal_deletes(machine),
            "cannot_forget": leaving.forget_refusal(machine),
            "stand_in_job": machine_view.latest_job(machine, "stand-in-setup", "stand-in-copy", "stand-in-off"),
        }
    )


@router.get("/{machine_id}/make-home", response_model=models.MakeHomePlanResponse, response_model_exclude_none=True)
def make_home_plan(
    machine_id: str,
    _admin: Operator,
    backup: Literal["", "copy", "new"] = "",
    backup_drive: str = "",
    address: Literal["keep", "target"] = "keep",
    usual: bool = False,
) -> models.MakeHomePlanResponse:
    """What making this machine the home machine would move, leave and need, and what stops it.

    Counts the data, so it can take a while.
    """
    machine = _machine(machine_id)
    if address == "keep" and not tailscale_share.can_rename_devices():
        address = "target"  # names swap only when Mu3Lab may rename machines itself (plan 16.8)
    plan = make_home.plan(machine.id, backup=backup, backup_drive=backup_drive, address=address, usual=usual)
    return models.MakeHomePlanResponse.model_validate(dataclasses.asdict(plan))


@router.post("/{machine_id}/make-home", response_model=models.MakeHomeStatus, response_model_exclude_none=True)
def make_home_start(machine_id: str, payload: models.MakeHomeRequest, admin: OperatorMutation) -> models.MakeHomeStatus:
    """Start making this machine the home machine. The job runs as its own unit: this answers once it has started.

    The dashboard asks the person to type the machine's name first; the plan is checked again here.
    """
    machine = _machine(machine_id)
    choices = make_home.Choices(payload.address, payload.keep_name, payload.backup, payload.backup_drive, payload.usual)
    try:
        started = make_home.request(machine.id, choices, str(admin.get("username") or "admin"))
    except make_home.MakeHomeError as exc:
        raise ApiError(409 if exc.code != "invalid_name" else 422, str(exc), code=exc.code) from exc
    return models.MakeHomeStatus.model_validate(started)


def _refuse_power(machine: registry.Machine) -> None:
    """Why this machine can't be set to sleep, as a sentence; returns when it can."""
    if machine.is_home:
        raise ApiError(409, "The home machine has to stay on, so it can't sleep.", code="home_stays_on")
    if machine.facts.wol != "enabled":
        raise ApiError(
            409, f"{machine.name} can't be woken over the network, so it can only be always on.", code="no_wake_on_lan"
        )
    home_network = power.home_network(registry.home())
    if not machine.lan_cidr or machine.lan_cidr != home_network:
        raise ApiError(
            409,
            f"{machine.name} isn't on the same home network as the home machine, so it can't be woken. It can only be always on.",
            code="different_network",
        )


@router.patch("/{machine_id}", response_model=models.MachineView, response_model_exclude_none=True)
def change_machine(machine_id: str, payload: models.MachinePatch, admin: OperatorMutation) -> models.MachineView:
    """Rename a machine, change its icon, or set how it uses power."""
    machine = _machine(machine_id)
    changes = payload.model_dump(exclude_none=True)
    if changes.get("power") == "sleeps":
        _refuse_power(machine)
    if changes:
        try:
            runtime.control_state().set_machine(machine.id, **changes)
        except ValueError as exc:
            raise ApiError(422, str(exc), code="invalid_machine") from exc
    return machine_view.view(_machine(machine_id), len(_installed_on(machine_id, admin)))


def _queue_for_joining(machine_id: str, action: str, admin: IdentityData, refusal: str) -> models.JobResponse:
    """Queue a worker job for a computer still being added; every refusal is a sentence."""
    machine = _machine(machine_id)
    if machine.state != "joining":
        raise ApiError(409, refusal.format(name=machine.name), code="not_joining")
    verb = "Setting up" if action == "setup" else "Removing"
    return _queue(machine, action, admin, f"{verb} {machine.name}.")


def _queue(machine: registry.Machine, action: str, admin: IdentityData, detail: str) -> models.JobResponse:
    if join.machine_job_active():
        raise ApiError(409, "Mu3Lab is busy with another computer. Try again in a minute.", code="machine_busy")
    try:
        job = join.queue(runtime.job_store(), action, machine.id, str(admin.get("username") or "admin"), detail)
    except JobConflict as exc:
        raise ApiError(
            409, "Mu3Lab is busy with another computer. Try again in a minute.", code="machine_busy"
        ) from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/{machine_id}/stand-in", response_model=models.JobResponse, response_model_exclude_none=True)
def stand_in(machine_id: str, payload: models.StandInRequest, admin: OperatorMutation) -> models.JobResponse:
    """Set a machine up to stand in for the home machine (with the takeover passphrase), or switch that off."""
    machine = _machine(machine_id)
    if machine.is_home:
        raise ApiError(409, f"{machine.name} is the home machine.", code="is_home")
    if not payload.enabled:
        return _queue(machine, "stand-in-off", admin, f"{machine.name} stops standing in.")
    try:
        standby.save_passphrase(payload.passphrase or "")
    except ValueError as exc:
        raise ApiError(422, str(exc), code="weak_passphrase") from exc
    if machine.state != "on":
        raise ApiError(409, f"{machine.name} isn't on. Wake it first.", code="machine_not_on")
    return _queue(machine, "stand-in-setup", admin, f"Setting {machine.name} up to stand in.")


@router.post("/{machine_id}/stand-in/refresh", response_model=models.JobResponse, response_model_exclude_none=True)
def refresh_stand_in(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Copy the core to a machine that stands in, now (it must be on: nothing wakes it for this)."""
    machine = _machine(machine_id)
    if not machine.can_stand_in:
        raise ApiError(409, f"{machine.name} isn't set up to stand in.", code="not_stand_in")
    if machine.state != "on":
        raise ApiError(409, f"{machine.name} isn't on. Its copy is refreshed once it is.", code="machine_not_on")
    return _queue(machine, "stand-in-copy", admin, f"Copying the core to {machine.name}.")


@router.post("/{machine_id}/sync-answers", response_model=models.JobResponse, response_model_exclude_none=True)
def answer_sync(machine_id: str, payload: models.SyncAnswers, admin: OperatorMutation) -> models.JobResponse:
    """Say whose vault password to keep for each person asked about, and combine the two machines with that."""
    machine = _machine(machine_id)
    if machine.state != "on":
        raise ApiError(409, f"{machine.name} isn't on. Answer once it is.", code="machine_not_on")
    try:
        sync.answer(machine.id, dict(payload.answers))
    except ValueError as exc:
        raise ApiError(409, "That question was answered already, or has changed.", code="sync_not_asked") from exc
    return _queue(machine, "stand-in-copy", admin, f"Combining {machine.name}'s changes with this computer's.")


@router.post("/{machine_id}/wake-switch", response_model=models.MachineView, response_model_exclude_none=True)
def wake_switch(machine_id: str, payload: models.WakeSwitch, admin: OperatorMutation) -> models.MachineView:
    """Switch waking by cable or Wi-Fi on or off on a machine (plan 16.9); greyed in the dashboard when it can't."""
    import json as _json

    from ctl.machines.agent import Agent, BadRequest

    machine = _machine(machine_id)
    try:
        if machine.is_home:
            state = Agent(RuntimePaths()).set_wake(payload.kind, payload.on)
        else:
            if machine.state != "on":
                raise ApiError(409, f"{machine.name} isn't on.", code="machine_not_on")
            state = agent_client.AgentClient(machine).set_wake(payload.kind, payload.on)
    except BadRequest as exc:
        raise ApiError(409, str(exc), code="wake_switch_refused") from exc
    except agent_client.MachineUnreachable as exc:
        raise ApiError(409, str(exc), code="machine_unreachable") from exc
    facts = _json.loads(machine.facts_json or "{}") if machine.facts_json else {}
    known = {key: state[key] for key in ("wol", "wowlan", "wake_switch") if key in state}
    runtime.control_state().set_machine(
        machine.id, facts_json=_json.dumps((facts if isinstance(facts, dict) else {}) | known, sort_keys=True)
    )
    updated = registry.get(machine.id)
    return machine_view.view(updated, len(_installed_on(updated.id, admin)))


@router.post("/{machine_id}/mu3lab", response_model=models.JobResponse, response_model_exclude_none=True)
def run_mu3lab(machine_id: str, payload: models.Mu3LabRunning, admin: OperatorMutation) -> models.JobResponse:
    """Start Mu3Lab again on a machine Turn off stopped it on, or stop it there (the computer stays on)."""
    machine = _machine(machine_id)
    if machine.is_home:
        raise ApiError(409, "Use Turn off for the home machine.", code="is_home")
    if machine.state != "on":
        raise ApiError(409, f"{machine.name} isn't on.", code="machine_not_on")
    action, words = ("start-mu3lab", "Starting") if payload.running else ("stop-mu3lab", "Stopping")
    return _queue(machine, action, admin, f"{words} Mu3Lab on {machine.name}.")


@router.post("/{machine_id}/retry-setup", response_model=models.JobResponse, response_model_exclude_none=True)
def retry_setup(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Try finishing a computer's set-up again, after it stopped part-way."""
    return _queue_for_joining(machine_id, "setup", admin, "{name} has already been set up.")


@router.delete("/{machine_id}", response_model=models.JobResponse, response_model_exclude_none=True)
def remove_machine(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Remove a computer: one still being added is undone; a joined one must be on and hold no apps.

    The dashboard says "To remove Mu3Lab from the computer itself, run ./uninstall.sh there."
    """
    machine = _machine(machine_id)
    if machine.state == "joining":
        return _queue(machine, "remove", admin, f"Removing {machine.name}.")
    if why := leaving.remove_refusal(machine):
        raise ApiError(409, why, code="cannot_remove")
    return _queue(machine, "remove", admin, f"Removing {machine.name}.")


@router.post("/{machine_id}/previous-home/delete", response_model=models.JobResponse, response_model_exclude_none=True)
def delete_previous_home(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Delete the old settings Make home kept on this machine (it was the home machine before)."""
    machine = _machine(machine_id)
    if not registry.previous_home_record(machine.id):
        raise ApiError(409, "There is no old copy to delete.", code="no_old_copy")
    return _queue(machine, "delete-previous-home", admin, f"Deleting Mu3Lab's old settings on {machine.name}.")


@router.post("/{machine_id}/forget", response_model=models.JobResponse, response_model_exclude_none=True)
def forget_machine(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Forget a computer that isn't answering and is gone for good. Never contacts it; its apps become lost."""
    machine = _machine(machine_id)
    if why := leaving.forget_refusal(machine):
        raise ApiError(409, why, code="cannot_forget")
    return _queue(machine, "forget", admin, f"Forgetting {machine.name}.")


def _lost_app(app_id: str):
    """The service of an app that is waiting to be restored onto a machine; 404 or 409 with a sentence otherwise."""
    service = runtime.service(app_id)
    if not restore_onto.is_lost(service.id):
        raise ApiError(409, f"{service.name} isn't waiting to be restored onto a machine.", code="not_lost")
    return service


@router.get("/lost-apps/{app_id}", response_model=models.LostAppPlan, response_model_exclude_none=True)
def lost_app(app_id: str, _admin: Operator) -> models.LostAppPlan:
    """Where an app whose machine was removed or forgotten can be restored, and from which backup."""
    service = _lost_app(app_id)
    try:
        newest = restore_onto.newest_backup(service.id, lambda _line: None)
    except RestoreFailed as exc:
        raise ApiError(503, str(exc), code="backups_unavailable") from exc
    return models.LostAppPlan.model_validate(
        {
            "app": service.id,
            "name": service.name,
            "machines": restore_onto.choices(service.id),
            "backup": {key: newest[key] for key in ("id", "time", "version", "size")} if newest else None,
        }
    )


@router.post("/lost-apps/{app_id}/restore", response_model=models.JobResponse, response_model_exclude_none=True)
def restore_lost_app(app_id: str, payload: models.LostAppRestoreRequest, admin: OperatorMutation) -> models.JobResponse:
    """Restore a lost app's newest backup onto a machine that is on; the new placement is recorded by the job."""
    service = _lost_app(app_id)
    if why := restore_onto.refusal(service.id, payload.machine):
        raise ApiError(409, why, code="machine_not_allowed")
    try:
        newest = restore_onto.newest_backup(service.id, lambda _line: None)
    except RestoreFailed as exc:
        raise ApiError(503, str(exc), code="backups_unavailable") from exc
    if newest is None:
        raise ApiError(409, f"{service.name} has no complete backup to restore.", code="no_backup")
    try:
        job = runtime.job_store().create(
            kind="lifecycle",
            service_id=service.id,
            action="restore",
            actor=str(admin.get("username") or "admin"),
            namespace="services.actions",
            detail=f"Restoring {service.name} onto another machine.",
            params={"snapshot_id": str(newest["id"]), "machine": payload.machine},
        )
    except (JobConflict, ValueError) as exc:
        raise ApiError(409, str(exc), code="busy") from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/lost-apps/{app_id}/remove", response_model=models.JobResponse, response_model_exclude_none=True)
def remove_lost_app(app_id: str, payload: models.LostAppRemoveRequest, admin: OperatorMutation) -> models.JobResponse:
    """Forget a lost app instead of restoring it: its records go, its backups stay in the repository."""
    service = _lost_app(app_id)
    if payload.confirm.strip().casefold() != service.name.casefold():
        raise ApiError(400, f"type {service.name} to confirm removing it")
    try:
        job = runtime.job_store().create(
            kind="lifecycle",
            service_id=service.id,
            action="remove_lost",
            actor=str(admin.get("username") or "admin"),
            namespace="services.actions",
            detail=f"Removing {service.name}; its backups are kept.",
        )
    except (JobConflict, ValueError) as exc:
        raise ApiError(409, str(exc), code="busy") from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.get("/{machine_id}/system", response_model=models.SystemResponse, response_model_exclude_none=True)
def machine_system(machine_id: str, person: Member) -> models.SystemResponse:
    """How a machine is doing. Home's is the live observation, another machine's the last report stored."""
    from ctl.api.routes import system

    machine = _machine(machine_id)
    if machine.is_home:
        return system.system(person)
    report = records.get("status", f"system:{machine.id}")
    if not report:
        raise ApiError(404, f"{machine.name} hasn't reported yet.", code="no_report")
    return models.SystemResponse.model_validate(
        {"backup": {}, "tailnet_dns_name": machine.dns_name} | report | {"drive_warning": alert_store.drive_warning()}
    )


def _refuse_wake(machine: registry.Machine) -> None:
    if machine.is_home:
        raise ApiError(409, "The home machine is always on.", code="home_stays_on")
    if machine.state == "on":
        raise ApiError(409, f"{machine.name} is already on.", code="already_on")


@router.post("/{machine_id}/wake", response_model=models.JobResponse, response_model_exclude_none=True)
def wake_machine(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Wake a sleeping computer (Wake-on-LAN from home); the job's result says how long it took, or why it didn't."""
    machine = _machine(machine_id)
    _refuse_wake(machine)
    return _queue(machine, "wake", admin, f"Waking {machine.name}.")


@router.post("/{machine_id}/wake-requests", response_model=models.WakeRequestResult, response_model_exclude_none=True)
def ask_to_wake(machine_id: str, payload: models.WakeRequest, person: MemberMutation) -> models.WakeRequestResult:
    """A member asks the administrators to wake a computer (for an app, when that is why)."""
    machine_view.require_visible(machine_id, person)
    machine = _machine(machine_id)
    _refuse_wake(machine)
    uid = str(person["subject_id"])
    app = next((item for item in service_snapshot(person).services if item.id == payload.app), None)
    asked = runtime.control_state().ask_to_wake(machine.id, uid, app.id if app else "", registry.now())
    if asked:
        name = str(person.get("display_name") or person.get("username") or "Someone")
        alert_checks.wake_requested(machine.id, machine.name, uid, name, app.id if app else "", app.name if app else "")
    return models.WakeRequestResult(asked=asked, already=not asked)


def _refuse_sleep(machine: registry.Machine) -> None:
    """Why this machine can't be put to sleep now, as a sentence; returns when it can."""
    _refuse_power(machine)  # one that can't be woken again must never be put to sleep
    if machine.state != "on":
        raise ApiError(409, f"{machine.name} isn't on.", code="not_on")
    if power.jobs_busy(machine, runtime.job_store(), runtime.control_state()):
        raise ApiError(409, f"{machine.name} is busy with a job, so it can't sleep now.", code="machine_busy")


@router.post("/{machine_id}/sleep", response_model=models.JobResponse, response_model_exclude_none=True)
def sleep_machine(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Put a computer to sleep now. Refused while a job runs there."""
    machine = _machine(machine_id)
    _refuse_sleep(machine)
    return _queue(machine, "sleep", admin, f"Putting {machine.name} to sleep.")


@router.post("/{machine_id}/test-wake", response_model=models.JobResponse, response_model_exclude_none=True)
def test_wake(machine_id: str, admin: OperatorMutation) -> models.JobResponse:
    """Put a computer to sleep and wake it again, to prove it can be woken."""
    machine = _machine(machine_id)
    _refuse_sleep(machine)
    return _queue(machine, "test-wake", admin, f"Testing sleep and wake on {machine.name}.")


@router.post("/{machine_id}/keep-awake", response_model=models.KeepAwakeResult, response_model_exclude_none=True)
def keep_awake(machine_id: str, payload: models.KeepAwakeRequest, admin: OperatorMutation) -> models.KeepAwakeResult:
    """Stop a computer sleeping until a time, with no end ("always"), or no longer (null)."""
    machine = _machine(machine_id)
    until = payload.until
    if until not in {None, power.ALWAYS}:
        try:
            moment = datetime.fromisoformat(str(until))
        except ValueError:
            raise ApiError(422, "That isn't a time.", code="invalid_time") from None
        moment = moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        if moment <= datetime.now(UTC):
            raise ApiError(422, "Pick a time that hasn't passed yet.", code="invalid_time")
        until = moment.astimezone(UTC).isoformat(timespec="seconds")
    runtime.control_state().set_machine(machine.id, keep_awake_until=until)
    return models.KeepAwakeResult(until=until)
