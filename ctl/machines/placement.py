"""Which machine an app may run on, and what moving it there would take (docs/multi-machine-plan.md §6).

Install, move and "Make this the home machine" all ask these questions, so the answers live here
as pure functions: the caller gathers what they need (the catalog, the machine records, sizes,
running jobs) into plain values, and nothing here reads the state database or Docker. That keeps
every rule testable with plain data, and the sentences are shown to the administrator as written.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

from ctl.machines.registry import GPU_KINDS, Machine
from ctl.manifest.catalog import COMPOSE_FILE, App, Catalog, shared_services

# Room left free on the target beyond the data itself, as a library move keeps (ctl.drives.libraries).
HEADROOM = 2 * 1024**3
# What a machine in each state other than "on" says when something wants to move onto it.
_NOT_ON = {
    "asleep": "{machine} is asleep. Wake it first.",
    "going_to_sleep": "{machine} is asleep. Wake it first.",
    "waking": "{machine} is waking up. Try again in a moment.",
    "offline": "{machine} isn't answering.",
    "joining": "{machine} is still joining. Finish adding it first.",
    "updating": "{machine} is updating. Try again when it finishes.",
    "leaving": "{machine} is being removed.",
}
_GRAPHICS = {"nvidia": "NVIDIA", "amd": "AMD"}


@dataclass(frozen=True)
class Layout:
    """What the rules know about the household's machines and the apps on them, gathered by the caller."""

    catalog: Catalog
    machines: tuple[Machine, ...]
    installed: frozenset[str]
    # Installed apps that run on another machine than home: app id -> machine id.
    placements: Mapping[str, str]
    # Media libraries (``manifest.media``) kept on another machine than home: name -> machine id.
    libraries: Mapping[str, str]
    # Each machine's Mu3Lab version, by machine id.
    versions: Mapping[str, str]

    @property
    def home(self) -> Machine:
        home = next((machine for machine in self.machines if machine.is_home), None)
        if home is None:
            raise LookupError("There is no home machine.")
        return home

    def machine(self, machine_id: str) -> Machine:
        """One machine by id; LookupError when there is no such machine."""
        found = next((machine for machine in self.machines if machine.id == machine_id), None)
        if found is None:
            raise LookupError(f"There is no machine {machine_id!r}.")
        return found

    def where(self, app_id: str) -> Machine:
        """The machine an installed app runs on."""
        return self.machine(self.placements.get(app_id, self.home.id))


@dataclass(frozen=True)
class DataItem:
    """One folder or named volume that moves with an app, with the bytes it holds."""

    app_id: str
    kind: Literal["folder", "volume"]
    place: str  # the folder's absolute path, or the volume's name
    label: str  # a plain-English name for the move dialog
    bytes: int


# What the downtime estimate counts: stopping and starting, and the byte-for-byte check, which reads
# both copies at about this speed while the apps are stopped.
_STOP_START_SECONDS = 60
_CHECK_BYTES_PER_SECOND = 300 * 1000**2


@dataclass(frozen=True)
class MovePlan:
    """What moving an app (and its group) to another machine would do, before anyone confirms it."""

    app_id: str
    target: str
    group: tuple[str, ...]  # the app plus its installed group, dependency order
    blockers: tuple[str, ...]  # sentences; non-empty = the Move button stays disabled
    warnings: tuple[str, ...]  # sentences shown before confirming
    data: tuple[DataItem, ...]  # each folder / named volume that moves, with its bytes
    total_bytes: int
    target_free_bytes: int  # 0 while the target isn't on, so its free space can't be asked
    gpu_switch: str  # "" | "cpu" (target has no matching GPU; install the CPU build)
    home_port_changes: tuple[str, ...]  # "Jellyfin: http://192.168.1.20:8096 → http://192.168.1.50:8096"
    downtime_seconds: int  # estimate: stop, the last copy and its check, start


def group_of(app_id: str, catalog: Catalog) -> tuple[str, ...]:
    """The app and every app that runs on the same machine, each after the apps it depends on.

    A move stops and starts them in this order, so an app never starts before what it needs.
    """
    members = catalog.group(app_id)
    ordered: list[str] = []
    seen: set[str] = set()

    def visit(current: str) -> None:
        if current in seen:
            return
        seen.add(current)
        # Through apps outside the group too: a member may need another member only indirectly.
        for dependency in catalog.get(current).manifest.depends_on:
            visit(dependency)
        if current in members:
            ordered.append(current)

    for member in sorted(members):
        visit(member)
    return tuple(ordered)


def allowed(app_id: str, machine_id: str, layout: Layout) -> tuple[bool, str]:
    """Whether a new install of the app may go to the machine, and the first reason why not.

    The install dialog's machine list asks this for every machine, so it leaves out the free-space
    and busy checks, which need measurements and jobs the list doesn't gather.
    """
    target = layout.machine(machine_id)
    blockers = [
        *_stays_home((app_id,), target, layout),
        *_group_elsewhere(app_id, target, layout),
        *_not_on(target),
        *_libraries_elsewhere((app_id,), target, layout),
        *_unlinkable((app_id,), target, layout),
        *_out_of_date(target, layout),
    ]
    return not blockers, blockers[0] if blockers else ""


def suggest_machine(app_id: str, layout: Layout, *, selected: str) -> str:
    """The machine a new install starts on, given the machine picked in the switcher.

    An app still placed on a machine goes back to it.

    An app with a GPU build goes where a matching graphics card is (the one with the most graphics
    memory), even when that machine is asleep: the install dialog then says to wake it, which beats
    quietly running the app on the processor.
    """
    app = layout.catalog.get(app_id)
    if app.manifest.home_only:
        return layout.home.id
    if app_id in layout.placements:
        # Placed but not installed: its install failed, or it was removed with its data kept. That
        # machine holds what a retry or a reinstall picks up, so it goes back there.
        return layout.placements[app_id]
    partner = _installed_partner(app_id, layout)
    if partner is not None:
        return layout.where(partner).id
    builds = _gpu_builds(app)
    graphics = [machine for machine in layout.machines if machine.facts.gpu_kind in builds]
    if graphics:
        return max(graphics, key=lambda machine: machine.facts.gpu_memory_bytes).id
    if allowed(app_id, selected, layout)[0]:
        return selected
    return layout.home.id


def plan_move(
    app_id: str,
    target_id: str,
    layout: Layout,
    *,
    sizes: Mapping[str, int],
    free_bytes: int | None,
    busy: Mapping[str, str],
    builds: Mapping[str, str],
    items: Mapping[str, tuple[DataItem, ...]] | None = None,
    old_copies: Mapping[str, str] | None = None,
    libraries_moved: Mapping[str, tuple[str, ...]] | None = None,
) -> MovePlan:
    """What moving the app to ``target_id`` would do, and what stops it.

    ``sizes`` is each app's data in bytes and ``free_bytes`` the target's free space (None while it
    can't be asked, because the target isn't on). ``busy`` names the job running for an app
    ("Updating"), and ``builds`` the build an app runs now (``cpu``, ``nvidia``, ``amd``; missing
    means ``cpu``). ``items`` are each app's folders and volumes, ``old_copies`` the machine each
    app still holds an old copy on, and ``libraries_moved`` the titles of an app's own libraries
    that live somewhere other than their default place.
    """
    target = layout.machine(target_id)
    group = tuple(
        member for member in group_of(app_id, layout.catalog) if member == app_id or member in layout.installed
    )
    total = sum(sizes.get(member, 0) for member in group)
    to_cpu = [member for member in group if _loses_graphics(layout.catalog.get(member), target, builds)]
    port_changes = tuple(_home_port_changes(group, target, layout))
    blockers = [
        *_already_there(app_id, target, layout),
        *_stays_home(group, target, layout),
        *_not_on(target),
        *(_not_on(layout.where(app_id)) if layout.where(app_id).id != target.id else []),
        *_too_full(total, free_bytes, target),
        *_old_copies(group, old_copies or {}, target, layout),
        *_own_libraries(group, libraries_moved or {}, layout),
        *_libraries_elsewhere(group, target, layout),
        *_unlinkable(group, target, layout),
        *_busy(group, busy, layout),
        *_out_of_date(target, layout),
    ]
    warnings = [
        *_moves_with(app_id, group, layout),
        *(note for member in group if (note := layout.catalog.get(member).manifest.placement.move_note)),
        *port_changes,
        *(_cpu_instead(layout.catalog.get(member), target, builds) for member in to_cpu),
        *_reused_copies(group, old_copies or {}, target, layout),
        f"Nothing on {layout.where(app_id).name} is deleted. The old copy stays until you delete it.",
    ]
    return MovePlan(
        app_id=app_id,
        target=target.id,
        group=group,
        blockers=tuple(blockers),
        warnings=tuple(warnings),
        data=tuple(item for member in group for item in (items or {}).get(member, ())),
        total_bytes=total,
        target_free_bytes=free_bytes or 0,
        gpu_switch="cpu" if to_cpu else "",
        home_port_changes=port_changes,
        downtime_seconds=_STOP_START_SECONDS * len(group) + total // _CHECK_BYTES_PER_SECOND,
    )


# ---------------------------------------------------------------- blockers


def _name(app_id: str, layout: Layout) -> str:
    return layout.catalog.get(app_id).manifest.name


def _already_there(app_id: str, target: Machine, layout: Layout) -> list[str]:
    return [f"{_name(app_id, layout)} already runs on {target.name}."] if layout.where(app_id).id == target.id else []


def _installed_partner(app_id: str, layout: Layout) -> str | None:
    """An installed app of its placement group, whose machine a new install of it must share."""
    return next(
        (member for member in sorted(layout.catalog.group(app_id) - {app_id}) if member in layout.installed), None
    )


def _group_elsewhere(app_id: str, target: Machine, layout: Layout) -> list[str]:
    """A new install joins its group's machine: they share a private network or files."""
    partner = _installed_partner(app_id, layout)
    if partner is None or layout.where(partner).id == target.id:
        return []
    where = layout.where(partner).name
    return [f"{_name(app_id, layout)} runs on the same machine as {_name(partner, layout)}, which is on {where}."]


def _stays_home(app_ids: tuple[str, ...], target: Machine, layout: Layout) -> list[str]:
    if target.is_home:
        return []
    return [
        f"{_name(app_id, layout)} stays on the home machine: everything else relies on it."
        for app_id in app_ids
        if layout.catalog.get(app_id).manifest.home_only
    ]


def _not_on(target: Machine) -> list[str]:
    return [] if target.state == "on" else [_NOT_ON[target.state].format(machine=target.name)]


def _too_full(total: int, free: int | None, target: Machine) -> list[str]:
    need = total + HEADROOM
    return (
        [f"{target.name} has {_size(free)} free; this needs {_size(need)}."] if free is not None and need > free else []
    )


def _old_copies(group: tuple[str, ...], old_copies: Mapping[str, str], target: Machine, layout: Layout) -> list[str]:
    """A move records where the old copy is; a move to a third machine would lose track of it.

    Moving back to the machine that holds the old copy is fine: the copy brings it up to date and it
    is the app's data again (owner, 2026-12-03).
    """
    return [
        f"{_name(app_id, layout)} still has an old copy on {layout.machine(old_copies[app_id]).name}. "
        "Delete it before moving somewhere else."
        for app_id in group
        if app_id in old_copies and old_copies[app_id] != target.id
    ]


def _reused_copies(group: tuple[str, ...], old_copies: Mapping[str, str], target: Machine, layout: Layout) -> list[str]:
    return [
        f"The old copy of {_name(app_id, layout)} on {target.name} is brought up to date and used again, so "
        "moving back is quick."
        for app_id in group
        if old_copies.get(app_id) == target.id
    ]


def _own_libraries(group: tuple[str, ...], moved: Mapping[str, tuple[str, ...]], layout: Layout) -> list[str]:
    """An app's own library that lives on another drive isn't part of its data folder, so it can't travel with it."""
    return [
        f"Move {title} back to the main drive first (Settings → Storage)."
        for app_id in group
        for title in moved.get(app_id, ())
    ]


def _libraries_elsewhere(app_ids: tuple[str, ...], target: Machine, layout: Layout) -> list[str]:
    """Media libraries are shared by several apps, so they don't follow one app's move."""
    titles = {
        folder.title: None
        for app_id in app_ids
        for folder in layout.catalog.get(app_id).manifest.media
        if layout.libraries.get(folder.name, layout.home.id) != target.id
    }
    return [
        f"Move the {title} library to {target.name} first (Settings → Storage on {target.name})." for title in titles
    ]


def _unpublished(app_id: str, layout: Layout) -> bool:
    """Whether an app has a service on a shared Docker network that publishes no port on 127.0.0.1.

    machine-link (docs/multi-machine-plan.md 9.1) carries another machine's calls to an app's
    published ports only, so such a service can't be reached from another machine.
    """
    compose = layout.catalog.get(app_id).folder / COMPOSE_FILE
    return compose.is_file() and any(not service.published for service in shared_services(compose))


def _unlinkable(members: tuple[str, ...], target: Machine, layout: Layout) -> list[str]:
    """Apps that call each other by Docker name can't be split when the called one has an unpublished service.

    ``members`` are the apps that would run on ``target``; an installed app elsewhere that calls one of
    them (``depends_on``), or that one of them calls, must stay on the same machine. Apps that stay on
    the home machine are left out: others reach them through its private name, which is not a Docker name.
    """
    blockers: list[str] = []
    for member in members:
        for other in sorted(layout.installed - set(members)):
            if layout.where(other).id == target.id:
                continue
            pairs = []
            if member in layout.catalog.get(other).manifest.depends_on:
                pairs.append((member, other))
            if other in layout.catalog.get(member).manifest.depends_on:
                pairs.append((other, member))
            blockers.extend(
                f"{_name(callee, layout)} is reached by {_name(caller, layout)} inside Docker without a "
                "published port, so they must stay on the same machine."
                for callee, caller in pairs
                if not layout.catalog.get(callee).manifest.home_only and _unpublished(callee, layout)
            )
    return blockers


def _busy(app_ids: tuple[str, ...], busy: Mapping[str, str], layout: Layout) -> list[str]:
    return [
        f"{_name(app_id, layout)} is busy: {busy[app_id]}. Try again when it finishes."
        for app_id in app_ids
        if app_id in busy
    ]


def _out_of_date(target: Machine, layout: Layout) -> list[str]:
    same = layout.versions.get(target.id) == layout.versions.get(layout.home.id)
    return [] if same else [f"{target.name} needs updating first."]


# ---------------------------------------------------------------- warnings


def _moves_with(app_id: str, group: tuple[str, ...], layout: Layout) -> list[str]:
    others = [_name(member, layout) for member in group if member != app_id]
    if not others:
        return []
    return [f"{_listed(others)} {'moves' if len(others) == 1 else 'move'} with it."]


def _listed(names: list[str]) -> str:
    """Names joined the English way: "A", "A and B", "A, B and C"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _home_port_changes(group: tuple[str, ...], target: Machine, layout: Layout) -> Iterator[str]:
    """Devices on the home network open an app at its machine's own address, which changes."""
    for app_id in group:
        manifest = layout.catalog.get(app_id).manifest
        port = manifest.service.home_port
        if port is not None:
            yield f"{manifest.name}: http://{layout.where(app_id).lan_ip}:{port} → http://{target.lan_ip}:{port}"


def _gpu_builds(app: App) -> tuple[str, ...]:
    """The graphics cards the app has a build for (a ``docker-compose.<kind>.yml`` beside its compose file).

    Every such app also runs from its plain compose file on the processor (``ctl.host.compute.build``).
    """
    if not app.manifest.service.uses_gpu:
        return ()
    return tuple(kind for kind in GPU_KINDS if kind != "cpu" and (app.folder / f"docker-compose.{kind}.yml").is_file())


def _loses_graphics(app: App, target: Machine, builds: Mapping[str, str]) -> bool:
    """It runs a GPU build now, and none of its GPU builds fits the target's graphics card (if any)."""
    return builds.get(app.id, "cpu") != "cpu" and target.facts.gpu_kind not in _gpu_builds(app)


def _cpu_instead(app: App, target: Machine, builds: Mapping[str, str]) -> str:
    card = _GRAPHICS[builds[app.id]]
    return f"{target.name} has no {card} graphics card, so {app.manifest.name} will run its CPU version there."


def _size(value: int) -> str:
    return f"{value / 1e9:.1f} GB"
