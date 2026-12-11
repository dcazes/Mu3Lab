"""Move in: bring someone's data from another service into Mu3Lab.

The person makes an export there (Google Takeout, Dropbox's download) and puts its zip files in
their own Nextcloud, from the import page or Nextcloud itself; nothing signs in to Google or
Dropbox from this server. An app that can take such an export declares it (``imports:`` in its
app.yaml) and does the work in its hooks (``AppHooks.run_import``): Immich reads a Google Photos
Takeout with immich-go, Nextcloud unpacks a Drive or Dropbox export into a new folder.

Each import is a worker job for one person, reading their files where Nextcloud keeps them
(``AppHooks.person_folder``), and ends with an alert to them (``ctl.alerts.checks.tell``).
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from ctl.alerts import checks as alerts
from ctl.catalog.platform_apps import by_capability
from ctl.engine.compose import Compose
from ctl.engine.hooks import HookContext, load_app_hooks
from ctl.host.compute import app_mode
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry as machine_registry
from ctl.manifest.catalog import App, CatalogError, cached
from ctl.sharing import nextcloud_shares
from ctl.sharing.nextcloud_shares import SharingError, clean_path
from ctl.tasks.jobs import JobStore, job_params, redact

SERVICE_ID = "system:imports"
ACTION = "import"
FILES_CAPABILITY = "files_calendar"
MAX_FILES = 100


class ImportFailed(RuntimeError):
    """An import that can't start or stopped; the message is safe to show."""


def _installed(app: App, paths: RuntimePaths) -> bool:
    return app.manifest.tier != "optional" or (paths.projects / app.id / "docker-compose.yml").is_file()


def files_app() -> App | None:
    try:
        return by_capability(FILES_CAPABILITY)
    except (CatalogError, LookupError, ValueError):
        return None


def _same_machine(app: App, owner: App, paths: RuntimePaths) -> None:
    """The export is read where Nextcloud keeps it, by the importer running beside the app: one machine for both."""
    try:
        together = machine_registry.machine_of(app.id, paths).id == machine_registry.machine_of(owner.id, paths).id
    except LookupError:  # Mu3Lab has no machines recorded yet: everything runs here
        return
    if not together:
        raise ImportFailed(f"Move in needs {app.manifest.name} and {owner.manifest.name} on the same machine.")


def available(paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """What can be brought in now: each installed app's importers."""
    paths = paths or RuntimePaths()
    found = []
    for app in cached().apps:
        if not _installed(app, paths):
            continue
        for spec in app.manifest.imports:
            found.append(
                {
                    "app": app.id,
                    "app_name": app.manifest.name,
                    "id": spec.id,
                    "title": spec.title,
                    "summary": spec.summary,
                    "how": list(spec.how),
                }
            )
    return found


def _spec(app_id: str, import_id: str, paths: RuntimePaths) -> tuple[App, Any]:
    catalog = cached()
    if app_id not in catalog:
        raise ImportFailed("That app is not in the catalog.")
    app = catalog.get(app_id)
    spec = next((item for item in app.manifest.imports if item.id == import_id), None)
    if spec is None or not _installed(app, paths):
        raise ImportFailed(f"{app.manifest.name} can't import that here.")
    return app, spec


def start(
    store: JobStore,
    person: dict[str, str],
    app_id: str,
    import_id: str,
    files: list[str],
    *,
    idempotency_key: str | None = None,
    paths: RuntimePaths | None = None,
) -> dict[str, Any]:
    """Queue one import for ``person`` (``uid``, ``username``, ``email``, ``name``) of their own files."""
    paths = paths or RuntimePaths()
    app, spec = _spec(app_id, import_id, paths)
    owner = files_app()
    if owner is None or not _installed(owner, paths):
        raise ImportFailed("Install Nextcloud first: imports read the export from your Nextcloud files.")
    _same_machine(app, owner, paths)
    if not 1 <= len(files) <= MAX_FILES:
        raise ImportFailed(f"Choose between 1 and {MAX_FILES} files.")
    try:
        chosen = sorted({clean_path(item) for item in files})
        session = nextcloud_shares.Session(person["uid"], person["username"], paths)
        for item in chosen:
            if not item.lower().endswith(f".{spec.accepts}"):
                raise ImportFailed(f"{PurePosixPath(item).name} is not a .{spec.accepts} file.")
            parent = str(PurePosixPath(item).parent).strip(".")
            listed = {entry["name"]: entry for entry in session.browse(parent)}
            entry = listed.get(PurePosixPath(item).name)
            if not entry or entry["kind"] != "file":
                raise ImportFailed(f"{item} is not in your Nextcloud files.")
        username = session.username
    except SharingError as exc:
        raise ImportFailed(str(exc)) from exc
    params = {
        "app": app.id,
        "import": spec.id,
        "files": json.dumps(chosen),
        "uid": person["uid"],
        "email": person["email"],
        "name": person.get("name") or person["username"],
        "files_user": username,
    }
    return store.create(
        kind="lifecycle",
        service_id=SERVICE_ID,
        action=ACTION,
        actor=person["username"],
        actor_subject=person["uid"],
        namespace="imports.start",
        request=params,
        params=params,
        detail=f"Importing {spec.title} into {app.manifest.name}.",
        idempotency_key=idempotency_key,
    )


def recent(store: JobStore, uid: str) -> list[dict[str, Any]]:
    """This person's own imports, newest first."""
    found = []
    for job in store.jobs_for_service(SERVICE_ID, limit=50):
        params = job_params(job)
        if params.get("uid") != uid:
            continue
        found.append(
            {
                "id": str(job["id"]),
                "app": params.get("app", ""),
                "importer": params.get("import", ""),
                "state": str(job["state"]),
                "detail": str(job.get("detail") or ""),
                "created_at": str(job.get("created_at") or ""),
                "files": json.loads(params.get("files") or "[]"),
            }
        )
    return found[:10]


def run(job: dict[str, Any], log, root: Path, paths: RuntimePaths | None = None) -> tuple[str, str]:
    """Do one queued import; returns (its title, what arrived)."""
    paths = paths or RuntimePaths()
    params = job_params(job)
    app, spec = _spec(params.get("app", ""), params.get("import", ""), paths)
    owner = files_app()
    folder = load_app_hooks(owner).person_folder(owner, params.get("files_user", ""), paths) if owner else None
    if owner is None or folder is None:
        raise ImportFailed("Nextcloud is needed to read the export, and it isn't installed.")
    _same_machine(app, owner, paths)
    project = paths.projects / app.id
    compose = Compose(
        project, gpu_mode=app_mode(project, app.manifest.service.uses_gpu, machine_registry.card_of(app.id, paths))
    )
    ctx = HookContext(app, project, compose, log, lambda name, detail: log(f"{name}: {detail}"))
    person = {
        "email": params.get("email", ""),
        "username": params.get("files_user", ""),
        "name": params.get("name", ""),
    }
    try:
        return spec.title, load_app_hooks(app).run_import(ctx, spec.id, folder, json.loads(params["files"]), person)
    except RuntimeError as exc:
        raise ImportFailed(str(exc)) from exc


def execute_claimed(store: JobStore, job: dict[str, Any], worker_id: str, root: Path) -> None:
    job_id = str(job["id"])
    actor = str(job.get("actor") or worker_id)
    params = job_params(job)
    uid = params.get("uid", "")
    store.transition(job_id, "running", actor=actor, detail="Importing.", step_id="import")
    try:
        title, done = run(job, lambda line: store.append_event(job_id, "log", redact(line)), root)
    except (ImportFailed, OSError, KeyError, ValueError) as exc:
        detail = redact(str(exc))
        store.transition(job_id, "failed", actor=actor, detail=detail, error_code="import_failed")
        if uid:
            alerts.tell(uid, f"import-{job_id}", "Your import stopped", detail, "/settings/move-in")
        return
    store.transition(job_id, "succeeded", actor=actor, detail=done, step_id="complete")
    if uid:
        alerts.tell(uid, f"import-{job_id}", f"Your {title} import is done", done, "/settings/move-in")
