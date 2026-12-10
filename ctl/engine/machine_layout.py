"""Gather what ``ctl.machines.placement`` needs to decide where a new install may go.

The placement rules are pure functions of plain data (docs/multi-machine-plan.md, section 6); this
reads the machines, the installed apps and the library locations into that data, and answers the
install flow's two questions: which machine does an app start on, and may it go where it was asked.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from ctl.drives import libraries
from ctl.host.runtime import RuntimePaths
from ctl.machines import placement, registry
from ctl.machines import versions as machine_versions
from ctl.manifest.catalog import COMPOSE_FILE, cached
from ctl.store.control_state import ControlState


def gather(paths: RuntimePaths = RuntimePaths()) -> placement.Layout:
    """The household's machines and apps; LookupError until the home machine is recorded."""
    state = ControlState.runtime(paths)
    if state is None:
        raise LookupError("Mu3Lab isn't set up on this computer yet.")
    catalog = cached()
    machines = tuple(registry.all_machines(paths))
    home = next((machine for machine in machines if machine.is_home), None)
    if home is None:
        raise LookupError("There is no home machine.")
    if not home.lan_ip:
        # Home's own home-network address isn't recorded (it may change): read it now, as its apps do.
        from ctl.engine.service_state import home_address

        if address := home_address():
            home = replace(home, lan_ip=address.ip, lan_cidr=address.network, lan_iface=address.device)
            machines = tuple(home if machine.is_home else machine for machine in machines)
    lost = state.lost_apps()  # their machine was forgotten: they run nowhere until restored
    placements = {app: machine for app, machine in state.placements().items() if app not in lost}
    installed = frozenset(
        app.id
        for app in catalog.apps
        if app.id not in lost
        and (app.manifest.tier != "optional" or (paths.projects / app.id / COMPOSE_FILE).is_file())
    )
    return placement.Layout(
        catalog=catalog,
        machines=machines,
        installed=installed,
        placements={app_id: machine for app_id, machine in placements.items() if machine != home.id},
        # Media libraries by name (their records are keyed ``media-<name>``).
        libraries={
            library_id.removeprefix("media-"): str(record["machine"])
            for library_id, record in libraries.locations(paths).items()
            if record.get("machine") and library_id.startswith("media-")
        },
        versions={
            machine.id: machine_versions.home_version() if machine.is_home else machine.agent_version
            for machine in machines
        },
        update_failed=machine_versions.update_failed(paths),
    )


def _failed(app_id: str, paths: RuntimePaths) -> bool:
    """Whether the app's last install failed, which may be retried on another machine."""
    state = ControlState.runtime(paths)
    record = state.installation(app_id) if state else None
    return bool(record) and record.get("state") == "failed"


def machine_choices(app_id: str, layout: placement.Layout) -> list[dict[str, object]]:
    """Every machine with whether a new install of the app may go there, and why not (the install dialog's list)."""
    choices = []
    for machine in layout.machines:
        ok, reason = placement.allowed(app_id, machine.id, layout) if not machine.is_home else (True, "")
        choices.append({"id": machine.id, "name": machine.name, "allowed": ok, "reason": reason})
    return choices


def chooser(paths: RuntimePaths = RuntimePaths()) -> Callable[[str, str], str]:
    """``choose(app, picked)`` for a new install: the machine id it goes to, or ValueError with the reason.

    ``picked`` is the machine the person chose; empty means the suggestion, which is checked like a
    choice (a graphics-card machine that is asleep is refused with "wake it first"). Before any
    machine is recorded everything is on home and the answer is empty. Home needs no check: it is
    where everything ran before machines existed.
    """
    try:
        layout = gather(paths)
    except LookupError:
        return lambda _app, _picked: ""

    def choose(app_id: str, picked: str) -> str:
        try:
            target = layout.machine(picked or placement.suggest_machine(app_id, layout, selected=layout.home.id))
        except LookupError as exc:
            raise ValueError(str(exc)) from exc
        current = layout.placements.get(app_id)
        if current and current != target.id and app_id in layout.installed and not _failed(app_id, paths):
            # Its data is on that machine: installing elsewhere would start a second, empty copy.
            raise ValueError(f"This app is already installed on {layout.machine(current).name}. Move it instead.")
        if target.is_home:
            return target.id
        ok, reason = placement.allowed(app_id, target.id, layout)
        if not ok:
            raise ValueError(reason)
        return target.id

    return choose
