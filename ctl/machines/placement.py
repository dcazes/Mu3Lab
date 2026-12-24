"""Which machine an app may run on, and what moving it there would take (docs/multi-machine-plan.md §6).

Install, move and "Make this the home machine" all ask these questions, so the answers live here
as pure functions: the caller gathers what they need (the catalog, the machine records, sizes,
running jobs) into plain values, and nothing here reads the state database or Docker. That keeps
every rule testable with plain data, and the sentences are shown to the administrator as written.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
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
    "updating": "{machine} is being brought up to date. Try again in a few minutes.",
    "leaving": "{machine} is being removed.",
}
# Said instead of "being brought up to date" once that update failed: waiting would change nothing.
UPDATE_FAILED = (
    "{machine} couldn't be updated to this computer's Mu3Lab, so nothing can be sent to it. Its page says why."
)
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
    # Machines whose last update to home's version failed (its "needs updating" alert is open).
    update_failed: frozenset[str] = frozenset()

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
    # What a library that lives inside this folder takes with it: rsync patterns the copy leaves alone.
    exclude: tuple[str, ...] = ()


# The drive that holds Mu3Lab's data folder, as ``ctl.drives.storage`` and every machine's agent name it.
MAIN = "main"


@dataclass(frozen=True)
class Drive:
    """A drive on the target machine as the rules see it."""

    id: str  # MAIN, or its mount point
    name: str
    path: str  # where it is mounted ("" for MAIN: a library goes to its default place there)
    free_bytes: int | None  # None while it can't be asked
    problem: str = ""  # why a library can't go there; empty: it can
    mount: str = ""  # where it is mounted (Settings > Storage)
    size_bytes: int = 0
    fstype: str = ""


@dataclass(frozen=True)
class DriveChoice:
    """One drive a library may be sent to, for the move dialog's drop-down."""

    id: str
    name: str
    path: str
    free_bytes: int | None
    allowed: bool
    reason: str  # why it isn't allowed; empty when it is


@dataclass(frozen=True)
class LibraryMove:
    """A library that moves with the group, and where on the target machine it can go.

    The caller fills everything but ``drive``, which ``plan_move`` sets to the drive picked (or the default).
    """

    id: str
    title: str
    bytes: int
    apps: tuple[str, ...]  # every app that uses it; all of them move
    machine: str  # id of the machine it is on now
    drive_name: str  # the drive it is on now, in words
    path: str  # the folder it is in now
    choices: tuple[DriveChoice, ...]
    default: str  # id of the drive suggested
    default_reason: str  # why that one
    drive: str = ""  # id of the drive it will go to


# What the downtime estimate counts: stopping and starting, and reading the apps' own data in both copies
# at about this speed. Libraries were checked before the stop; only what changed in them is read again.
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
    # The build the app runs on the target when it isn't the one it runs now: "" (it keeps its build),
    # "cpu", "nvidia" or "amd". The first app of the group that changes build decides.
    gpu_switch: str
    home_port_changes: tuple[str, ...]  # "Jellyfin: http://192.168.1.20:8096 → http://192.168.1.50:8096"
    downtime_seconds: int  # estimate: stop, the last copy and its check, start
    # The libraries that go with the group (``total_bytes`` counts them), each with the drive picked.
    libraries: tuple[LibraryMove, ...] = ()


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
    libraries: Sequence[LibraryMove] = (),
    library_drives: Mapping[str, str] | None = None,
    libraries_apart: Mapping[str, tuple[str, ...]] | None = None,
) -> MovePlan:
    """What moving the app to ``target_id`` would do, and what stops it.

    ``sizes`` is each app's data in bytes and ``free_bytes`` the target's free space (None while it
    can't be asked, because the target isn't on). ``busy`` names the job running for an app
    ("Updating"), and ``builds`` the build an app runs now (``cpu``, ``nvidia``, ``amd``; missing
    means ``cpu``). ``items`` are each app's folders and volumes (without the libraries in them),
    and ``old_copies`` the machine each app still holds an old copy on.

    ``libraries`` are the libraries that go with the group, each with the target's drives to choose
    from; ``library_drives`` is the person's choice (library id to drive id), and a library without
    one goes to its suggested drive. ``libraries_apart`` names, by title, the libraries the group
    shares with apps that stay: those can't follow it.
    """
    target = layout.machine(target_id)
    group = tuple(
        member for member in group_of(app_id, layout.catalog) if member == app_id or member in layout.installed
    )
    app_total = sum(sizes.get(member, 0) for member in group)
    chosen = tuple(
        replace(library, drive=(library_drives or {}).get(library.id) or library.default) for library in libraries
    )
    total = app_total + sum(library.bytes for library in chosen)
    switches = {
        member: build for member in group if (build := _target_build(layout.catalog.get(member), target, builds))
    }
    port_changes = tuple(_home_port_changes(group, target, layout))
    blockers = [
        *_already_there(app_id, target, layout),
        *_stays_home(group, target, layout),
        *_not_on(target),
        *(_not_on(layout.where(app_id)) if layout.where(app_id).id != target.id else []),
        *_too_full(app_total + sum(library.bytes for library in chosen if library.drive == MAIN), free_bytes, target),
        *_old_copies(group, old_copies or {}, target, layout),
        *_library_drives(chosen, app_total, target),
        *_libraries_apart(libraries_apart or {}, app_id, layout),
        *_unlinkable(group, target, layout),
        *_busy(group, busy, layout),
        *_out_of_date(target, layout),
    ]
    warnings = [
        *_moves_with(app_id, group, layout),
        *(note for member in group if (note := layout.catalog.get(member).manifest.placement.move_note)),
        *port_changes,
        *(_build_switched(layout.catalog.get(member), target, build, builds) for member, build in switches.items()),
        *_hidden_from_nextcloud(chosen, target, layout),
        *_reused_copies(group, old_copies or {}, target, layout),
        f"Nothing on {layout.where(app_id).name} is deleted. The old copy stays for two weeks, or until you delete it.",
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
        gpu_switch=next(iter(switches.values()), ""),
        home_port_changes=port_changes,
        downtime_seconds=_STOP_START_SECONDS * len(group) + app_total // _CHECK_BYTES_PER_SECOND,
        libraries=chosen,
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


def _libraries_apart(apart: Mapping[str, tuple[str, ...]], app_id: str, layout: Layout) -> list[str]:
    """A library moves with its apps only when every app that uses it moves too."""
    return [
        f"The {title} library is also used by {_listed([_name(user, layout) for user in users])}, which "
        f"{'does' if len(users) == 1 else 'do'}n't move with {_name(app_id, layout)}, so it can't follow. "
        "A library moves only when all the apps that use it do."
        for title, users in apart.items()
    ]


def _library_drives(libraries: Sequence[LibraryMove], app_total: int, target: Machine) -> list[str]:
    """Each library's drive must be one of the target's, usable, with room for it and the others going there."""
    blockers: list[str] = []
    for library in libraries:
        choice = next((item for item in library.choices if item.id == library.drive), None)
        if choice is None:
            blockers.append(f"{library.title}: {target.name} has no such drive.")
        elif not choice.allowed:
            blockers.append(f"{library.title} can't go to {choice.name}. {choice.reason}")
    for drive in dict.fromkeys(library.drive for library in libraries if library.drive != MAIN):
        # The main drive is checked with the apps' own data (``_too_full``).
        going = [library for library in libraries if library.drive == drive]
        choice = next((item for item in going[0].choices if item.id == drive), None)
        need = sum(library.bytes for library in going) + HEADROOM
        if choice is not None and len(going) > 1 and choice.free_bytes is not None and need > choice.free_bytes:
            blockers.append(
                f"{choice.name} on {target.name} has {_size(choice.free_bytes)} free; {_listed([library.title for library in going])} need {_size(need)} together."
            )
    return blockers


def drive_choices(size: int, drives: Sequence[Drive]) -> tuple[DriveChoice, ...]:
    """The target's drives for a library of ``size`` bytes, each with whether it fits and why not."""
    need = size + HEADROOM
    choices = []
    for drive in drives:
        if drive.problem:
            reason = drive.problem
        elif drive.free_bytes is not None and need > drive.free_bytes:
            reason = f"{drive.name} has {_size(drive.free_bytes)} free; this needs {_size(need)}."
        else:
            reason = ""
        choices.append(DriveChoice(drive.id, drive.name, drive.path, drive.free_bytes, not reason, reason))
    return tuple(choices)


def suggest_drives(sizes: Mapping[str, int], drives: Sequence[Drive], app_bytes: int) -> dict[str, tuple[str, str]]:
    """The drive each library goes to unless the person picks another, and the sentence that says why.

    The drive that holds Mu3Lab's data folder, as long as everything going there fits; otherwise the
    usable drive with the most room left. The biggest library is placed first, and what is placed
    counts against a drive's room, so three libraries aren't all sent where only one fits.
    """
    room = {drive.id: drive.free_bytes for drive in drives}
    if MAIN in room and room[MAIN] is not None:
        room[MAIN] = max(0, room[MAIN] - app_bytes)  # type: ignore[operator]
    names = {drive.id: drive.name for drive in drives}
    usable = [drive for drive in drives if not drive.problem]
    picked: dict[str, tuple[str, str]] = {}
    for library_id, size in sorted(sizes.items(), key=lambda item: -item[1]):
        fits = [drive for drive in usable if room[drive.id] is None or size + HEADROOM <= room[drive.id]]  # type: ignore[operator]
        main = next((drive for drive in fits if drive.id == MAIN), None)
        if main is not None:
            drive, why = main, f"{main.name} is where Mu3Lab keeps its files."
        elif fits:
            drive = max(fits, key=lambda item: room[item.id] or 0)
            why = (
                f"{names[MAIN]} has no room for it, so {drive.name}, the drive with the most free space, is suggested."
                if MAIN in names
                else f"{drive.name} has the most free space."
            )
        else:
            picked[library_id] = (MAIN, "No drive has room for it.")
            if room.get(MAIN) is not None:
                room[MAIN] = max(0, room[MAIN] - size)  # type: ignore[operator]
            continue
        picked[library_id] = (drive.id, why)
        if room[drive.id] is not None:
            room[drive.id] = max(0, room[drive.id] - size)  # type: ignore[operator]
    return picked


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
    if layout.versions.get(target.id) == layout.versions.get(layout.home.id):
        return []
    if target.id in layout.update_failed:
        return [UPDATE_FAILED.format(machine=target.name)]
    return [f"{target.name} is being brought up to date. Try again in a few minutes."]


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


def _target_build(app: App, target: Machine, builds: Mapping[str, str]) -> str:
    """The build the app must change to on the target; "" when it keeps the one it runs now.

    An app keeps its processor build; one on a graphics-card build takes the build that fits the
    target's card (``docker-compose.<kind>.yml``), or the processor build when none does.
    """
    current = builds.get(app.id, "cpu")
    if current == "cpu":
        return ""
    card = target.facts.gpu_kind
    wanted = card if card in _gpu_builds(app) else "cpu"
    return wanted if wanted != current else ""


def _build_switched(app: App, target: Machine, wanted: str, builds: Mapping[str, str]) -> str:
    if wanted == "cpu":
        return f"{target.name} has no {_GRAPHICS[builds[app.id]]} graphics card, so {app.manifest.name} will run its CPU version there."
    return (
        f"{target.name} has {'an' if wanted == 'amd' else 'a'} {_GRAPHICS[wanted]} graphics card, so "
        f"{app.manifest.name} will run its {_GRAPHICS[wanted]} version there instead of its {_GRAPHICS[builds[app.id]]} one."
    )


def _hidden_from_nextcloud(libraries: Sequence[LibraryMove], target: Machine, layout: Layout) -> list[str]:
    """Apps that show the media libraries (``placement.shows_media``, Nextcloud) show only those on their own
    machine, so a library that leaves it disappears there."""
    return [
        f"{app.manifest.name} only shows libraries on its own machine, so {library.title} will no longer appear there."
        for app in layout.catalog.apps
        if app.manifest.placement.shows_media and app.id in layout.installed and layout.where(app.id).id != target.id
        for library in libraries
        if library.id.startswith("media-")
    ]


def _size(value: int) -> str:
    return f"{value / 1e9:.1f} GB"
