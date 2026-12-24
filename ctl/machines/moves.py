"""Move an app, with its data, to another machine, and delete what the move left behind
(docs/multi-machine-plan.md, section 10).

A move copies the data while the app keeps running, stops it for a last copy that is compared byte
for byte with the original, and only then switches where the app runs. Until then nothing on the
old machine is touched, and after the stop every failure puts the app back where it was and starts
it there again. The old copy stays on the old machine for two
weeks (``ctl.machines.old_copies``) or until an administrator deletes it.

An app's group (``placement.with_apps``) moves as one: its members share a private network or
files. Apps that were stopped stay stopped; they only change machine.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.alerts import checks as alert_checks
from ctl.catalog.registry import ROOT, Registry, Service, load
from ctl.drives import libraries, storage, transfer
from ctl.engine import install, machine_layout
from ctl.engine.compose import Compose
from ctl.engine.project import STAGED_SUFFIX, Facts
from ctl.engine.rewire import rewire_consumers
from ctl.engine.routes import apply as apply_route
from ctl.engine.runtime import render_rules
from ctl.engine.service_state import tailnet_dns_name
from ctl.host import actions, compute, job_guard
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control, app_releases, upstream
from ctl.lifecycle.signin_check import SignInError, verify_sign_in
from ctl.lifecycle.uninstall import data_directories
from ctl.machines import PREVIOUS_HOME, SERVICE_ID, agent_client, drive_list, link, placement, registry
from ctl.machines.placement import DataItem
from ctl.manifest.catalog import App
from ctl.rules import rules_for
from ctl.store import onboarding as onboarding_state
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore, job_params, redact

Log = Callable[[str], None]
Stage = Callable[[str, str], None]
PREVIOUS_SUFFIX = ".previous"
_ACTIVE = frozenset({"queued", "running", "waiting_for_confirmation"})
_RUNNING = frozenset({"running", "degraded"})
# How an app's job is named in "{App} is busy: …".
_JOB_WORDS = {
    "install": "it is being installed",
    "retry_setup": "its setup is being retried",
    "uninstall": "it is being removed",
    "uninstall_delete_data": "it is being removed",
    "remove_lost": "it is being removed",
    "update": "it is being updated",
    "restore": "it is being restored",
    "backup": "it is being backed up",
    "move-app": "it is being moved",
}


class MoveFailed(RuntimeError):
    """A move or an old copy's deletion stopped; the message is safe to show."""


# ---------------------------------------------------------------- what a move would do


_OWN_SETTINGS = frozenset({"identity_provider", "password_store", "backup_service", "private_proxy"})


def volumes(service: Service, project: Path, paths: RuntimePaths, log: Log) -> list[str]:
    """The named Docker volumes the app's project holds (not external ones), by the name Docker gives them."""
    if set(service.manifest.capabilities) & _OWN_SETTINGS:
        # Sign-in, the vault, Kopia and Caddy can't even be read without their secrets; volume names
        # need none of them, so they are read without filling the variables in.
        argv = actions.compose_argv(project, [], "config", "--no-interpolate", "--format", "json")
    else:
        card = registry.card_of(service.id, paths)
        compose = Compose(project, gpu_mode=compute.app_mode(project, service.manifest.service.uses_gpu, card))
        argv = actions.compose_argv(project, compose.overrides(), "config", "--format", "json")
    rc, output = actions.docker_cmd(argv, log, timeout=60)
    if rc:
        raise MoveFailed(f"{service.name}'s settings could not be read: {output.strip()[-300:]}")
    try:
        declared = json.loads(output[output.index("{") :]).get("volumes") or {}
    except ValueError:
        raise MoveFailed(f"{service.name}'s settings could not be read.") from None
    return [
        str(volume["name"])
        for volume in declared.values()
        if isinstance(volume, dict) and volume.get("name") and not volume.get("external")
    ]


def data_items(
    service: Service,
    source: registry.Machine,
    paths: RuntimePaths,
    root: Path,
    log: Log,
    inside: Mapping[Path, int] | None = None,
) -> list[DataItem]:
    """Every folder and named volume that is the app's, as the source machine holds them.

    The folders are the ones the app's Compose files bind under the data root, as an uninstall
    deletes them. ``inside`` names the libraries that travel on their own (their default folder, and
    the bytes of it that sit in the app's folder now): a folder's copy leaves them out and its size
    doesn't count them.
    """
    context = transfer.context_of(source)
    items: list[DataItem] = []
    for folder in data_directories(service, root, paths=paths):
        held = transfer.size(folder, log, context=context)
        if held is not None:  # a folder the app never made has nothing to move
            leave, taken = [], 0
            for default, bytes_there in (inside or {}).items():
                if default != folder and folder in default.parents:
                    leave.append(f"/{default.relative_to(folder)}")
                    taken += bytes_there
            items.append(
                DataItem(
                    service.id, "folder", str(folder), f"Files in {folder.name}", max(0, held - taken), tuple(leave)
                )
            )
    for name in volumes(service, paths.projects / service.id, paths, log):
        held = transfer.size(name, log, context=context)
        if held is not None:
            items.append(DataItem(service.id, "volume", name, f"Stored data {name}", held))
    return items


def _drives(target: registry.Machine, paths: RuntimePaths, *, live: bool) -> list[placement.Drive]:
    """The drives of the target machine a library may be sent to, the one that holds Mu3Lab's data first.

    Home's come from Settings > Storage. Another machine's come from its agent (asked now when ``live``,
    otherwise what it reported when it joined); an agent that doesn't say which drive holds the data
    folder is read by where that folder is mounted.
    """
    if target.is_home:
        return [
            placement.Drive(
                str(drive["id"]),
                "Main drive" if drive["id"] == storage.MAIN else str(drive["name"]),
                "" if drive["id"] == storage.MAIN else str(drive["path"]),
                int(drive["free_bytes"]),
                str(drive.get("problem") or ""),
            )
            for drive in storage.drives(paths)
        ]
    try:
        return drive_list.of_machine(target, paths, live=live)
    except agent_client.MachineUnreachable as exc:
        raise MoveFailed(str(exc)) from exc


def _library_plan(
    group: tuple[str, ...],
    target: registry.Machine,
    layout: placement.Layout,
    paths: RuntimePaths,
    log: Log,
    *,
    measure: bool,
) -> tuple[list[tuple[libraries.Library, int]], dict[str, tuple[str, ...]]]:
    """The libraries that go with the group (with their sizes), and those it shares with apps that stay.

    A library moves only when every app that declares it moves too. Nextcloud isn't one of them for a
    media library: it only shows them (its ``move_note``) and declares none.
    A library already on the target stays where it is.
    """
    places = libraries.locations(paths)
    going: list[tuple[libraries.Library, int]] = []
    apart: dict[str, tuple[str, ...]] = {}
    for library in libraries.catalog(paths):
        if not set(library.apps) & set(group):
            continue
        staying = tuple(app for app in library.apps if app not in group)
        if staying:
            apart[library.title] = staying
            continue
        record = places.get(library.id) or {}
        if libraries.record_machine(record, paths) == target.id:
            continue
        held = (
            transfer.size(
                libraries.current(library, paths),
                log,
                context=transfer.context_of(libraries.machine_holding(library, paths)),
            )
            if measure
            else 0
        )
        going.append((library, held or 0))
    return going, apart


def _free_bytes(machine: registry.Machine, paths: RuntimePaths) -> int | None:
    """Free space where the machine keeps its data; None while it isn't on, because it can't be asked."""
    if machine.state != "on":
        return None
    if machine.is_home:
        return shutil.disk_usage(paths.data if paths.data.is_dir() else paths.root).free
    try:
        disk = agent_client.AgentClient(machine, paths).system().get("disk") or {}
    except agent_client.MachineUnreachable as exc:
        raise MoveFailed(str(exc)) from exc
    return max(0, int(disk.get("total") or 0) - int(disk.get("used") or 0))


def _busy(group: tuple[str, ...], store: JobStore | None, ignore: str) -> dict[str, str]:
    """The job running for each app of the group, as a phrase; ``ignore`` is the job asking."""
    busy: dict[str, str] = {}
    if store is None:
        return busy
    for app_id in group:
        for job in store.jobs_for_service(app_id, limit=20):
            if job["state"] in _ACTIVE and job["id"] != ignore:
                busy[app_id] = _JOB_WORDS.get(str(job["action"]), "another job is running")
    for job in store.jobs_for_service(SERVICE_ID, limit=100):
        if job["state"] in _ACTIVE and job["action"] == "move-app" and job["id"] != ignore:
            for app_id in job_params(job).get("apps", "").split(","):
                if app_id in group:
                    busy[app_id] = _JOB_WORDS["move-app"]
    return busy


def move_plan(
    app_id: str,
    target_id: str,
    log: Log = lambda _line: None,
    *,
    paths: RuntimePaths | None = None,
    root: Path = ROOT,
    layout: placement.Layout | None = None,
    ignore_job: str = "",
    measure: bool = True,
    drives: Mapping[str, str] | None = None,
) -> placement.MovePlan:
    """What moving the app to the machine would do (``placement.plan_move`` with everything measured).

    ``ignore_job`` is the move job asking again, so its own lock doesn't make the app busy.
    ``measure=False`` skips counting the data and asking the target's free space (a quick check
    when the move is queued); the job measures them again when it starts.
    ``drives`` is where the person wants each library (library id to drive id); the others go to the
    drive the plan suggests.
    LookupError: no such machine or app. MoveFailed: the app isn't installed, or a machine can't be asked.
    """
    paths = paths or RuntimePaths()
    layout = layout or machine_layout.gather(paths)
    if app_id not in layout.catalog:
        raise LookupError(f"There is no app {app_id!r}.")
    if app_id not in layout.installed:
        raise MoveFailed(f"{layout.catalog.get(app_id).manifest.name} isn't installed.")
    target = layout.machine(target_id)
    group = tuple(
        member
        for member in placement.group_of(app_id, layout.catalog)
        if member == app_id or member in layout.installed
    )
    services = load()
    going, apart = _library_plan(group, target, layout, paths, log, measure=measure)
    inside = {library.default: held if not _away(library, paths) else 0 for library, held in going}
    items = {
        member: tuple(
            data_items(services.get(member), layout.where(member), paths, root, log, inside) if measure else ()
        )
        for member in group
    }
    app_bytes = sum(item.bytes for found in items.values() for item in found)
    moving: list[placement.LibraryMove] = []
    if going:
        offered = _drives(target, paths, live=measure and target.state == "on")
        suggested = placement.suggest_drives({library.id: held for library, held in going}, offered, app_bytes)
        places = libraries.locations(paths)
        for library, held in going:
            record = places.get(library.id) or {}
            holder = libraries.machine_holding(library, paths) or layout.home
            drive, why = suggested[library.id]
            moving.append(
                placement.LibraryMove(
                    id=library.id,
                    title=library.title,
                    bytes=held,
                    apps=library.apps,
                    machine=holder.id,
                    drive_name=str(record.get("drive_name") or "Main drive") if record.get("path") else "Main drive",
                    path=str(libraries.current(library, paths)),
                    choices=placement.drive_choices(held, offered),
                    default=drive,
                    default_reason=why,
                )
            )
    state = ControlState.runtime(paths)
    return placement.plan_move(
        app_id,
        target_id,
        layout,
        sizes={member: sum(item.bytes for item in found) for member, found in items.items()},
        free_bytes=_free_bytes(target, paths) if measure else None,
        busy=_busy(group, JobStore.runtime(paths), ignore_job),
        builds={
            member: compute.app_mode(
                paths.projects / member,
                layout.catalog.get(member).manifest.service.uses_gpu,
                registry.card_of(member, paths),
            )
            for member in group
        },
        items=items,
        old_copies={member: record["machine"] for member, record in (state.old_copies() if state else {}).items()},
        libraries=moving,
        library_drives=drives,
        libraries_apart=apart,
    )


def _away(library: libraries.Library, paths: RuntimePaths) -> bool:
    """Whether the library lives somewhere other than its default folder (so its app's folder doesn't hold it)."""
    return bool((libraries.locations(paths).get(library.id) or {}).get("path"))


# ---------------------------------------------------------------- the move


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _destination(library_move: placement.LibraryMove, library: libraries.Library) -> Path:
    """The folder on the target drive the person (or the plan) picked for a library."""
    choice = next(item for item in library_move.choices if item.id == library_move.drive)
    return libraries.destination(library, {"id": choice.id, "path": choice.path})


# What a library's copy leaves alone: the drive's own marker stays with the drive (ctl/drives/libraries.py).
_KEEP = (f"/{libraries.MARKER}",)

Copy = tuple[Any, Any, tuple[str, ...]]


def _copies(
    plan: placement.MovePlan,
    relocations: list[tuple[placement.LibraryMove, libraries.Library, Path]],
    layout: placement.Layout,
    source: registry.Machine,
    target: registry.Machine,
) -> list[Copy]:
    """Every copy a move makes: the apps' folders and volumes, then each library, as (from, to, left out)."""
    copies: list[Copy] = []
    for item in plan.data:
        place: Path | str = Path(item.place) if item.kind == "folder" else item.place
        copies.append((transfer.Endpoint(source, place), transfer.Endpoint(target, place), item.exclude))
    for library_move, _library, new in relocations:
        where_from = transfer.Endpoint(layout.machine(library_move.machine), Path(library_move.path))
        copies.append((where_from, transfer.Endpoint(target, new), _KEEP))
    return copies


def _build_for(app: App, service: Service, target: registry.Machine, paths: RuntimePaths) -> str:
    """The build the app should run on the target when its current one can't run there; "" to keep it.

    An app keeps the build it was installed with, but a graphics-card build needs that card.
    """
    current = compute.recorded_mode(paths.projects / app.id)
    if not service.manifest.service.uses_gpu or current in {"", "cpu"}:
        return ""
    card = compute.resolved_mode(None) if target.is_home else target.facts.gpu_kind
    wanted = card if card != "cpu" and (app.folder / f"docker-compose.{card}.yml").is_file() else "cpu"
    return wanted if wanted != current else ""


def _prepare(
    service: Service,
    app: App,
    registry_: Registry,
    target: registry.Machine,
    job_id: str,
    root: Path,
    paths: RuntimePaths,
    log: Log,
    stage: Stage,
    planned: Mapping[str, Path | None] | None = None,
) -> None:
    """Render the app for the target into ``projects/<id>.next``, send it there and download its images.

    ``planned`` is where each library will be on the target, so the app is bound to it from its first start
    there (the library's record changes only at the switch).
    """
    live = paths.projects / app.id
    staged = paths.projects / f"{app.id}{STAGED_SUFFIX}"
    shutil.rmtree(staged, ignore_errors=True)
    shutil.copytree(live, staged, symlinks=True)  # keeps the release record and everything else the app has
    variant = _build_for(app, service, target, paths)
    if variant:
        release = app_releases.target(service, root, variant, paths)
        installed = app_releases.installed(service, root, paths)
        if installed and release.version != installed.version:
            # A newer release from the app's makers: the same version in the target's build, if published.
            release = upstream.same_release(service, root, installed, variant) or release
        if installed and release.version != installed.version:
            raise MoveFailed(
                f"{service.name} {installed.version} has no {variant.upper()} version here; "
                f"update it to {release.version} first, then move it."
            )
        app_releases.write(app.id, release, paths, folder=staged)
    facts = Facts(tailnet_dns_name(), paths, registry_.catalog, machine=target)
    render_rules(
        app,
        facts,
        rules_for(app.manifest),
        onboarding_state.read(app.id, paths).get("owner"),
        stage=True,
    )
    libraries.write_override(staged, paths, machine_id=target.id, planned=planned)
    if not target.is_home:
        agent_client.AgentClient(target, paths).put_project(app.id, staged)
    stage("pull_images", f"Downloading {service.name} on {target.name}.")
    compose = Compose(staged, gpu_mode=compute.app_mode(staged, app.manifest.service.uses_gpu, facts.card))
    rc, output = install.download_images(staged, app.id, job_id, log, compose=compose, into=target.context)
    if rc:
        raise MoveFailed(f"{service.name}'s images could not be downloaded to {target.name}: {output.strip()[-300:]}")


def _running(state: ControlState | None, app_id: str) -> bool:
    installation = state.installation(app_id) if state else None
    return bool(installation and installation.get("state") in _RUNNING)


def _mirror_connectors(app_id: str, target: registry.Machine, paths: RuntimePaths, log: Log) -> None:
    """Send the app's chat connectors' folders to the machine it now runs on (they run beside it)."""
    if target.is_home:
        return
    for folder in sorted(paths.projects.glob("mcp-*")):
        if folder.is_dir() and _connector_of(folder.name, paths) == app_id:
            try:
                agent_client.sync_folder(target, folder.name, paths)
            except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
                log(f"A chat connector of the app could not be sent to {target.name}: {exc}")


def _connector_of(folder: str, paths: RuntimePaths) -> str | None:
    from ctl.catalog.registry import load as load_registry
    from ctl.chat.mcp_catalog import load as load_catalog

    name = folder.removeprefix("mcp-").partition("--")[0]
    servers = [server for server in load_catalog(load_registry()) if server.id == name]
    return servers[0].service_id if servers else None


def move_app(
    app_id: str,
    target_id: str,
    job_id: str,
    log: Log,
    stage: Stage,
    root: Path = ROOT,
    paths: RuntimePaths | None = None,
    drives: Mapping[str, str] | None = None,
) -> str:
    """Move the app and its group to the machine; returns the sentence that says it is done.

    ``drives`` is the drive the person picked for each library that goes with the group (library id to
    drive id). Raises ``MoveFailed``. Once the apps are stopped, any failure (or a cancel) puts them back
    where they were first, and the message then ends with "{App} is running on {machine} again."
    """
    paths = paths or RuntimePaths()
    state = ControlState.runtime(paths)
    if state is None:
        raise MoveFailed("Mu3Lab isn't set up on this computer yet.")
    stage("check_move", "Checking that the move is still possible.")
    layout = machine_layout.gather(paths)
    try:
        plan = move_plan(
            app_id, target_id, log, paths=paths, root=root, layout=layout, ignore_job=job_id, drives=drives
        )
    except LookupError as exc:
        raise MoveFailed(str(exc)) from exc
    if plan.blockers:
        raise MoveFailed(plan.blockers[0])
    target, source = layout.machine(target_id), layout.where(app_id)
    group = plan.group
    if any(layout.where(member).id != source.id for member in group):
        raise MoveFailed(f"The apps that move with {layout.catalog.get(app_id).manifest.name} aren't on one machine.")
    services = load()
    names = {member: services.get(member).name for member in group}
    running = [member for member in group if _running(state, member)]
    previous_places = {member: state.placed_on(member) for member in group}
    found = {library.id: library for library in libraries.catalog(paths)}
    relocations = [(item, found[item.id], _destination(item, found[item.id])) for item in plan.libraries]
    copies = _copies(plan, relocations, layout, source, target)
    owners = {item.id: next(app for app in item.apps if app in group) for item in plan.libraries}
    places_before = copy.deepcopy(libraries.locations(paths))
    restore: dict[str, dict[str, Any]] | None = None  # the library records as they were, once they are changed

    try:
        stage("prepare_files", f"Preparing {_listed(names.values())} for {target.name}.")
        planned = {item.id: new for item, _library, new in relocations}
        for member in group:
            _prepare(
                services.get(member),
                layout.catalog.get(member),
                services,
                target,
                job_id,
                root,
                paths,
                log,
                stage,
                planned,
            )
        stage("first_copy", f"Copying to {target.name} while the apps keep working.")
        for where_from, where_to, leave in copies:
            transfer.copy(where_from, where_to, log, final=False, exclude=leave)
        stage("check_copy", f"Checking the copy on {target.name} while the apps keep working.")
        checked = [transfer.check(where_from, where_to, log, exclude=leave) for where_from, where_to, leave in copies]
    except BaseException:
        _discard_staging(group, target, paths, log)
        raise

    stopped: list[str] = []
    swapped: list[str] = []
    try:
        if running:
            stage("stop_apps", f"Stopping {_listed(names[member] for member in running)}.")
        for member in reversed(group):
            if member in running:
                service = services.get(member)
                stopped.append(member)
                app_control.stop(service, root, log)
                rc, output = actions.compose_down(paths.projects / member, log)
                if rc:
                    raise MoveFailed(f"{service.name} could not be stopped: {output.strip()[-300:]}")
        stage("final_copy", "Copying what changed while the apps were stopping.")
        for where_from, where_to, leave in copies:
            transfer.copy(where_from, where_to, log, final=True, exclude=leave)
        stage("compare", f"Comparing the copy on {target.name} with the original.")
        for (where_from, where_to, leave), since in zip(copies, checked, strict=True):
            differences = transfer.compare(where_from, where_to, log, exclude=leave, since=since)
            if differences:
                raise MoveFailed(f"The copy on {target.name} doesn't match: {differences[0].strip()}.")
        stage("switch_machine", f"Switching to {target.name}.")
        moved_at = _stamp()
        if relocations:
            places = copy.deepcopy(places_before)
            for item, library, new in relocations:
                choice = next(option for option in item.choices if option.id == item.drive)
                marker = "" if new == library.default else libraries.mark(new, log, context=transfer.context_of(target))
                libraries.relocate(
                    places,
                    library,
                    source=layout.machine(item.machine),
                    old=Path(item.path),
                    target=target,
                    new=new,
                    drive={"id": choice.id, "name": choice.name},
                    marker=marker,
                )
            restore = places_before
            libraries.save(places, paths)
        for member in group:
            mine = [item for item in plan.data if item.app_id == member]
            leftovers: list[dict[str, Any]] = [
                {"kind": "library", "library": item.id, "place": item.path, "bytes": item.bytes}
                for item in plan.libraries
                if owners[item.id] == member
            ]
            state.place_app(
                member,
                target.id,
                {
                    "machine": source.id,
                    "paths": [
                        *({"kind": item.kind, "place": item.place, "bytes": item.bytes} for item in mine),
                        *leftovers,
                    ],
                    "bytes": sum(item.bytes for item in mine) + sum(int(item["bytes"]) for item in leftovers),
                    "moved_at": moved_at,
                },
            )
        for member in group:
            live = paths.projects / member
            staged = paths.projects / f"{member}{STAGED_SUFFIX}"
            kept = paths.projects / f"{member}{PREVIOUS_SUFFIX}"
            shutil.rmtree(kept, ignore_errors=True)
            live.rename(kept)
            swapped.append(member)
            staged.rename(live)
            agent_client.sync_project(member, paths)
            _mirror_connectors(member, target, paths, log)
        stage("link_machine", f"Connecting {target.name} to this computer.")
        try:
            link.refresh_all(log, paths)
        except link.LinkError as exc:
            raise MoveFailed(f"The connection to {target.name} failed: {exc}") from exc
        stage("start_target", f"Starting on {target.name}.")
        for member in group:
            if member in running:
                healthy, why = app_control.start(services.get(member), root, log)
                if not healthy:
                    raise MoveFailed(f"{names[member]} did not start on {target.name}: {why}")
            else:
                try:
                    app_control.create(services.get(member), root, log)
                except app_control.StopFailed as exc:
                    raise MoveFailed(str(exc)) from exc
        stage("verify_move", "Checking that the apps answer.")
        for member in group:
            if member in running:
                _verify(services, services.get(member), root, log)
    except BaseException as failure:
        _roll_back(
            failure,
            group,
            stopped,
            swapped,
            source,
            target,
            previous_places,
            services,
            root,
            paths,
            state,
            log,
            restore,
        )
        raise  # a cancel: the apps are back, and the cancel goes on

    for member in group:
        shutil.rmtree(paths.projects / f"{member}{PREVIOUS_SUFFIX}", ignore_errors=True)
        if not source.is_home:
            _forget_project(source, member, paths, log)
    for member in group:
        if member in running:
            rewire_consumers(layout.catalog.get(member), layout.catalog, log, paths)
    try:
        link.refresh_all(log, paths)
    except link.LinkError as exc:
        log(f"The connection between the machines could not be tidied: {exc}")
    alert_checks.app_moved(app_id, names[app_id], target.name, plan.home_port_changes, paths)
    return (
        f"{_listed(names.values())} now {'runs' if len(names) == 1 else 'run'} on {target.name}. "
        f"The old copy stays on {source.name} for two weeks, or until you delete it."
    )


def parse_drives(text: str) -> dict[str, str]:
    """The library-to-drive choices a move job was queued with (JSON in its ``libraries`` param)."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return {str(key): str(item) for key, item in value.items()} if isinstance(value, dict) else {}


def _listed(names: Iterable[str]) -> str:
    found = list(names)
    return found[0] if len(found) == 1 else f"{', '.join(found[:-1])} and {found[-1]}"


def _verify(registry_: Registry, service: Service, root: Path, log: Log) -> None:
    """The checks an install makes: the route through home answers, and signing in works."""
    routed, detail = apply_route(registry_, service, root, log, only_if_changed=True)
    if not routed:
        raise MoveFailed(f"{service.name}'s private address could not be set up: {detail}")
    try:
        verify_sign_in(service.id, tailnet_dns_name(), log)
    except SignInError as exc:
        raise MoveFailed(f"Signing in to {service.name} doesn't work after the move: {exc}") from exc


def _forget_project(machine: registry.Machine, app_id: str, paths: RuntimePaths, log: Log) -> None:
    """Remove the app's project folder from a machine it doesn't run on (best effort)."""
    try:
        agent_client.AgentClient(machine, paths).delete_project(app_id)
    except agent_client.MachineUnreachable as exc:
        log(f"{machine.name} still has {app_id}'s project folder: {exc}")


def _discard_staging(group: tuple[str, ...], target: registry.Machine, paths: RuntimePaths, log: Log) -> None:
    """A move that stopped before anything was stopped: remove what it prepared. Nothing else changed."""
    with job_guard.uncancellable():
        for member in group:
            shutil.rmtree(paths.projects / f"{member}{STAGED_SUFFIX}", ignore_errors=True)
            if not target.is_home:
                _forget_project(target, member, paths, log)
        log(f"Whatever was already copied to {target.name} stays there; nothing was changed on the original.")


def _roll_back(
    failure: BaseException,
    group: tuple[str, ...],
    stopped: list[str],
    swapped: list[str],
    source: registry.Machine,
    target: registry.Machine,
    previous_places: Mapping[str, dict[str, Any] | None],
    services: Registry,
    root: Path,
    paths: RuntimePaths,
    state: ControlState,
    log: Log,
    restore: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Put the apps back where they were and start them there (the steps of plan 10.2).

    ``restore`` is the library records as they were, when the move had changed them.

    Raises ``MoveFailed`` with the reason and what became of the apps. Returns instead when the job
    was cancelled (the cancel then goes on, with the apps back) or lost its lease (another worker
    owns the job now and decides).
    """
    interrupted = isinstance(failure, job_guard.JobInterrupted)
    if isinstance(failure, job_guard.JobInterrupted) and failure.reason != job_guard.CANCELLED:
        return
    reason = str(failure) or type(failure).__name__
    failed: list[tuple[str, str]] = []
    with job_guard.uncancellable():
        log("The move was paused." if interrupted else f"The move failed: {redact(reason)}")
        if restore is not None:
            libraries.save(restore, paths)
        for member in group:
            if previous_places[member] is None:
                state.unplace_app(member)
            else:
                state.place_app(member, source.id, None)
        for member in group:
            shutil.rmtree(paths.projects / f"{member}{STAGED_SUFFIX}", ignore_errors=True)
        for member in swapped:
            live, kept = paths.projects / member, paths.projects / f"{member}{PREVIOUS_SUFFIX}"
            shutil.rmtree(live, ignore_errors=True)
            kept.rename(live)
        for member in group:
            # A machine that doesn't answer mustn't stop the rest: the apps still start again below.
            try:
                agent_client.sync_project(member, paths)
                _mirror_connectors(member, source, paths, log)
            except Exception as exc:
                log(f"{services.get(member).name}'s files could not be sent back to {source.name}: {exc}")
        if swapped:
            # Whatever started on the target must not keep running beside the original.
            for member in reversed(swapped):
                actions.compose_down(paths.projects / member, log, context=target.context)
                if not target.is_home:
                    _forget_project(target, member, paths, log)
        try:
            link.refresh_all(log, paths)
        except link.LinkError as exc:
            log(f"The connection between the machines could not be restored: {exc}")
        for member in reversed(stopped):  # stopped last-first, so started first-first
            healthy, why = app_control.start(services.get(member), root, log)
            if not healthy:
                failed.append((services.get(member).name, why[-120:]))
        log(
            f"What was copied to {target.name} stays there; nothing was deleted anywhere. "
            "The data folders are listed above."
        )
    if interrupted:
        return
    if failed:
        one = len(failed) == 1
        tail = (
            f"{_listed(name for name, _why in failed)} did not start again on {source.name} "
            f"({'; '.join(why for _name, why in failed)}). Start {'it from its page' if one else 'them from their pages'}."
        )
    else:
        names = _listed(services.get(member).name for member in group)
        tail = f"{names} {'is' if len(group) == 1 else 'are'} running on {source.name} again."
    raise MoveFailed(f"{reason.rstrip('.')}. {tail}") from failure


# ---------------------------------------------------------------- deleting an old copy


def delete_old_copy(app_id: str, log: Log, paths: RuntimePaths | None = None) -> str:
    """Delete the data a move left on the old machine; returns the sentence that says it is done.

    Refused while the app runs there again (that data is its data now) and while the machine is
    off. Nothing outside the data root is ever deleted.
    """
    paths = paths or RuntimePaths()
    state = ControlState.runtime(paths)
    record = (state.old_copies() if state else {}).get(app_id)
    if state is None or record is None:
        raise MoveFailed("There is no old copy to delete.")
    machine = registry.get(str(record["machine"]), paths)
    if state.app_machine(app_id) == machine.id:
        raise MoveFailed(f"The app runs on {machine.name} again, so what is there is its data now, not an old copy.")
    if machine.state != "on":
        raise MoveFailed(f"{machine.name} isn't available ({machine.state.replace('_', ' ')}). Wake it first.")
    data = paths.data.resolve() if machine.is_home else paths.data
    # Libraries first: they may sit inside an app's folder, which is deleted whole after them.
    for item in sorted(record["paths"], key=lambda found: found["kind"] != "library"):
        if item["kind"] == "library":
            _delete_library_copy(item, log, paths)
            continue
        place = os.path.normpath(item["place"])
        if item["kind"] == "folder" and data not in Path(place).parents:
            raise MoveFailed("Mu3Lab won't delete a folder outside its data folder.")
        log(f"Deleting {place} on {machine.name}.")
        transfer.delete(transfer.Endpoint(machine, Path(place) if item["kind"] == "folder" else place), log)
    state.clear_old_copy(app_id)
    return f"The old copy on {machine.name} is deleted."


def _delete_library_copy(item: dict[str, Any], log: Log, paths: RuntimePaths) -> None:
    """Delete one library's old copy through its own record (``libraries.delete_old``), unless it is gone already."""
    kept = (libraries.locations(paths).get(str(item["library"])) or {}).get("old", [])
    if not any(old.get("path") == item["place"] for old in kept):
        log(f"The old copy of {item['library']} was deleted already.")
        return
    libraries.delete_old(str(item["library"]), str(item["place"]), log, paths)


def previous_home_copy(machine: registry.Machine, paths: RuntimePaths | None = None) -> dict[str, Any] | None:
    """The old state Make home left on this machine (``state.previous-home``), shaped like an old copy; None when there is none.

    The size is read through the machine, so a machine that isn't on shows it as 0 bytes (deleting it
    needs the machine on anyway).
    """
    paths = paths or RuntimePaths()
    record = registry.previous_home_record(machine.id, paths)
    if not record:
        return None
    size = 0
    if machine.state == "on":
        try:
            found = transfer.size(paths.root / PREVIOUS_HOME, context=transfer.context_of(machine))
        except transfer.TransferError:
            found = 0
        if found is None:  # deleted by hand, or the move never got as far as keeping it
            registry.forget_previous_home(machine.id, paths)
            return None
        size = found
    return {"bytes": size, "moved_at": str(record.get("moved_at") or "")}


def delete_previous_home(machine_id: str, log: Log, paths: RuntimePaths | None = None) -> str:
    """Delete the old state Make home kept on a machine; returns the sentence that says it is done."""
    paths = paths or RuntimePaths()
    machine = registry.get(machine_id, paths)
    if not registry.previous_home_record(machine.id, paths):
        raise MoveFailed("There is no old copy to delete.")
    if machine.state != "on":
        raise MoveFailed(f"{machine.name} isn't available ({machine.state.replace('_', ' ')}). Wake it first.")
    folder = paths.root / PREVIOUS_HOME
    log(f"Deleting {folder} on {machine.name}.")
    transfer.delete(transfer.Endpoint(machine, folder), log)
    registry.forget_previous_home(machine.id, paths)
    return f"Mu3Lab's old settings on {machine.name} are deleted."


# ---------------------------------------------------------------- the worker's jobs


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    """Run a queued ``move-app``, ``delete-old-copy`` or ``delete-previous-home`` job (the worker holds its locks already)."""
    job_id, action = str(job["id"]), str(job["action"])
    actor = str(job.get("actor") or worker_id)
    params = job_params(job)
    moving = action == "move-app"
    store.transition(
        job_id,
        "running",
        actor=actor,
        detail="Moving the app." if moving else "Deleting the old copy.",
        step_id="check_move" if moving else "delete_old_copy",
    )

    def log(line: str) -> None:
        store.append_event(job_id, "log", redact(line))

    def stage(name: str, detail: str) -> None:
        store.append_event(job_id, "stage", f"{name}: {detail}")

    try:
        if moving:
            done = move_app(
                params.get("app", ""),
                params.get("target", ""),
                job_id,
                log,
                stage,
                root,
                drives=parse_drives(params.get("libraries", "")),
            )
        elif action == "delete-previous-home":
            done = delete_previous_home(params.get("machine", ""), log)
        else:
            done = delete_old_copy(params.get("app", ""), log)
    except (MoveFailed, transfer.TransferError, LookupError, OSError, agent_client.MachineUnreachable) as exc:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=redact(str(exc)),
            error_code="move_failed" if moving else "old_copy_delete_failed",
        )
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
