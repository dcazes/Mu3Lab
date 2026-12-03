"""Big libraries on any drive: Immich's photos, the media libraries, Nextcloud's files.

A library has a default place (under ``/srv/mu3lab/data`` or ``/srv/mu3lab/media``) and may live
on another drive instead. Apps never learn the new place from their own settings: Mu3Lab writes
one override per app project (``docker-compose.libraries.yml``) that binds the library's real
folder wherever the app's own files bind its default place, or a folder around it. So Immich,
Jellyfin, qBittorrent, Nextcloud and the backup service see the same paths as before, and the
backups keep each library under the same name, so its history carries on.

Moving copies the library while its apps keep working, stops them for a last copy, compares the
two copies byte for byte, and only then switches. The old copy stays until an administrator
deletes it. Each moved library holds a marker file; the override binds with ``create_host_path``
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
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ctl.drives import storage
from ctl.engine.compose import LIBRARIES_FILE, option_files
from ctl.host import actions, compute
from ctl.host.runtime import RuntimePaths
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
MOVER = Path(__file__).resolve().parents[2] / "platform" / "file-mover" / "docker-compose.yml"
SOURCES_FILE = "docker-compose.sources.yml"  # the backup service's mounts (ctl/backup/backup_service.py)
HEADROOM = 2 * 1024**3
COPY_TIMEOUT = 24 * 3600
SIZES = ("drives", "library-sizes")
SIZE_MAX_AGE = 6 * 3600


class LibraryError(RuntimeError):
    """A move or deletion stopped; the message is safe to show."""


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


def _context(library: Library, paths: RuntimePaths) -> str | None:
    """The Docker context of the machine holding the library; None is home.

    A library's record names its machine in ``machine``. Records written before Mu3Lab knew about
    machines have none, and a library without a record is at its default place: both are on home.
    A library moves only between drives of one machine, so its old copies are on that machine too.
    """
    machine = (locations(paths).get(library.id) or {}).get("machine")
    return machine_registry.get(str(machine), paths).context if machine else None


def current(library: Library, paths: RuntimePaths) -> Path:
    place = locations(paths).get(library.id) or {}
    return Path(place["path"]) if place.get("path") else library.default


def missing(library: Library, paths: RuntimePaths) -> bool:
    """Whether a moved library's drive is gone (its marker is not where it should be)."""
    place = locations(paths).get(library.id) or {}
    if not place.get("path"):
        return False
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


def _moved(paths: RuntimePaths) -> dict[Library, Path]:
    places = locations(paths)
    return {
        library: Path(places[library.id]["path"])
        for library in catalog(paths)
        if places.get(library.id, {}).get("path")
    }


def write_override(project: Path, paths: RuntimePaths | None = None) -> bool:
    """Write (or remove) the project's libraries override; True when it changed."""
    paths = paths or RuntimePaths()
    target = project / LIBRARIES_FILE
    mounts = _mounts(project, _moved(paths), paths) if (project / "docker-compose.yml").is_file() else {}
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
    """Every installed project's override brought up to date; returns the projects that changed."""
    paths = paths or RuntimePaths()
    if not paths.projects.is_dir():
        return []
    return [
        project.name
        for project in sorted(paths.projects.iterdir())
        if project.is_dir() and write_override(project, paths)
    ]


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


# ---------------------------------------------------------------- root file work


def _mover(
    arguments: list[str],
    mounts: list[tuple[Path, str, bool]],
    log: Log,
    *,
    shell: bool = False,
    timeout: int = 600,
    context: str | None = None,
) -> str:
    """One step as root in the file mover on the ``context`` machine, seeing only ``mounts``, with no network."""
    command = ["docker", "compose", "-f", str(MOVER), "run", "--rm", "--no-deps"]
    if shell:
        command.extend(["--entrypoint", "sh"])
    for source, target, read_only in mounts:
        command.extend(["-v", f"{source}:{target}{':ro' if read_only else ''}"])
    command.extend(["mover", *(["-c", arguments[0]] if shell else arguments)])
    rc, output = actions.docker_cmd_stream(command, log, timeout=timeout, context=context)
    if rc:
        raise LibraryError(f"A file step failed: {output.strip()[-400:]}")
    return output


def size(folder: Path, log: Log = lambda _line: None, *, context: str | None = None) -> int:
    """Bytes in a folder on the ``context`` machine, counted as root (apps' files are not the desktop user's to read)."""
    if not folder.is_dir():
        return 0
    output = _mover(["du -sb /in | cut -f1"], [(folder, "/in", True)], log, shell=True, context=context)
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


def _destination(library: Library, drive: dict[str, Any]) -> Path:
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
    drive = next((item for item in storage.drives(paths) if item["id"] == drive_id), None)
    if drive is None:
        raise LibraryError("That drive is not connected.")
    if drive.get("problem") or drive.get("state") != "ok":
        raise LibraryError(drive.get("problem") or "That drive can't be used right now.")
    old, new = current(library, paths), _destination(library, drive)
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
    copy = ["-aHAX", "--numeric-ids", "--delete", f"--exclude=/{MARKER}", "/from/", "/to/"]
    mounts = [(old, "/from", True), (new.parent, "/parent", False)]
    _mover([f"mkdir -p '/parent/{new.name}'"], mounts[1:], log, shell=True, context=context)
    mounts = [(old, "/from", True), (new, "/to", False)]
    log(f"Copying {library.title} to {drive['name']} while its apps keep working. This can take a while.")
    _mover(copy, mounts, log, timeout=COPY_TIMEOUT, context=context)

    registry = load()
    affected = [registry.get(app_id) for app_id in users(library, paths) if app_id in registry.catalog]
    state = ControlState.runtime(paths)
    running = [service for service in affected if _running(state, service.id)]
    for service in running:
        log(f"Stopping {service.name} for the last copy.")
        try:
            app_control.stop(service, root, log)
        except app_control.StopFailed as exc:
            for started in running:
                app_control.start(started, root, log)
            raise LibraryError(str(exc)) from exc
    before = locations(paths)
    places = json.loads(json.dumps(before))
    switched = False
    try:
        log("Copying what changed meanwhile.")
        _mover(copy, mounts, log, timeout=COPY_TIMEOUT, context=context)
        log("Comparing every file of the copy with the original, byte for byte. This reads both copies.")
        differences = _mover(
            ["-aHAX", "--numeric-ids", "--delete", "--checksum", "--dry-run", "--itemize-changes", *copy[-3:]],
            mounts,
            log,
            timeout=COPY_TIMEOUT,
            context=context,
        )
        # rsync's itemized lines (">fc......... name", "*deleting name"): any at all is a difference.
        changed = [line for line in differences.splitlines() if re.match(r"^[<>ch.*][fdLDS]", line)]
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
            marker = secrets.token_hex(16)
            _mover(
                [f"printf '%s\\n' '{marker}' > /to/{MARKER}"], [(new, "/to", False)], log, shell=True, context=context
            )
            places[library.id] = {
                **places.get(library.id, {}),
                "path": str(new),
                "drive": drive["id"],
                "drive_name": drive["name"],
                "marker": marker,
                "moved_at": _stamp(),
            }
        kept = [item for item in places.get(library.id, {}).get("old", []) if item.get("path") != str(new)]
        kept.append({"path": str(old), "drive_name": _drive_name(old, paths), "moved_at": _stamp()})
        if library.id in places:
            places[library.id]["old"] = kept
        else:
            places[library.id] = {"old": kept}
        _save(places, paths)
        switched = True
        log("Pointing its apps at the new place.")
        write_all(paths)
    except (LibraryError, OSError) as exc:
        if switched:
            log("Going back to the library in its old place.")
            _save(before, paths)
            write_all(paths)
        for service in running:
            app_control.start(service, root, log)
        raise LibraryError(str(exc)) from exc
    for service in running:
        log(f"Starting {service.name}.")
        healthy, why = app_control.start(service, root, log)
        if not healthy:
            log(f"{service.name} did not start yet: {why}")
    records.delete(*SIZES, paths)
    return {"title": library.title, "drive": drive["name"], "path": str(new)}


def _drive_name(folder: Path, paths: RuntimePaths) -> str:
    best = ("", 0)
    for drive in storage.drives(paths):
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
    if not any(item.get("path") == old_path for item in kept):
        raise LibraryError("That old copy is not on Mu3Lab's list.")
    folder = Path(old_path)
    if folder == current(library, paths):
        raise LibraryError("That is where the library is now; it can't be deleted.")
    context = _context(library, paths)
    if folder.is_dir():
        log(f"Deleting the old copy of {library.title} in {folder}.")
        # Its contents go; the folder itself stays when it is the library's default place, as the
        # point the apps' own files bind it at.
        command = (
            "find /old -mindepth 1 -delete"
            if folder == library.default
            else "rm -rf /old/* /old/.[!.]* /old/..?* 2>/dev/null; true"
        )
        _mover([command], [(folder, "/old", False)], log, shell=True, timeout=COPY_TIMEOUT, context=context)
        if folder != library.default:
            _mover(
                [f"rmdir '/parent/{folder.name}' 2>/dev/null; true"],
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


def overview(paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """Settings > Storage: each library, where it is, its size, its apps and any old copies."""
    from ctl.catalog.registry import load

    paths = paths or RuntimePaths()
    names = {service.id: service.name for service in load().services}
    places = locations(paths)
    measured = records.get(*SIZES, paths).get("bytes") or {}
    found = []
    for library in catalog(paths):
        place = places.get(library.id) or {}
        found.append(
            {
                "id": library.id,
                "title": library.title,
                "drive": str(place.get("drive") or storage.MAIN) if place.get("path") else storage.MAIN,
                "drive_name": str(place.get("drive_name") or "") if place.get("path") else "",
                "path": str(current(library, paths)),
                "missing": missing(library, paths),
                "bytes": int(measured.get(library.id) or 0),
                "apps": [names.get(app_id, app_id) for app_id in library.apps],
                "old": [
                    {
                        "path": str(item["path"]),
                        "drive_name": str(item.get("drive_name") or ""),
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
            detail = f"{done['title']} is on {done['drive']} now. Its old copy is kept until you delete it."
        elif action == "delete-old":
            delete_old(str(params.get("library") or ""), str(params.get("path") or ""), log)
            detail = "The old copy is deleted."
        else:
            raise LibraryError("Unknown library action.")
    except (LibraryError, OSError) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="library_failed")
        return
    from ctl.status import resource_usage

    resource_usage.disk_stale.set()
    store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
