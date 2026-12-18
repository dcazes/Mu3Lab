"""Free the disk that removed apps and old app versions still hold.

Only what Mu3Lab's own records say it put there is ever removed:

- **Removed apps:** Compose projects under Mu3Lab's projects folder whose app
  is no longer in the catalog. Their containers and images go automatically;
  their data and project folders only when an administrator confirms. The
  containers of chat connectors whose app is not installed go too, and their
  folders once the app's data is gone (nothing is left for their logins to open).
- **Old versions:** images of releases an app ran before, and images the
  catalog declares that nothing here runs (another compute variant, an app
  that was never finished). Only each app's current release stays: going back
  to an older one downloads it again by its pinned digest.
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
from pathlib import Path
from typing import Any

import yaml

from ctl.host import process
from ctl.host.actions import docker_argv
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry as machines

# home only: cleans home's own disk (a moved app's old copy is listed on its machine's Old copies card)

SERVICE_ID = "system:cleanup"
# Folders under the runtime root of features Mu3Lab no longer has, removed by "Free up space".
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
        if folder.is_dir() and folder.name not in known and machines.per_machine_folder(folder.name) is None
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


def _releases(registry, root: Path, paths: RuntimePaths) -> tuple[set[str], set[str]]:
    """Images of every release apps ran here, and of each app's current release."""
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
            keep |= {identity(image) for image in current.images.values()}
    return ran, keep


def reclaimable(registry, root: Path, paths: RuntimePaths) -> set[str]:
    """Identities of Mu3Lab's images it may remove once no container uses them.

    Mu3Lab's images are those the checkout declares, those its apps ran, and
    those of removed apps. Each installed app's current release and the helper
    images always stay.
    """
    ran, keep = _releases(registry, root, paths)
    known = _declared(root) | ran | RETIRED_IMAGES
    for folder in removed_projects(registry, paths):
        known |= _images_in(folder)
    return known - keep - _helpers(root)


def _docker(argv: list[str], run, timeout: int = 300, *, context: str | None = None) -> tuple[int, str]:
    try:
        proc = run(docker_argv(argv, context=context), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _removed_containers(registry, paths: RuntimePaths, run, *, context: str | None = None) -> list[str]:
    folders = {
        str(folder.resolve()) for folder in [*removed_projects(registry, paths), *idle_connectors(registry, paths)]
    }
    folders |= {str((paths.root / name).resolve()) for name in RETIRED if name.startswith("projects/")}
    rc, output = _docker(
        [
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--format",
            '{{.ID}}\t{{.Label "com.docker.compose.project.working_dir"}}',
        ],
        run,
        30,
        context=context,
    )
    if rc:
        return []
    found = []
    for line in output.splitlines():
        container, _, working_dir = line.partition("\t")
        if working_dir and str(Path(working_dir).resolve()) in folders:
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


def free_up(
    registry,
    root: Path,
    log: Log,
    *,
    delete_data: bool = False,
    paths: RuntimePaths | None = None,
    run=process.completed,
    context: str | None = None,
) -> dict[str, Any]:
    """Remove removed apps' containers and every reclaimable unused image; with ``delete_data``, their folders too.

    Containers, images and build cache are those of the ``context`` machine (None is home); the
    folders are always the home machine's.
    """
    from ctl.lifecycle.uninstall import delete_data as delete_folders

    paths = paths or RuntimePaths()
    candidates = reclaimable(registry, root, paths)
    containers = _removed_containers(registry, paths, run, context=context)
    if containers:
        log(f"Removing {len(containers)} container(s) of apps Mu3Lab no longer offers.")
        _docker(["docker", "rm", "--force", *containers], run, context=context)
    images = _unused_images(candidates, run, context=context)
    removed_images = 0
    for image in images:
        # One at a time, never forced: an image something still needs stays.
        rc, output = _docker(["docker", "rmi", image], run, context=context)
        removed_images += rc == 0
        if rc:
            log(f"Kept image {image[:19]}: {output.strip()[-200:]}")
    build_cache = clear_build_cache(log, run, context=context)
    forgotten = [f"projects/{project.name}" for project in forgotten_connectors(registry, root, paths)]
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
    if delete_data:
        data = removed_data(registry, root, paths)
        if data:
            ok, detail = delete_folders(data, root, log)
            if not ok:
                raise RuntimeError(detail)
            folders = [folder.name for folder in data]
        for project in removed_projects(registry, paths):
            shutil.rmtree(project)
            folders.append(f"projects/{project.name}")
    return {
        "containers": len(containers),
        "images": removed_images,
        "folders": forgotten + folders,
        "build_cache": build_cache,
    }


def busy(store, batches=None) -> bool:
    """Something is installing, downloading, updating or backing up: leave every image alone."""
    return bool((store and store.active_jobs()) or (batches and batches.download_queue()))


def execute_claimed(store, job: dict, worker_id: str, root: Path) -> None:
    """The "Free up space" job."""
    from ctl.catalog.registry import load
    from ctl.status import resource_usage
    from ctl.tasks.jobs import job_params, redact

    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    store.transition(job_id, "running", actor=actor, detail="Freeing up space.", step_id="cleanup")
    try:
        done = free_up(
            load(),
            root,
            lambda line: store.append_event(job_id, "log", line),
            delete_data=job_params(job).get("delete_data") == "true",
        )
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as exc:
        store.transition(job_id, "failed", actor=actor, detail=redact(str(exc)), error_code="cleanup_failed")
        return
    resource_usage.disk_stale.set()
    parts = [f"{done['images']} old program version(s)"]
    if done["build_cache"]:
        parts.append(f"{done['build_cache']} of build cache")
    if done["containers"]:
        parts.append(f"{done['containers']} container(s) of removed apps")
    if done["folders"]:
        parts.append(f"folders {', '.join(done['folders'])}")
    store.transition(job_id, "succeeded", actor=actor, detail="Removed " + "; ".join(parts) + ".", step_id="complete")
