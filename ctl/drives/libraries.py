"""Big libraries on any drive: Immich's photos, the media libraries, Nextcloud's files.

A library has a default place (under ``/srv/mu3lab/data`` or ``/srv/mu3lab/media``) and may live
on another drive instead. Apps never learn the new place from their own settings: Mu3Lab writes
one override per app project (``docker-compose.libraries.yml``) that binds the library's real
folder wherever the app's own files bind its default place, or a folder around it. So Immich,
Jellyfin, qBittorrent, Nextcloud and the backup service see the same paths as before, and the
backups keep each library under the same name, so its history carries on.

Moving copies the library and checks the copy byte for byte while its apps keep working, stops
them to copy and check what changed meanwhile, and only then switches. The old copy stays for two weeks
(``ctl.machines.old_copies``) or until an administrator deletes it. Each moved library holds a marker file; the override binds with ``create_host_path``
off, so if its drive is missing Docker refuses to start the app instead of letting it write an
empty library onto the main drive.

File work runs as root in a throwaway container (``platform/file-mover``) that sees only the two
folders involved.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ctl.drives import storage, transfer
from ctl.engine.compose import LIBRARIES_FILE, option_files
from ctl.host import compute, job_guard
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, drive_list
from ctl.machines import registry as machine_registry
from ctl.manifest.catalog import App, cached
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.env_secrets import read_runtime_env
from ctl.store.secret_file import write_atomic

Log = Callable[[str], None]
SERVICE_ID = "system:libraries"
LOCATIONS = "library-locations.json"
MARKER = ".mu3lab-library"
FOLDER = "mu3lab-libraries"
SOURCES_FILE = "docker-compose.sources.yml"  # the backup service's mounts (ctl/backup/backup_service.py)
HEADROOM = 2 * 1024**3
MOVER = transfer.MOVER  # the file mover's Compose file (ctl/drives/transfer.py)
COPY_TIMEOUT = transfer.COPY_TIMEOUT
SIZES = ("drives", "library-sizes")
SIZE_MAX_AGE = 6 * 3600
LOST = "Its machine was removed. Restore it from a backup."


# One error type for a stopped move or deletion, including a file step that failed (ctl/drives/transfer.py).
LibraryError = transfer.TransferError


@dataclass(frozen=True)
class Library:
    id: str
    title: str
    default: Path
    # The apps that declare it (for media libraries, every app that fills or shows it).
    apps: tuple[str, ...]


# ---------------------------------------------------------------- which libraries, and where


def _installed(app: App, paths: RuntimePaths) -> bool:
    return app.manifest.tier != "optional" or (paths.projects / app.id / "docker-compose.yml").is_file()


def catalog(paths: RuntimePaths | None = None) -> list[Library]:
    """Every library an installed app has, media libraries first (each once, for all its apps)."""
    paths = paths or RuntimePaths()
    media: dict[str, list[str]] = {}
    own: list[Library] = []
    for app in cached().apps:
        if not _installed(app, paths):
            continue
        for folder in app.manifest.media:
            media.setdefault(folder.name, []).append(app.id)
        for spec in app.manifest.libraries:
            data = paths.data / (app.manifest.data_dir or app.id)
            own.append(
                Library(f"{app.id}-{spec.name}", f"{app.manifest.name}: {spec.title}", data / spec.path, (app.id,))
            )
    shared = [
        Library(f"media-{name}", name.replace("-", " ").capitalize(), paths.media / name, tuple(apps))
        for name, apps in sorted(media.items())
    ]
    return own + shared


def _find(library_id: str, paths: RuntimePaths) -> Library:
    found = next((item for item in catalog(paths) if item.id == library_id), None)
    if found is None:
        raise LibraryError("That library is not installed any more.")
    return found


def locations(paths: RuntimePaths | None = None) -> dict[str, dict[str, Any]]:
    """Where each moved library is now, and the old copies kept (``state/library-locations.json``)."""
    paths = paths or RuntimePaths()
    try:
        stored = json.loads((paths.state / LOCATIONS).read_text())
    except (OSError, ValueError):
        return {}
    return (
        {str(key): dict(value) for key, value in stored.items() if isinstance(value, dict)}
        if isinstance(stored, dict)
        else {}
    )


def _save(value: dict[str, dict[str, Any]], paths: RuntimePaths) -> None:
    write_atomic(paths.state / LOCATIONS, json.dumps(value, indent=2, sort_keys=True).encode())


def _machine(library: Library, paths: RuntimePaths) -> machine_registry.Machine | None:
    """The machine holding the library; None is home.

    A library's record names its machine in ``machine``. Records written before Mu3Lab knew about
    machines have none, and a library without a record is at its default place: both are on home.
    A library moves only between drives of one machine, so its old copies are on that machine too.
    """
    machine = (locations(paths).get(library.id) or {}).get("machine")
    return machine_registry.get(str(machine), paths) if machine else None


def _home_id(paths: RuntimePaths) -> str:
    try:
        return machine_registry.home(paths).id
    except LookupError:
        return ""


def _machine_id(record: dict[str, Any], paths: RuntimePaths) -> str:
    """The id of the machine a location record is on (home when it names none)."""
    return str(record.get("machine") or _home_id(paths))


machine_holding = _machine  # the machine a library is on (None: home), for the move job
record_machine = _machine_id  # the id of the machine a location record is on


def _context(library: Library, paths: RuntimePaths) -> str | None:
    """The Docker context of the machine holding the library; None is home."""
    return transfer.context_of(_machine(library, paths))


def current(library: Library, paths: RuntimePaths) -> Path:
    place = locations(paths).get(library.id) or {}
    return Path(place["path"]) if place.get("path") else library.default


def missing(library: Library, paths: RuntimePaths) -> bool:
    """Whether a moved library's drive is gone (its marker is not where it should be)."""
    place = locations(paths).get(library.id) or {}
    if not place.get("path"):
        return False
    if place.get("machine") and _machine_id(place, paths) != _home_id(paths):
        return False  # another machine's drive can't be looked at from here
    try:
        return (Path(place["path"]) / MARKER).read_text().strip() != place.get("marker")
    except OSError:
        return True


def real(path: Path, paths: RuntimePaths | None = None) -> Path:
    """Where a path under a library's default place really is now (the same path if it never moved)."""
    paths = paths or RuntimePaths()
    for library, place in _moved(paths).items():
        inside = _within(path, library.default)
        if inside is not None:
            return place / inside
    return path


# ---------------------------------------------------------------- what each app binds


_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?])([^}]*))?\}")


def _resolve(text: str, env: dict[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name, operator, fallback = match.group(1), match.group(2) or "", match.group(3) or ""
        found = env.get(name)
        if operator.endswith("-") and not found:
            return _resolve(fallback, env)
        return found or ""

    return _VARIABLE.sub(value, text)


def _split(volume: str) -> tuple[str, str, str] | None:
    """``source:target[:mode]`` with ``${...:-a:b}`` in the source kept whole."""
    depth, cut = 0, []
    for index, char in enumerate(volume):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == ":" and depth == 0:
            cut.append(index)
    if not cut:
        return None
    source = volume[: cut[0]]
    target = volume[cut[0] + 1 : cut[1]] if len(cut) > 1 else volume[cut[0] + 1 :]
    mode = volume[cut[1] + 1 :] if len(cut) > 1 else ""
    return source, target, mode


def project_files(project: Path, paths: RuntimePaths | None = None) -> list[Path]:
    """The Compose files that make up a project as it runs, before the libraries override.

    An app with no release record yet runs the build its own machine's graphics card runs.
    """
    files = [project / "docker-compose.yml"]
    mode = compute.recorded_mode(project) or compute.resolved_mode(
        machine_registry.card_of(project.name, paths or RuntimePaths())
    )
    gpu = project / f"docker-compose.{mode}.yml"
    if mode != "cpu" and gpu.is_file():
        files.append(gpu)
    files.extend(option_files(project))
    if (project / SOURCES_FILE).is_file():
        files.append(project / SOURCES_FILE)
    return [path for path in files if path.is_file()]


def binds(project: Path, paths: RuntimePaths | None = None) -> Iterator[tuple[str, Path, str, bool]]:
    """Every host folder a project binds: (service, host path, container path, read-only)."""
    env = {**os.environ, **read_runtime_env(project / ".env")}
    for path in project_files(project, paths):
        try:
            document = yaml.safe_load(path.read_text()) or {}
        except (OSError, yaml.YAMLError):
            continue
        for name, service in (document.get("services") or {}).items():
            for volume in (service or {}).get("volumes") or []:
                if isinstance(volume, dict):
                    if volume.get("type") != "bind" or not volume.get("source"):
                        continue
                    source, target, read_only = (
                        str(volume["source"]),
                        str(volume["target"]),
                        bool(volume.get("read_only")),
                    )
                else:
                    parts = _split(str(volume))
                    if parts is None:
                        continue
                    source, target, mode = parts
                    read_only = "ro" in mode.split(",")
                resolved = _resolve(source, env)
                if not resolved.startswith("/"):
                    continue  # a named volume, or a file next to the project
                yield str(name), Path(os.path.normpath(resolved)), target, read_only


def _within(path: Path, parent: Path) -> Path | None:
    try:
        return path.relative_to(parent)
    except ValueError:
        return None


def _mounts(
    project: Path, moved: dict[Library, Path], paths: RuntimePaths | None = None
) -> dict[str, list[dict[str, Any]]]:
    """The extra binds a project needs so every moved library appears where the app expects it."""
    found: dict[str, dict[str, dict[str, Any]]] = {}
    for service, source, target, read_only in binds(project, paths):
        for library, place in moved.items():
            inside = _within(library.default, source)  # the library, or the library inside this folder
            around = _within(source, library.default)  # a folder inside the library
            if inside is not None:
                where = target if str(inside) == "." else f"{target.rstrip('/')}/{inside}"
                real = place
            elif around is not None:
                where, real = target, place / around
            else:
                continue
            found.setdefault(service, {})[where] = {
                "type": "bind",
                "source": str(real),
                "target": where,
                "read_only": read_only,
                # A missing drive must stop the app, never become an empty folder on the main drive.
                "bind": {"create_host_path": False},
            }
    return {service: [mounts[key] for key in sorted(mounts)] for service, mounts in found.items()}


def _moved(
    paths: RuntimePaths, machine_id: str | None = None, planned: Mapping[str, Path | None] | None = None
) -> dict[Library, Path]:
    """Each library living away from its default place, and where.

    ``machine_id`` keeps only the libraries on that machine: an app binds the folders of its own machine
    (Nextcloud, say, must not bind a drive that another computer has). ``planned`` says where a library
    will be (None: at its default place) before its record is written, so a move can render the app for
    the place the library is going to.
    """
    places = locations(paths)
    found: dict[Library, Path] = {}
    for library in catalog(paths):
        if planned is not None and library.id in planned:
            place = planned[library.id]
            if place is not None and place != library.default:
                found[library] = place
            continue
        record = places.get(library.id) or {}
        if record.get("path") and (machine_id is None or _machine_id(record, paths) == machine_id):
            found[library] = Path(record["path"])
    return found


def _project_machine(project: Path, paths: RuntimePaths) -> str:
    try:
        return machine_registry.machine_of(project.name, paths).id
    except LookupError:
        return _home_id(paths)


def write_override(
    project: Path,
    paths: RuntimePaths | None = None,
    *,
    machine_id: str | None = None,
    planned: Mapping[str, Path | None] | None = None,
) -> bool:
    """Write (or remove) the project's libraries override; True when it changed.

    Only libraries on the project's machine are bound (``machine_id``, or the machine its app runs on).
    """
    paths = paths or RuntimePaths()
    target = project / LIBRARIES_FILE
    here = machine_id if machine_id is not None else _project_machine(project, paths)
    moved = _moved(paths, here, planned)
    mounts = _mounts(project, moved, paths) if (project / "docker-compose.yml").is_file() else {}
    before = target.read_text() if target.is_file() else ""
    if not mounts:
        target.unlink(missing_ok=True)
        return bool(before)
    text = (
        "# Written by Mu3Lab (ctl/drives/libraries.py): libraries moved to another drive, bound where\n"
        "# this app's own files expect them.\n"
        + yaml.safe_dump({"services": {name: {"volumes": mounts[name]} for name in sorted(mounts)}}, sort_keys=False)
    )
    if text == before:
        return False
    write_atomic(target, text.encode())
    target.chmod(0o640)
    return True


def write_all(paths: RuntimePaths | None = None) -> list[str]:
    """Every installed project's override brought up to date (and sent to the machine its app runs on); returns the projects that changed."""
    paths = paths or RuntimePaths()
    if not paths.projects.is_dir():
        return []
    changed = [
        project.name
        for project in sorted(paths.projects.iterdir())
        if project.is_dir() and write_override(project, paths)
    ]
    for name in changed:
        try:
            agent_client.sync_project(name, paths)  # nothing for an app on home
        except agent_client.MachineUnreachable as exc:
            raise LibraryError(str(exc)) from exc
        except agent_client.MachineAsleep as exc:
            raise LibraryError(f"{exc} Wake it first.") from exc
    return changed


def users(library: Library, paths: RuntimePaths) -> list[str]:
    """The installed projects that bind this library (or a folder around or inside it)."""
    found = []
    for project in sorted(paths.projects.iterdir()) if paths.projects.is_dir() else []:
        if not (project / "docker-compose.yml").is_file():
            continue
        for _service, source, _target, _read_only in binds(project, paths):
            if _within(library.default, source) is not None or _within(source, library.default) is not None:
                found.append(project.name)
                break
    return found


def apps_of(library_id: str, paths: RuntimePaths | None = None) -> set[str]:
    """The projects a job on this library may stop and start."""
    paths = paths or RuntimePaths()
    return set(users(_find(library_id, paths), paths))


# ---------------------------------------------------------------- root file work


def size(folder: Path, log: Log = lambda _line: None, *, context: str | None = None) -> int:
    """Bytes in a folder on the ``context`` machine, counted as root (apps' files are not the desktop user's to read)."""
    if context is not None:
        return transfer.size(folder, log, context=context) or 0  # the folder is on another machine's disk
    if not folder.is_dir():
        return 0
    output = transfer.mover(["du -sb /in | cut -f1"], [(folder, "/in", True)], log, shell=True, context=context)
    lines = [line for line in output.strip().splitlines() if line.strip().isdigit()]
    return int(lines[-1]) if lines else 0


def sizes(paths: RuntimePaths | None = None, *, fresh: bool = False) -> dict[str, int]:
    """Each library's size where it is now; counted at most every few hours unless ``fresh``."""
    paths = paths or RuntimePaths()
    cached_sizes = records.get(*SIZES, paths)
    if not fresh and time.time() - float(cached_sizes.get("at") or 0) < SIZE_MAX_AGE:
        return {key: int(value) for key, value in (cached_sizes.get("bytes") or {}).items()}
    measured = {}
    for library in catalog(paths):
        if not missing(library, paths):
            measured[library.id] = size(current(library, paths), context=_context(library, paths))
    records.put(*SIZES, {"at": time.time(), "bytes": measured}, paths)
    return measured


# ---------------------------------------------------------------- moving


def _running(state: ControlState | None, app_id: str) -> bool:
    installation = state.installation(app_id) if state else None
    return bool(installation and installation.get("state") in {"running", "degraded"})


def _drives_on(machine: machine_registry.Machine | None, paths: RuntimePaths) -> list[dict[str, Any]]:
    """The drives of the machine a library is on, as Settings > Storage lists them (asked of its agent now)."""
    if machine is None or machine.is_home:
        return storage.drives(paths)
    if machine.state != "on":
        raise LibraryError(f"{machine.name} isn't available ({machine.state.replace('_', ' ')}). Wake it first.")
    try:
        return drive_list.as_storage(drive_list.of_machine(machine, paths, live=True))
    except agent_client.MachineUnreachable as exc:
        raise LibraryError(str(exc)) from exc


def destination(library: Library, drive: dict[str, Any]) -> Path:
    if drive["id"] == storage.MAIN:
        return library.default
    return Path(str(drive["path"])) / FOLDER / library.id


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def move(library_id: str, drive_id: str, root: Path, log: Log, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Move one library to a drive; returns where it went and how much was copied."""
    from ctl.catalog.registry import load
    from ctl.lifecycle import app_control

    paths = paths or RuntimePaths()
    library = _find(library_id, paths)
    if missing(library, paths):
        raise LibraryError(f"{library.title} is on a drive that is not connected. Connect it first.")
    machine = _machine(library, paths)
    available = _drives_on(machine, paths)
    drive = next((item for item in available if item["id"] == drive_id), None)
    if drive is None:
        raise LibraryError("That drive is not connected.")
    if drive.get("problem") or drive.get("state") != "ok":
        raise LibraryError(drive.get("problem") or "That drive can't be used right now.")
    old, new = current(library, paths), destination(library, drive)
    if new == old:
        raise LibraryError(f"{library.title} is already on {drive['name']}.")
    context = _context(library, paths)
    needed = int(size(old, log, context=context) * 1.05) + HEADROOM - size(new, log, context=context)
    if int(drive.get("free_bytes") or 0) < needed:
        raise LibraryError(
            f"{drive['name']} has {int(drive['free_bytes']) / 1e9:.0f} GB free; {library.title} needs about "
            f"{needed / 1e9:.0f} GB more there."
        )
    # The drive's own marker stays with the drive: never copied, never deleted at the destination.
    keep = (f"/{MARKER}",)
    where_from, where_to = transfer.Endpoint(machine, old), transfer.Endpoint(machine, new)
    log(f"Copying {library.title} to {drive['name']} while its apps keep working. This can take a while.")
    transfer.copy(where_from, where_to, log, final=False, exclude=keep)
    checked = transfer.check(where_from, where_to, log, exclude=keep)

    registry = load()
    on_machine = _machine_id(locations(paths).get(library.id) or {}, paths)  # apps on other machines don't bind it
    affected = [
        registry.get(app_id)
        for app_id in users(library, paths)
        if app_id in registry.catalog and _project_machine(paths.projects / app_id, paths) == on_machine
    ]
    state = ControlState.runtime(paths)
    running = [service for service in affected if _running(state, service.id)]
    before = locations(paths)
    places = json.loads(json.dumps(before))
    switched = False
    try:
        for service in running:
            log(f"Stopping {service.name} for the last copy.")
            app_control.stop(service, root, log)
        transfer.copy(where_from, where_to, log, final=True, exclude=keep)
        changed = transfer.compare(where_from, where_to, log, exclude=keep, since=checked)
        if changed:
            raise LibraryError(
                f"The copy does not match the original ({len(changed)} differences); nothing was switched."
            )
        if new == library.default:
            # Back at its default place: only its old copies and its machine are left to record.
            places[library.id] = {
                key: value for key, value in places.get(library.id, {}).items() if key in {"machine", "old"}
            }
        else:
            marker = mark(new, log, context=context)
            places[library.id] = {
                **places.get(library.id, {}),
                "path": str(new),
                "drive": drive["id"],
                "drive_name": drive["name"],
                "marker": marker,
                "moved_at": _stamp(),
            }
        kept = [item for item in places.get(library.id, {}).get("old", []) if item.get("path") != str(new)]
        kept.append({"path": str(old), "drive_name": _drive_name(old, available), "moved_at": _stamp()})
        if library.id in places:
            places[library.id]["old"] = kept
        else:
            places[library.id] = {"old": kept}
        _save(places, paths)
        switched = True
        log("Pointing its apps at the new place.")
        write_all(paths)
    except BaseException as exc:
        if isinstance(exc, job_guard.JobInterrupted) and exc.reason != job_guard.CANCELLED:
            raise  # another worker owns the job now and decides
        with job_guard.uncancellable():  # a pause too: the apps come back before the job ends
            if switched:
                log("Going back to the library in its old place.")
                _save(before, paths)
                try:
                    write_all(paths)
                except LibraryError as again:
                    log(f"The old place could not be sent to its machine: {again}")
            for service in running:
                app_control.start(service, root, log)
        if isinstance(exc, (app_control.StopFailed, OSError)):
            raise LibraryError(str(exc)) from exc
        raise
    for service in running:
        log(f"Starting {service.name}.")
        healthy, why = app_control.start(service, root, log)
        if not healthy:
            log(f"{service.name} did not start yet: {why}")
    records.delete(*SIZES, paths)
    return {"title": library.title, "drive": drive["name"], "path": str(new)}


def mark(folder: Path, log: Log, *, context: str | None = None) -> str:
    """Write a new marker into a moved library's folder, on the ``context`` machine; returns it."""
    marker = secrets.token_hex(16)
    transfer.mover(
        [f"printf '%s\\n' '{marker}' > /to/{MARKER}"], [(folder, "/to", False)], log, shell=True, context=context
    )
    return marker


def save(places: dict[str, dict[str, Any]], paths: RuntimePaths | None = None) -> None:
    """Write the location records (a move to another machine writes them itself, at its switch)."""
    _save(places, paths or RuntimePaths())
    records.delete(*SIZES, paths or RuntimePaths())


def relocate(
    places: dict[str, dict[str, Any]],
    library: Library,
    *,
    source: machine_registry.Machine,
    old: Path,
    target: machine_registry.Machine,
    new: Path,
    drive: dict[str, Any],
    marker: str,
) -> None:
    """Change the records in ``places`` for a library that moved to another machine; the caller saves them.

    The library's record names the target machine (none for home) and, when it isn't at its default
    place there, the folder, drive and marker. The folder it left becomes an old copy on the machine
    it was on: kept for two weeks, like one left by a move between drives. An old copy
    already on the target at the folder the library moved into is the library again, so it goes.
    """
    before = places.get(library.id, {})
    left = str(before.get("machine") or source.id)
    kept = [
        {**item, "machine": str(item.get("machine") or left)}
        for item in before.get("old", [])
        if not (str(item.get("machine") or left) == target.id and item.get("path") == str(new))
        and not (str(item.get("machine") or left) == source.id and item.get("path") == str(old))
    ]
    kept.append(
        {
            "path": str(old),
            "drive_name": str(before.get("drive_name") or "the main drive"),
            "machine": source.id,
            "moved_at": _stamp(),
        }
    )
    record: dict[str, Any] = {"old": kept}
    if not target.is_home:
        record["machine"] = target.id
    if new != library.default:
        record |= {
            "path": str(new),
            "drive": drive["id"],
            "drive_name": drive["name"],
            "marker": marker,
            "moved_at": _stamp(),
        }
    places[library.id] = record


def _drive_name(folder: Path, drives: list[dict[str, Any]]) -> str:
    best = ("", 0)
    for drive in drives:
        mount = str(drive.get("mount") or drive.get("path") or "")
        if mount and (str(folder) == mount or str(folder).startswith(mount.rstrip("/") + "/")) and len(mount) > best[1]:
            best = (str(drive["name"]), len(mount))
    return best[0] or "the main drive"


def delete_old(library_id: str, old_path: str, log: Log, paths: RuntimePaths | None = None) -> None:
    """Delete an old copy kept after a move. Never the library in use, never anything else."""
    paths = paths or RuntimePaths()
    library = _find(library_id, paths)
    places = locations(paths)
    kept = places.get(library_id, {}).get("old", [])
    found = next((item for item in kept if item.get("path") == old_path), None)
    if found is None:
        raise LibraryError("That old copy is not on Mu3Lab's list.")
    folder = Path(old_path)
    # An old copy is on the machine it was left on, which may not be where the library is now.
    holder = machine_registry.get(str(found["machine"]), paths) if found.get("machine") else _machine(library, paths)
    here = _machine_id(places.get(library_id, {}), paths)
    if folder == current(library, paths) and (holder is None or holder.id == here):
        raise LibraryError("That is where the library is now; it can't be deleted.")
    if holder is not None and not holder.is_home and holder.state != "on":
        raise LibraryError(f"{holder.name} isn't available ({holder.state.replace('_', ' ')}). Wake it first.")
    context = transfer.context_of(holder)
    present = folder.is_dir() if context is None else transfer.size(folder, log, context=context) is not None
    if present:
        log(f"Deleting the old copy of {library.title} in {folder}.")
        # Its contents go; the folder itself stays when it is the library's default place, as the
        # point the apps' own files bind it at.
        command = (
            "find /old -mindepth 1 -delete"
            if folder == library.default
            else "rm -rf /old/* /old/.[!.]* /old/..?* 2>/dev/null; true"
        )
        transfer.mover([command], [(folder, "/old", False)], log, shell=True, timeout=COPY_TIMEOUT, context=context)
        if folder != library.default:
            transfer.mover(
                [f"rmdir /parent/{shlex.quote(folder.name)} 2>/dev/null; true"],
                [(folder.parent, "/parent", False)],
                log,
                shell=True,
                context=context,
            )
    places[library_id]["old"] = [item for item in kept if item.get("path") != old_path]
    # A record left with nothing but its machine still says where the library is.
    if not any(places[library_id].get(key) for key in ("old", "path", "machine")):
        places.pop(library_id)
    _save(places, paths)
    records.delete(*SIZES, paths)


def send_home(machine_id: str, log: Log, paths: RuntimePaths | None = None) -> list[str]:
    """A machine was forgotten: each media library on it goes back to home's own folder, marked as lost.

    The record then names no machine and no place, so the library is at its default folder on home
    (the one a fresh install uses) and ``lost_from`` says it needs a restore from a backup. Old
    copies on the forgotten machine are dropped with it. Returns the libraries' ids.
    """
    paths = paths or RuntimePaths()
    places = locations(paths)
    sent = []
    for library_id, record in sorted(places.items()):
        if not library_id.startswith("media-") or _machine_id(record, paths) != machine_id:
            continue
        kept = [item for item in record.get("old", []) if str(item.get("machine") or machine_id) != machine_id]
        places[library_id] = {"lost_from": machine_id} | ({"old": kept} if kept else {})
        sent.append(library_id)
        log(
            f"{library_id.removeprefix('media-').replace('-', ' ').capitalize()} goes back to home, empty, until it is restored."
        )
    if sent:
        save(places, paths)
        try:
            write_all(paths)  # the apps bind home's folder again
        except LibraryError as exc:
            log(f"Some apps still point at the old place until they next start: {exc}")
    return sent


def _lost_record(library_id: str, paths: RuntimePaths) -> dict[str, Any]:
    record = locations(paths).get(library_id) or {}
    if not record.get("lost_from"):
        raise LibraryError("That library doesn't need a restore.")
    return record


def lost_backup(library_id: str, log: Log = lambda _line: None, paths: RuntimePaths | None = None) -> dict | None:
    """The newest complete ``media`` backup made on the library's lost machine that holds its folder, or None."""
    from ctl.backup import backups

    paths = paths or RuntimePaths()
    lost_from = str(_lost_record(library_id, paths)["lost_from"])
    name = library_id.removeprefix("media-")
    try:
        found = backups.snapshots(backups.MEDIA_SOURCE, log, paths)
    except backups.BackupError as exc:
        raise LibraryError(str(exc)) from exc
    return next(
        (
            item
            for item in found
            if item["machine_id"] == lost_from and item["complete"] and f"/data/{name}" in item["paths"]
        ),
        None,
    )


def _clear_lost(library_id: str, paths: RuntimePaths) -> None:
    places = locations(paths)
    places[library_id].pop("lost_from", None)
    if not places[library_id]:
        places.pop(library_id)
    save(places, paths)


def restore_lost(library_id: str, log: Log, paths: RuntimePaths | None = None) -> str:
    """Restore a library from its lost machine's newest media backup into home's folder; returns a sentence."""
    from ctl.backup import backups

    paths = paths or RuntimePaths()
    snapshot = lost_backup(library_id, log, paths)
    if snapshot is None:
        raise LibraryError("There is no backup of this library from its old computer. Start it empty instead.")
    name = library_id.removeprefix("media-")
    log(f"Restoring {name} from the backup of {snapshot['time']}.")
    try:
        backups.restore_folder(str(snapshot["id"]), name, paths.media / name, log, paths)
    except backups.BackupError as exc:
        raise LibraryError(str(exc)) from exc
    _clear_lost(library_id, paths)
    return f"{name.replace('-', ' ').capitalize()} is restored from the backup of {snapshot['time'][:10]}."


def start_empty(library_id: str, paths: RuntimePaths | None = None) -> str:
    """Give up on restoring a lost library: it stays as it is on home, empty or as filled since."""
    paths = paths or RuntimePaths()
    _lost_record(library_id, paths)
    _clear_lost(library_id, paths)
    return "The library starts empty."


def _where_old(item: dict[str, Any], paths: RuntimePaths) -> str:
    """An old copy's drive, with its machine when that isn't home."""
    drive = str(item.get("drive_name") or "")
    try:
        holder = machine_registry.get(str(item["machine"]), paths) if item.get("machine") else None
    except LookupError:
        return drive
    return f"{drive} on {holder.name}".strip() if holder is not None and not holder.is_home else drive


def overview(paths: RuntimePaths | None = None, machine_id: str | None = None) -> list[dict[str, Any]]:
    """Settings > Storage: each library, where it is, its size, its apps and any old copies.

    ``machine_id`` keeps only the libraries on that machine (the home machine's id for home).
    """
    from ctl.catalog.registry import load

    paths = paths or RuntimePaths()
    names = {service.id: service.name for service in load().services}
    places = locations(paths)
    measured = records.get(*SIZES, paths).get("bytes") or {}
    found = []
    for library in catalog(paths):
        place = places.get(library.id) or {}
        if machine_id is not None and _machine_id(place, paths) != machine_id:
            continue
        found.append(
            {
                "id": library.id,
                "title": library.title,
                "drive": str(place.get("drive") or storage.MAIN) if place.get("path") else storage.MAIN,
                "drive_name": str(place.get("drive_name") or "") if place.get("path") else "",
                "path": str(current(library, paths)),
                "missing": missing(library, paths),
                "attention": LOST if place.get("lost_from") else "",
                "bytes": int(measured.get(library.id) or 0),
                "apps": [names.get(app_id, app_id) for app_id in library.apps],
                "old": [
                    {
                        "path": str(item["path"]),
                        "drive_name": _where_old(item, paths),
                        "moved_at": str(item.get("moved_at") or ""),
                    }
                    for item in place.get("old", [])
                ],
            }
        )
    return found


def execute_claimed(store, job: dict, worker_id: str, root: Path) -> None:
    """Settings > Storage: move a library, or delete an old copy."""
    from ctl.tasks.jobs import job_params, redact

    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    params = job_params(job)
    action = str(job.get("action") or "")
    log = lambda line: store.append_event(job_id, "log", line)  # noqa: E731
    store.transition(job_id, "running", actor=actor, detail="Working on a library.", step_id=action)
    try:
        if action == "move":
            done = move(str(params.get("library") or ""), str(params.get("drive") or ""), root, log)
            detail = f"{done['title']} is on {done['drive']} now. Its old copy is kept for two weeks."
        elif action == "delete-old":
            delete_old(str(params.get("library") or ""), str(params.get("path") or ""), log)
            detail = "The old copy is deleted."
        elif action == "restore-lost":
            detail = restore_lost(str(params.get("library") or ""), log)
        elif action == "start-empty":
            detail = start_empty(str(params.get("library") or ""))
        else:
            raise LibraryError("Unknown library action.")
    except (LibraryError, OSError) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="library_failed")
        return
    from ctl.status import resource_usage

    resource_usage.disk_stale.set()
    store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
