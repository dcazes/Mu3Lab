"""Uninstall one optional application, keeping or deleting its data.

Every step undoes one thing an install did, in an order that keeps a partly
finished uninstall safe to run again: chat connectors, containers, the private
route, Authentik sign-in, the runtime project, then (only when asked) data.

Keeping data leaves ``/srv/mu3lab/data/<app>``, the project's ``.env``
(database passwords that unlock that data) and the release record (the
release that data was migrated to), so a reinstall reconnects to it.
Deleting data removes both, plus the app's images and saved credentials.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import yaml

from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import Registry, Service
from ctl.engine.service_state import tailnet_dns_name
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.household.identity import remove_sign_in
from ctl.integrations.authentik import Authentik, AuthentikError
from ctl.lifecycle import app_releases
from ctl.machines import HOME_CONTEXT, agent_client, link, registry
from ctl.store.control_state import ControlState

Log = Callable[[str], None]
Stage = Callable[[str, str], None]

_DATA_MOUNT = re.compile(r"\$\{MU3LAB_DATA_ROOT(?::-[^}]*)?\}/([a-z0-9-]+)(?=[/:]|$)")


def _mount_sources(compose_file: Path) -> list[str]:
    try:
        document = yaml.safe_load(compose_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    sources: list[str] = []
    for definition in (document.get("services") or {}).values():
        for volume in (definition or {}).get("volumes") or []:
            # The whole short-form string: the data root default itself contains ":".
            source = volume.get("source") if isinstance(volume, dict) else volume
            if source:
                sources.append(str(source))
    return sources


def _data_names(compose_files: list[Path]) -> set[str]:
    names: set[str] = set()
    for compose_file in compose_files:
        for source in _mount_sources(compose_file):
            match = _DATA_MOUNT.match(source)
            if match:
                names.add(match.group(1))
    return names


def data_directories(service: Service, root: Path, *, paths: RuntimePaths | None = None) -> list[Path]:
    """The app's top-level folders under the data root, never one another stack also mounts."""
    own_dir = service.compose_path(root)
    paths = paths or RuntimePaths()
    # The installed deployment decides, not whatever the checkout now declares (R13).
    installed = paths.projects / service.id
    deployed = sorted(installed.glob("docker-compose*.yml")) if installed.is_dir() else []
    own = _data_names(deployed or sorted(own_dir.glob("docker-compose*.yml")))
    others = _data_names(
        [path for base in (root / "apps",) for path in base.rglob("docker-compose*.yml") if path.parent != own_dir]
    )
    data = paths.data
    return [data / name for name in sorted(own - others)]


def backed_up(service: Service, folders: list[Path]) -> list[Path]:
    """The folders a backup holds: all of them except those the manifest says are downloaded again."""
    return [folder for folder in folders if folder.name not in service.manifest.backup.skip]


def _cleanup_image(root: Path) -> str:
    """Borrow the always-present ingress image; its busybox `rm` runs as root."""
    document = yaml.safe_load(
        (root / "apps" / by_capability("private_proxy").id / "docker-compose.yml").read_text(encoding="utf-8")
    )
    return str(next(iter(document["services"].values()))["image"])


def _on_disk(directories: list[Path], context: str | None) -> tuple[Path, list[Path]]:
    """The data root and the folders to delete, as the ``context`` machine's disk has them.

    This computer's disk answers for home. Another machine's disk can't be looked at from here, so
    its folders are taken as named, normalised so ``..`` can't climb out of the data root; every
    machine has the same layout. ``rm -rf`` passes over a folder that isn't there.
    """
    if context in (None, HOME_CONTEXT):
        return RuntimePaths().data.resolve(), [path.resolve() for path in directories if path.exists()]
    return RuntimePaths().data, [Path(os.path.normpath(path)) for path in directories]


def delete_data(directories: list[Path], root: Path, log: Log, *, context: str | None = None) -> tuple[bool, str]:
    """Delete data folders whose files belong to container users (postgres, www-data).

    Each may be an app's whole folder or one inside it (a downloaded speech model). The dashboard
    runs unprivileged, so the removal runs in a short-lived container that sees only the data
    root, with networking off, on the machine that holds the folders (``context``; None is home).
    """
    data, present = _on_disk(directories, context)
    if not present:
        return True, "No application data was found."
    if any(data not in path.parents for path in present):
        return False, "Refusing to delete a folder outside the Mu3Lab data root."
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--user",
        "0:0",
        "--entrypoint",
        "rm",
        "-v",
        f"{data}:/mu3lab-data",
        _cleanup_image(root),
        "-rf",
        "--",
        *(f"/mu3lab-data/{path.relative_to(data)}" for path in present),
    ]
    rc, output = actions.docker_cmd(command, log, timeout=1800, context=context)
    # Only this computer's folders can be checked again; another machine's answer is Docker's.
    remaining = [path.name for path in present if path.exists()] if context in (None, HOME_CONTEXT) else []
    if rc or remaining:
        return False, output or "Some application data could not be deleted: " + ", ".join(remaining)
    return True, "Application data deleted."


def _release_chat_connectors(service_id: str, root: Path, log: Log, *, forget: bool) -> bool:
    """Stop and remove the app's MCP connectors' containers; when its data goes, their folders and credentials go too.

    Their images, then unused, go with the clean-up that follows an app's removal.
    """
    from ctl.catalog.registry import load as load_registry
    from ctl.chat.mcp_catalog import load as load_catalog
    from ctl.chat.mcp_ops import sync_application
    from ctl.chat.mcp_registry import credential_path

    stopped = sync_application(service_id, running=False, root=root, log=log)
    servers = [server for server in load_catalog(load_registry()) if server.service_id == service_id]
    for server in servers:
        project = credential_path(server.id).parent
        if not server.builtin and (project / "docker-compose.yml").is_file():
            rc, _output = actions.compose_down(project, log)
            stopped = stopped and rc == 0
    if forget:
        _drop_connector_records(service_id, RuntimePaths())
    return stopped


def _drop_connector_records(service_id: str, paths: RuntimePaths) -> None:
    """Delete the app's connectors' folders and credentials at home and switch them off in the records."""
    from ctl.catalog.registry import load as load_registry
    from ctl.chat.mcp_catalog import load as load_catalog
    from ctl.chat.mcp_registry import credential_path

    state = ControlState.runtime(paths)
    if state is None:
        return
    for server in (item for item in load_catalog(load_registry()) if item.service_id == service_id):
        # These were issued by the app being deleted; a reinstall issues new ones.
        shutil.rmtree(credential_path(server.id).parent, ignore_errors=True)
        if state.mcp_server(server.id):
            state.set_mcp_server(server.id, service_id, enabled=False, state="disabled")


def _remove_sign_in(service: Service, registry: Registry, paths: RuntimePaths) -> None:
    if service.manifest.sign_in.method == "oidc" or service.manifest.gated:
        remove_sign_in(
            registry.catalog.get(service.id),
            Authentik.runtime(paths),
            catalog=registry.catalog,
            host=tailnet_dns_name(),
            paths=paths,
        )


def _remove_project(project: Path, *, keep_env: bool) -> None:
    if not project.exists():
        return
    if not keep_env:
        shutil.rmtree(project)
        return
    for item in project.iterdir():
        # The release record says which release the kept data was migrated to.
        if item.name in {".env", app_releases.RECORD}:
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()


def _remove_images(images: list[str], log: Log, context: str | None) -> None:
    """Best effort: Docker refuses to remove an image another stack still uses."""
    for image in images:
        rc, _output = actions.docker_cmd(["docker", "image", "rm", image], log, timeout=300, context=context)
        if rc:
            log(f"Kept image {image}; another app may still use it.")


def _disconnect_calendars(log: Log) -> None:
    """Copy calendars into Mu3Lab and revoke app passwords while Nextcloud is still running."""
    from ctl.calendars import nextcloud_calendar

    state = ControlState.runtime()
    for owner_uid in state.calendar_owner_uids() if state else []:
        warning = nextcloud_calendar.disconnect(owner_uid).get("warning")
        if warning:
            log(str(warning))


def _machine_of(service_id: str, paths: RuntimePaths) -> registry.Machine | None:
    """The other machine the app runs on, or None when it runs on home."""
    try:
        machine = registry.machine_of(service_id, paths)
    except LookupError:
        return None
    return None if machine.is_home else machine


def _connector_projects(service_id: str) -> list[str]:
    """The project folders of the app's chat connectors, which run beside it."""
    from ctl.catalog.registry import load as load_registry
    from ctl.chat.mcp_catalog import load as load_catalog
    from ctl.chat.mcp_registry import credential_path

    return [
        credential_path(server.id).parent.name
        for server in load_catalog(load_registry())
        if server.service_id == service_id and not server.builtin
    ]


def _leave_machine(service: Service, machine: registry.Machine, paths: RuntimePaths, log: Log, *, forget: bool) -> str:
    """Delete the app's project from its machine; "" when done, else why not.

    With ``forget`` the placement goes too, last, so a run that fails here still knows which machine
    to clean next time. Without it (the data is kept there) the placement stays, so a reinstall goes
    back to the machine that holds the data.
    """
    client = agent_client.AgentClient(machine, paths)
    try:
        for name in (service.id, *_connector_projects(service.id)):
            client.delete_project(name)
    except agent_client.MachineUnreachable as exc:
        return f"{service.name}'s files could not be removed from {machine.name}: {exc.detail}"
    state = ControlState.runtime(paths)
    if state and forget:
        state.unplace_app(service.id)
    try:
        link.refresh_all(log, paths)
    except link.LinkError as exc:
        # Nothing is left to reach: the next change to a machine tidies its link.
        log(f"The connections between computers could not be tidied now: {exc}")
    return ""


def uninstall_application(
    service: Service, registry: Registry, root: Path, log: Log, stage: Stage, *, delete: bool
) -> tuple[bool, str, str]:
    """Return ``(ok, failed_stage, detail)``; safe to run again after a failure."""
    paths = RuntimePaths()
    project = paths.projects / service.id
    compose = project / "docker-compose.yml"
    # The machine its containers, data and images are on, the one its Compose commands go to.
    context = actions.project_context(project)
    elsewhere = _machine_of(service.id, paths)
    if elsewhere is not None and elsewhere.state != "on":
        return (
            False,
            "remove_containers",
            f"{elsewhere.name} isn't available right now. Wake it or turn it on, then remove {service.name}.",
        )

    stage("disconnect_chat", "Disconnecting the app from chat.")
    if not _release_chat_connectors(service.id, root, log, forget=delete):
        return False, "disconnect_chat", "A chat connector for this app could not be stopped."
    if service.id == by_capability("files_calendar").id:
        # Even when its data is kept, the dashboard switches to Mu3Lab's own
        # calendar; reinstalling reconnects automatically and sends changes back.
        _disconnect_calendars(log)

    images: list[str] = []
    if compose.is_file():
        if delete:
            rc, listed = actions.compose_image_list(project, log)
            images = listed if rc == 0 else []
        stage("remove_containers", "Stopping and removing the app's containers.")
        rc, output = actions.compose_down(project, log)
        if rc:
            return False, "remove_containers", output or "The app's containers could not be removed."

    stage("remove_route", "Removing the app's private web address.")
    from ctl.engine.routes import withdraw

    ok, detail = withdraw(registry, service, root, log)
    if not ok:
        return False, "remove_route", detail

    stage("remove_sign_in", "Removing the app from Authentik sign-in.")
    try:
        _remove_project(project, keep_env=not delete)
        _remove_sign_in(service, registry, paths)
    except (AuthentikError, OSError, ValueError) as exc:
        return False, "remove_sign_in", f"Sign-in cleanup failed: {exc}"

    if not delete:
        if elsewhere is not None and (why := _leave_machine(service, elsewhere, paths, log, forget=False)):
            return False, "remove_project", why
        return True, "", f"{service.name} uninstalled. Its data is kept; reinstalling picks up where you left off."

    stage("delete_data", "Deleting the app's data.")
    ok, detail = delete_data(data_directories(service, root), root, log, context=context)
    if not ok:
        return False, "delete_data", detail
    _remove_images(images, log, context)
    if elsewhere is not None and (why := _leave_machine(service, elsewhere, paths, log, forget=True)):
        return False, "remove_project", why
    from ctl.store import onboarding as onboarding_state

    onboarding_state.forget(service.id, paths)
    from ctl.home import app_widgets

    app_widgets.drop_saved(service.id, paths)
    return True, "", f"{service.name} and all of its data were deleted."


def drop_lost_app(
    service: Service, registry: Registry, root: Path, log: Log, paths: RuntimePaths = RuntimePaths()
) -> None:
    """Forget an app whose machine is gone: its records at home go, its backups stay in Kopia.

    The same clean-up as an uninstall that deletes data, minus everything that needs the machine
    (containers, data, images): its private address, sign-in, connectors, project folder, setup
    records and placement. Safe to run again.
    """
    from ctl.engine.routes import withdraw

    log(f"Forgetting {service.name}; its backups are kept.")
    ok, detail = withdraw(registry, service, root, log)
    if not ok:
        raise OSError(detail)
    _remove_sign_in(service, registry, paths)
    _drop_connector_records(service.id, paths)
    _remove_project(paths.projects / service.id, keep_env=False)
    state = ControlState.runtime(paths)
    if state:
        state.reset_service(service.id)
        state.unplace_app(service.id)  # last: while it is placed, a rerun still knows it is lost
    from ctl.store import onboarding as onboarding_state

    onboarding_state.forget(service.id, paths)
    from ctl.home import app_widgets

    app_widgets.drop_saved(service.id, paths)
