"""Which machine each app runs on, and the machines a person may switch to (docs/multi-machine-plan.md §7.5)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from ctl.api import models, runtime
from ctl.api.errors import ApiError
from ctl.api.security import IdentityData
from ctl.machines import SERVICE_ID, registry, turn_off, versions
from ctl.machines.registry import Machine
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import job_params


@dataclass(frozen=True)
class Placements:
    """Every machine and where each app runs, read once for a whole app list."""

    home: Machine
    machines: dict[str, Machine]
    placed: dict[str, str]  # app id -> machine id; an app not listed runs on home
    old_copies: dict[str, dict[str, Any]] = field(default_factory=dict)  # app id -> what its last move left behind

    def machine_of(self, app_id: str) -> Machine:
        machine_id = self.placed.get(app_id)
        return self.machines[machine_id] if machine_id else self.home

    def old_copy_of(self, app_id: str) -> dict[str, object] | None:
        """What the app's last move left on its old machine (it still holds it), for the app page."""
        record = self.old_copies.get(app_id)
        machine = self.machines.get(str(record["machine"])) if record else None
        if record is None or machine is None:
            return None
        return {
            "machine": machine.id,
            "machine_name": machine.name,
            "bytes": int(record.get("bytes") or 0),
            "moved_at": str(record.get("moved_at") or ""),
        }


def placements(control_state: ControlState | None) -> Placements | None:
    """Where every app runs; None with no state database or before the home machine is recorded.

    Until then apps carry no machine, exactly as before Mu3Lab knew about machines.
    """
    if control_state is None:
        return None
    machines = registry.all_machines(include_forgotten=True)  # a lost app still names where it ran
    home = next((machine for machine in machines if machine.is_home), None)
    if home is None:
        return None
    return Placements(
        home, {machine.id: machine for machine in machines}, control_state.placements(), control_state.old_copies()
    )


def for_person(person: IdentityData, services: Sequence[models.Service]) -> list[models.MachineSummary]:
    """The machines this person may switch to, from the app list they were given.

    With no state database there are no machines yet.
    """
    try:
        machines = registry.all_machines()
    except LookupError:
        return []
    return summaries(machines, services, is_admin=bool(person.get("is_admin")))


def require_visible(machine_id: str, person: IdentityData) -> None:
    """404 with a sentence unless this person may use that machine (empty is home: always allowed)."""
    from ctl.api.service_view import service_snapshot

    if not machine_id:
        return
    is_admin = bool(person.get("is_admin"))
    shown = for_person(person, [] if is_admin else service_snapshot(person).services)
    if machine_id not in {machine.id for machine in shown}:
        raise ApiError(404, "There is no such machine.", code="machine_not_found")


def summaries(
    machines: Sequence[Machine], services: Sequence[models.Service], *, is_admin: bool
) -> list[models.MachineSummary]:
    """Administrators get every machine. Members get home and each machine holding an app of theirs.

    ``services`` is the person's own app list, so a member's machines follow whatever that list lets
    them see. An app counts while it is installed, as the dashboard counts it (``installed``).
    """
    apps = Counter(service.machine for service in services if service.installed)
    return [
        _summary(machine, apps[machine.id]) for machine in machines if is_admin or machine.is_home or apps[machine.id]
    ]


def _summary(machine: Machine, apps: int) -> models.MachineSummary:
    return models.MachineSummary.model_validate(
        {
            "id": machine.id,
            "name": machine.name,
            "icon": machine.icon,
            "role": machine.role,
            "power": machine.power,
            "state": machine.state,
            "state_since": machine.state_since,
            "apps": apps,
            "is_home": machine.is_home,
            "wake_seconds": machine.last_wake_seconds,
            "preferred_home": machine.preferred_home,
        }
    )


def views(
    machines: Sequence[Machine], services: Sequence[models.Service], *, is_admin: bool
) -> list[models.MachineView]:
    """The machines ``summaries`` lists, with their hardware and power settings."""
    apps = Counter(service.machine for service in services if service.installed)
    return [view(machine, apps[machine.id]) for machine in machines if is_admin or machine.is_home or apps[machine.id]]


def _setup_job(machine: Machine) -> dict[str, str] | None:
    """The latest set-up or removal job of a machine still joining, with its failure sentence."""
    if machine.state != "joining":
        return None
    try:
        store = runtime.job_store()
    except ApiError:
        return None
    for job in store.jobs_for_service(SERVICE_ID, limit=100):
        if job.get("action") in {"setup", "remove"} and job_params(job).get("machine") == machine.id:
            return {
                "job_id": str(job["id"]),
                "action": str(job["action"]),
                "state": str(job["state"]),
                "detail": str(job.get("detail") or ""),
            }
    return None


def view(machine: Machine, apps: int) -> models.MachineView:
    """One machine with its hardware and power settings; ``apps`` counts its installed apps."""
    summary = _summary(machine, apps).model_dump()
    facts = asdict(machine.facts)
    facts["drives"] = list(facts["drives"])
    return models.MachineView.model_validate(
        summary
        | {
            "facts": facts,
            "idle_minutes": machine.idle_minutes,
            "wake_for_backups": machine.wake_for_backups,
            "keep_awake_until": machine.keep_awake_until,
            "last_seen": machine.last_seen,
            "lan_cidr": machine.lan_cidr,
            "setup": _setup_job(machine),
            "version": versions.home_version() if machine.is_home else machine.agent_version,
            "up_to_date": not versions.behind(machine),
            "can_stand_in": machine.can_stand_in,
            "standby_copy_at": machine.standby_copy_at,
            "mu3lab_stopped": turn_off.stopped_on(machine.id),
        }
    )
