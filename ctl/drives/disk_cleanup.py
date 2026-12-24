"""Free the disk that removed apps and old app versions still hold, by itself.

``ctl.status.resource_usage`` runs it once a day, after jobs that add or remove an app, and as soon
as another machine becomes home; for home and for every other machine that is on. Only what Mu3Lab's
own records say it put there is ever removed:

- **Removed apps:** Compose projects under Mu3Lab's projects folder whose app
  is no longer in the catalog. Their containers and images go at once. Their data goes
  ``REMOVED_DAYS`` after administrators were told (an alert), only when a complete backup holds
  it, and not when someone chose Keep; their project folders go with the last of it. The
  containers of chat connectors whose app is not installed go too, and their
  folders once the app's data is gone (nothing is left for their logins to open).
- **Old versions:** images of releases an app ran before, and images the
  catalog declares that nothing here runs (another compute variant, an app
  that was never finished). Only each app's current release stays, on the machine that runs the
  app: going back to an older one downloads it again by its pinned digest.
- **Apps that moved:** the stopped containers and the images left on the machine an app moved
  from, once the old copy of its data there is gone (``ctl.machines.old_copies``).
- **Settings nobody reads:** the previous project folders kept while a new one is put in place, and
  the backup service's caches and logs inside Mu3Lab's own set-aside settings. The settings stay.
- **Build cache:** what Docker keeps from building images (the chat connectors, the
  voice assistant). Docker's own clean-up keeps up to a tenth of the disk, so Mu3Lab
  clears all of it here and after each job that may have built something. Running apps
  never need it; the next build of an image only takes longer. Mu3Lab's server is
  dedicated to it, so this includes builds made by hand.

- **Retired features:** files Mu3Lab downloaded for a feature it no longer has (the
  voice assistant's full-duplex model). They are downloads, never anyone's data, so they
  go without asking.

Images Mu3Lab never recorded (anything the owner pulled or runs themselves)
and the helper images Mu3Lab runs one-off commands in are never touched.
Nothing is removed while a job runs or an app is downloading.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from ctl.host import process
from ctl.host.actions import docker_argv
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry as machines

SERVICE_ID = "system:cleanup"
# How long the data of an app Mu3Lab no longer offers stays after administrators were told.
REMOVED_DAYS = 30
REMOVED: tuple[str, str] = (
    "cleanup",
    "removed-data",
)  # records: each removed app's data folder, since when, and whether to keep it
CORE_IMAGES = ("cleanup", "core-images")  # records: every image the core apps were seen to use
# Leftovers inside a machine's runtime root that nothing reads again. ``state`` itself and ``state.incoming`` are in use.
LEFTOVERS = (
    "projects/*.previous",
    *(
        f"{folder}/{cache}"
        for folder in ("state.diverged-*", "state.failed-home-*", "state.previous-home")
        for cache in ("kopia/cache", "kopia/logs", "kopia-server")
    ),
)
# Folders under the runtime root of features Mu3Lab no longer has.
# data/livekit held only the full-duplex voice model (removed 2026-11-03), and projects/livekit/duplex its server.
RETIRED = ("data/livekit", "projects/livekit/duplex")
# Its server's image, built here; listed so the old-versions sweep removes it.
RETIRED_IMAGES = frozenset({"mu3lab/minicpm-omni:local"})
Log = Callable[[str], None]


def identity(reference: str) -> str:
    """An image's digest when pinned (Docker's image ID), else its normalised name."""
    name, _, digest = reference.partition("@")
    for prefix in ("docker.io/", "library/"):
        name = name.removeprefix(prefix)
    return digest or name


def _images_in(folder: Path) -> set[str]:
    from ctl.lifecycle.app_releases import compose_images

    return {identity(image) for path in folder.glob("docker-compose*.yml") for image in compose_images(path).values()}


def removed_projects(registry, paths: RuntimePaths) -> list[Path]:
    """Project folders of apps (or connectors) no longer in the catalog."""
    from ctl.chat.mcp_catalog import load as load_connectors
    from ctl.status.resource_usage import PLATFORM_PROJECTS

    known = {service.id for service in registry.services} | PLATFORM_PROJECTS
    known |= {f"mcp-{server.id}" for server in load_connectors(registry)}
    if not paths.projects.is_dir():
        return []
    return sorted(
        folder
        for folder in paths.projects.iterdir()
        # Another machine's link, relay and backup client (named after it) are Mu3Lab's own, not leftovers.
        # One person's copy of a connector ("mcp-<connector>--<person>") belongs to that connector.
        if folder.is_dir()
        and folder.name.partition("--")[0] not in known
        and machines.per_machine_folder(folder.name) is None
    )


def idle_connectors(registry, paths: RuntimePaths) -> list[Path]:
    """Chat connector projects whose app is not installed; until 2026-11-04 uninstalling only stopped them.

    Their containers go like a removed app's; their folders stay, holding the credentials a
    reinstall of an app whose data was kept uses again.
    """
    from ctl.chat.mcp_catalog import load as load_connectors

    return sorted(
        project
        for server in load_connectors(registry)
        if (project := paths.projects / f"mcp-{server.id}").is_dir()
        and not (paths.projects / server.service_id / "docker-compose.yml").is_file()
    )


def forgotten_connectors(registry, root: Path, paths: RuntimePaths) -> list[Path]:
    """Idle connector projects whose app left no data: the credentials they hold open nothing now."""
    from ctl.chat.mcp_catalog import load as load_connectors
    from ctl.lifecycle.uninstall import data_directories

    apps = {server.id: server.service_id for server in load_connectors(registry)}
    return [
        project
        for project in idle_connectors(registry, paths)
        if not any(
            folder.exists()
            for folder in data_directories(registry.get(apps[project.name.removeprefix("mcp-")]), root, paths=paths)
        )
    ]


def _helpers(root: Path) -> set[str]:
    """Images Mu3Lab runs one-off commands in (backups, dashboard builds, moving files, photo imports).

    No container keeps them in use between runs, and the file mover's and the photo importer's are built here:
    removed, they can't be downloaded again.
    """
    from ctl.backup.backups import KOPIA_IMAGE
    from ctl.updates.dashboard_build import NODE_IMAGE

    built = _images_in(root / "platform" / "file-mover") | _images_in(root / "platform" / "photo-import")
    return {identity(KOPIA_IMAGE), identity(NODE_IMAGE)} | built


def _declared(root: Path) -> set[str]:
    """Every image the checkout declares, for every app and compute variant."""
    found: set[str] = set()
    for base in ("apps", "platform"):
        for folder in {path.parent for path in root.glob(f"{base}/**/docker-compose*.yml")}:
            found |= _images_in(folder)
    return found


def _on(app_id: str, machine: machines.Machine | None, paths: RuntimePaths) -> bool:
    """Whether an app's program belongs on a machine: it runs there, or a move's old copy is still there."""
    from ctl.store.control_state import ControlState

    state = ControlState.runtime(paths)
    if state is None or not (machine or state.placements()):
        return machine is None
    here = (machine or machines.home(paths)).id
    return state.app_machine(app_id) == here or state.old_copies().get(app_id, {}).get("machine") == here


def _releases(
    registry, root: Path, paths: RuntimePaths, machine: machines.Machine | None = None
) -> tuple[set[str], set[str]]:
    """Images of every release apps ran, and of the current release of each app that belongs on the machine."""
    from ctl.lifecycle import app_releases
    from ctl.store import records

    ran: set[str] = set()
    keep: set[str] = set()
    for service in registry.services:
        stored = records.get("app-releases", service.id, paths)
        history = [app_releases.Release.from_dict(value) for value in (stored.get("releases") or {}).values()]
        ran |= {identity(image) for release in history for image in release.images.values()}
        current = app_releases.installed(service, root, paths)
        if current:
            images = {identity(image) for image in current.images.values()}
            ran |= images
            if _on(service.id, machine, paths):
                keep |= images
    return ran, keep


def _core_images(registry, root: Path, paths: RuntimePaths) -> set[str]:
    """Every image the core apps use now or were seen to use before.

    They update with Mu3Lab itself and have no release history of their own, so this is the only
    record that an old one was Mu3Lab's.
    """
    from ctl.store import records

    now: set[str] = set()
    for service in registry.services:
        if service.manifest.home_only:
            now |= _images_in(paths.projects / service.id) | _images_in(root / "apps" / service.id)
    before = set(records.get(*CORE_IMAGES, paths).get("images") or [])
    if now - before:
        records.put(*CORE_IMAGES, {"images": sorted(now | before)}, paths)
    return now | before


def reclaimable(registry, root: Path, paths: RuntimePaths, machine: machines.Machine | None = None) -> set[str]:
    """Identities of Mu3Lab's images it may remove from a machine (None: home) once no container uses them.

    Mu3Lab's images are those the checkout declares, those its apps ran, and
    those of removed apps. The current release of each app on the machine and the helper
    images always stay.
    """
    ran, keep = _releases(registry, root, paths, machine)
    core = _core_images(registry, root, paths)
    if machine is not None:
        # shortcut: another machine keeps every core image, so it can always stand in for home, even while it
        # still runs an older Mu3Lab. The old ones go when it is home. Tell its version apart if they add up.
        keep |= core
    known = _declared(root) | ran | core | RETIRED_IMAGES
    for folder in removed_projects(registry, paths):
        known |= _images_in(folder)
    return known - keep - _helpers(root)


def _docker(argv: list[str], run, timeout: int = 300, *, context: str | None = None) -> tuple[int, str]:
    try:
        proc = run(docker_argv(argv, context=context), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _moved_away(registry, paths: RuntimePaths, machine: machines.Machine | None) -> set[str]:
    """The project folders of apps and their connectors that belong on another machine. Never a core app's:
    a machine that can stand in for home keeps those ready."""
    from ctl.chat.mcp_catalog import load as load_connectors

    away = {
        service.id
        for service in registry.services
        if not service.manifest.home_only and not _on(service.id, machine, paths)
    }
    folders = away | {f"mcp-{server.id}" for server in load_connectors(registry) if server.service_id in away}
    return {str(paths.projects.resolve() / folder) for folder in folders}


def _removed_containers(registry, paths: RuntimePaths, run, *, machine: machines.Machine | None = None) -> list[str]:
    context = _context(machine)
    folders = {
        str(folder.resolve()) for folder in [*removed_projects(registry, paths), *idle_connectors(registry, paths)]
    }
    left = _moved_away(registry, paths, machine)
    folders |= {str((paths.root / name).resolve()) for name in RETIRED if name.startswith("projects/")}
    rc, output = _docker(
        [
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--format",
            '{{.ID}}\t{{.Label "com.docker.compose.project.working_dir"}}\t{{.State}}',
        ],
        run,
        30,
        context=context,
    )
    if rc:
        return []
    found = []
    for line in output.splitlines():
        container, _, rest = line.partition("\t")
        working_dir, _, state = rest.partition("\t")
        folder = str(Path(working_dir).resolve()) if working_dir else ""
        # A moved app's container that runs is not a leftover, whatever the records say.
        if folder in folders or (folder in left and state == "exited"):
            found.append(container)
    return found


def _unused_images(candidates: set[str], run, *, context: str | None = None) -> list[str]:
    """IDs of images in ``candidates`` that no container, running or stopped, uses."""
    rc, output = _docker(
        ["docker", "images", "--no-trunc", "--format", "{{.ID}}\t{{.Repository}}:{{.Tag}}"],
        run,
        30,
        context=context,
    )
    if rc:
        return []
    rc, used = _docker(["docker", "ps", "--all", "--no-trunc", "--format", "{{.Image}}"], run, 30, context=context)
    if rc:
        return []
    in_use = {identity(line) for line in used.splitlines() if line}
    found = []
    for line in output.splitlines():
        image_id, _, name = line.partition("\t")
        if image_id in in_use or identity(name) in in_use:
            continue
        if image_id in candidates or identity(name) in candidates:
            found.append(image_id)
    return found


def clear_build_cache(log: Log, run=process.completed, *, context: str | None = None) -> str:
    """Remove all build cache no build is using now; returns what Docker reports it freed."""
    rc, output = _docker(["docker", "builder", "prune", "--all", "--force"], run, 600, context=context)
    if rc:
        log(f"Kept the build cache: {output.strip()[-200:]}")
        return ""
    # Docker's last line reads "Total:  24.41GB" (or "Total reclaimed space: …" on older versions).
    total = next(
        (line.split(":", 1)[1].strip() for line in reversed(output.splitlines()) if line.startswith("Total")), ""
    )
    if not total or total.startswith("0B"):
        return ""
    log(f"Cleared {total} of build cache.")
    return total


def builds(job: dict) -> bool:
    """A job that may have built an image: anything changing apps, connectors or Mu3Lab itself."""
    from ctl import self_update
    from ctl.status import resource_usage

    service_id = str(job.get("service_id") or "")
    return resource_usage.touches_disk(job) or service_id.startswith("mcp:") or service_id == self_update.SERVICE_ID


def removed_data(registry, root: Path, paths: RuntimePaths) -> list[Path]:
    """Data folders no catalog app mounts: what removed apps left behind."""
    from ctl.status.resource_usage import folder_owners

    owned = folder_owners(registry, root, paths)
    if not paths.data.is_dir():
        return []
    return sorted(folder for folder in paths.data.iterdir() if f"data/{folder.name}" not in owned)


def _context(machine: machines.Machine | None) -> str | None:
    return None if machine is None else machine.context


def _clear_leftovers(paths: RuntimePaths, log: Log, machine: machines.Machine | None) -> None:
    """Delete ``LEFTOVERS`` on a machine, as root: a container wrote some of them."""
    from ctl.drives import transfer

    try:
        transfer.mover(
            [f"cd /runtime && rm -rf -- {' '.join(LEFTOVERS)}"],
            [(paths.root, "/runtime", False)],
            log,
            shell=True,
            context=_context(machine),
        )
    except transfer.TransferError as exc:
        log(f"Some leftover settings folders stay for now: {exc}")


def free_up(
    registry,
    root: Path,
    log: Log,
    *,
    paths: RuntimePaths | None = None,
    run=process.completed,
    machine: machines.Machine | None = None,
) -> dict[str, Any]:
    """Remove what nothing needs any more from a machine (None is home): leftover containers, every
    reclaimable unused image, build cache and leftover settings. Never an app's data.
    """
    paths = paths or RuntimePaths()
    context = _context(machine)
    containers = _removed_containers(registry, paths, run, machine=machine)
    if containers:
        log(f"Removing {len(containers)} container(s) of apps that are gone or moved to another computer.")
        _docker(["docker", "rm", "--force", *containers], run, context=context)
    images = _unused_images(reclaimable(registry, root, paths, machine), run, context=context)
    removed_images = 0
    for image in images:
        # One at a time, never forced: an image something still needs stays.
        rc, output = _docker(["docker", "rmi", image], run, context=context)
        removed_images += rc == 0
        if rc:
            log(f"Kept image {image[:19]}: {output.strip()[-200:]}")
    build_cache = clear_build_cache(log, run, context=context)
    _clear_leftovers(paths, log, machine)
    folders = _clear_home_folders(registry, root, paths, log) if machine is None else []
    return {
        "containers": len(containers),
        "images": removed_images,
        "folders": folders,
        "build_cache": build_cache,
    }


def _clear_home_folders(registry, root: Path, paths: RuntimePaths, log: Log) -> list[str]:
    """Folders on home that hold nothing anyone made: idle connectors, retired features, removed apps' projects."""
    from ctl.lifecycle.uninstall import delete_data as delete_folders

    forgotten = [f"projects/{project.name}" for project in forgotten_connectors(registry, root, paths)]
    # A removed app's project holds the passwords its data needs, so it stays as long as any such data does.
    gone = [item for item in removed_projects(registry, paths) if _was_ours(item, paths)]
    if gone and not removed_data(registry, root, paths):
        forgotten += [f"projects/{item.name}" for item in gone]
    for name in forgotten:
        shutil.rmtree(paths.root / name)
    folders = [name for name in RETIRED if (paths.root / name).is_dir()]
    if folders:
        log(f"Removing {', '.join(folders)}, which belong to a feature Mu3Lab no longer has.")
        # Data folders may hold files of container users; Mu3Lab's own project files it removes itself.
        ok, detail = delete_folders([paths.root / name for name in folders if name.startswith("data/")], root, log)
        if not ok:
            raise RuntimeError(detail)
        for name in folders:
            if not name.startswith("data/"):
                shutil.rmtree(paths.root / name)
    return forgotten + folders


def _was_ours(project: Path, paths: RuntimePaths) -> bool:
    """Whether Mu3Lab's records say it installed this project; a folder someone made by hand is not its to delete."""
    from ctl.store import records

    return any(records.get(scope, project.name, paths) for scope in ("app-releases", "backup-releases"))


def clean(registry, root: Path, log: Log, *, paths: RuntimePaths | None = None) -> None:
    """Free up home, then every other machine that is on; one that fails never stops the others."""
    paths = paths or RuntimePaths()
    free_up(registry, root, log, paths=paths)
    for machine in machines.all_machines(paths):
        if machine.is_home or machine.state != "on":
            continue
        try:
            free_up(registry, root, log, paths=paths, machine=machine)
        except (OSError, RuntimeError) as exc:
            log(f"{machine.name} wasn't cleaned up this time: {exc}")


# ---------------------------------------------------------------- data of apps Mu3Lab no longer offers


def last_backup(folder: str, paths: RuntimePaths) -> str:
    """When the newest complete backup that holds a data folder was made; "" when there is none.

    The app is gone from the catalog, so the notes made at each backup say whose folder it was.
    """
    from ctl.backup import backups
    from ctl.store import records

    for source in records.names("backup-releases", paths):
        notes = records.get("backup-releases", source, paths).get("entries") or []
        if not any(folder in (note.get("folders") or []) for note in notes):
            continue
        for snapshot in backups.snapshots(source, paths=paths):
            if snapshot["complete"] and folder in backups.folders_in(snapshot["id"], lambda _line: None, paths):
                return str(snapshot["time"])
    return ""


def review_removed(registry, root: Path, paths: RuntimePaths, *, now: datetime | None = None) -> list[str]:
    """Note removed apps' data folders (``REMOVED``) and return those whose time is up."""
    from ctl.store import records

    now = now or datetime.now(UTC)
    before = records.get(*REMOVED, paths)
    noted: dict[str, Any] = {}
    for folder in removed_data(registry, root, paths):
        if f"data/{folder.name}" in RETIRED:
            continue
        item = before.get(folder.name) or {"since": now.isoformat(timespec="seconds"), "kept": False}
        noted[folder.name] = {**item, "backed_up": item.get("backed_up") or last_backup(folder.name, paths)}
    if noted != before:
        records.put(*REMOVED, noted, paths)
    return [
        name
        for name, item in noted.items()
        if item["backed_up"] and not item["kept"] and now >= deleted_on(item) and last_backup(name, paths)
    ]


def deleted_on(item: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(item["since"]) + timedelta(days=REMOVED_DAYS)


def keep_removed(folder: str, kept: bool, paths: RuntimePaths) -> None:
    """An administrator's choice for a removed app's data; the 30 days start again when they stop keeping it."""
    from ctl.store import records

    noted = records.get(*REMOVED, paths)
    if folder not in noted:
        raise LookupError(folder)
    since = noted[folder]["since"] if kept else datetime.now(UTC).isoformat(timespec="seconds")
    records.put(*REMOVED, {**noted, folder: {**noted[folder], "kept": kept, "since": since}}, paths)


def queue_removed(store, folder: str, actor: str, **request: Any) -> dict[str, str]:
    """Queue the job that deletes one removed app's data folder."""
    return store.create(
        kind="lifecycle",
        service_id=SERVICE_ID,
        action="cleanup",
        actor=actor,
        params={"folder": folder},
        detail=f"Deleting {folder}, left by an app Mu3Lab no longer offers.",
        **request,
    )


def busy(store, batches=None) -> bool:
    """Something is installing, downloading, updating or backing up: leave every image alone."""
    return bool((store and store.active_jobs()) or (batches and batches.download_queue()))


def execute_claimed(store, job: dict, worker_id: str, root: Path) -> None:
    """Delete one removed app's data folder: asked for by an administrator, or its time is up."""
    from ctl.catalog.registry import load
    from ctl.lifecycle.uninstall import delete_data
    from ctl.status import resource_usage
    from ctl.tasks.jobs import job_params, redact

    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    name = str(job_params(job).get("folder") or "")
    paths = RuntimePaths()
    store.transition(job_id, "running", actor=actor, detail="Deleting an old app's data.", step_id="cleanup")
    try:
        # Looked up again: only a folder no app in the catalog uses, and never a name from outside as a path.
        folder = next((item for item in removed_data(load(), root, paths) if item.name == name), None)
        if folder is None:
            raise ValueError(f"{name} isn't data of an app Mu3Lab stopped offering, so it stays.")
        ok, detail = delete_data([folder], root, lambda line: store.append_event(job_id, "log", line))
        if not ok:
            raise RuntimeError(detail)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="cleanup_failed")
        return
    resource_usage.disk_stale.set()
    store.transition(job_id, "succeeded", actor=actor, detail=f"Deleted {name}.", step_id="complete")
