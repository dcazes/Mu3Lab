"""Stop and start one app the same way for backups, restores and updates.

Every start uses ``compose_settings``, the same values the installer uses, so
an app restarted by a backup or a restore comes back exactly as installed. A
start counts only once the app's own health check passes; its chat
connectors are stopped first and started again after.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ctl.catalog.registry import Service
from ctl.host import actions
from ctl.lifecycle import compose_settings
from ctl.lifecycle.health import wait_healthy
from ctl.store.control_state import ControlState

# Releases can migrate large databases on first start.
START_TIMEOUT = 900

Log = Callable[[str], None]


class StopFailed(RuntimeError):
    """The app could not be stopped; the message is safe to show."""


def project(service: Service, root: Path) -> Path:
    from ctl.engine.service_ops import project_path

    return project_path(service, root)


def stop(service: Service, root: Path, log: Log) -> None:
    from ctl.chat.mcp_ops import sync_application

    if not sync_application(service.id, running=False, root=root, log=log):
        raise StopFailed(f"A chat connector for {service.name} could not stop safely.")
    folder = project(service, root)
    try:
        env, extra = compose_settings.settings(service, folder)
    except RuntimeError as exc:
        raise StopFailed(f"{service.name} could not be stopped: {exc}") from exc
    rc, output = actions.compose_action(folder, "stop", log, env=env, extra_files=extra)
    if rc:
        raise StopFailed(f"{service.name} could not be stopped: {output[-300:]}")
    refresh_chat(service, root, log, running=False)


def create(service: Service, root: Path, log: Log) -> None:
    """Make the app's containers without starting them: a stopped app shows as stopped, not as missing."""
    folder = project(service, root)
    try:
        env, extra = compose_settings.settings(service, folder)
    except RuntimeError as exc:
        raise StopFailed(f"{service.name} could not be prepared: {exc}") from exc
    rc, output = actions.compose_action(folder, "create", log, env=env, extra_files=extra)
    if rc:
        raise StopFailed(f"{service.name} could not be prepared: {output[-300:]}")


def start(service: Service, root: Path, log: Log, *, build: bool = False) -> tuple[bool, str]:
    """Start the app and wait for its health check; returns (healthy, why not).

    ``build`` rebuilds the images Mu3Lab builds from source, for an update that brought new files;
    only when those files differ from what the images were last built from (``ctl.lifecycle.builds``).
    """
    from ctl.chat.mcp_ops import sync_application
    from ctl.lifecycle import builds

    folder = project(service, root)
    try:
        env, extra = compose_settings.settings(service, folder)
    except RuntimeError as exc:
        return False, str(exc)
    if build:
        build = builds.needed(service.id, folder)
        if build:
            builds.forget(service.id)  # until this build finishes, nothing says what the images hold
        elif builds.fingerprints(folder):
            log(f"{service.name}'s own images already match its files; they are not rebuilt.")
    # An app whose first start is known to take longer (RomM) asks for more.
    wait = max(START_TIMEOUT, service.manifest.service.start_timeout_seconds)
    # Orphans: a service a new release dropped (Dawarich's Sidekiq worker) must
    # not keep running beside it.
    rc, output = actions.compose_up(
        folder,
        log,
        timeout=wait + 300,
        wait_timeout=wait,
        env=env,
        extra_files=extra,
        remove_orphans=True,
        build=build,
    )
    if rc:
        return False, output[-500:]
    if build:
        builds.remember(service.id, folder)
    healthy, detail = wait_healthy(service, timeout=wait)
    if not healthy:
        return False, detail
    if not sync_application(service.id, running=True, root=root, log=log):
        log("One enabled chat connector needs attention after the app started.")
    refresh_chat(service, root, log, running=True)
    return True, ""


def refresh_chat(service: Service, root: Path, log: Log, *, running: bool) -> None:
    """Bring chat in step after an app chat depends on started or stopped.

    A chat app starts without Mu3Lab's tool connections (it keeps none): give them back
    now. ContextForge connects chat to every app: while it is stopped every assistant says so, and
    once it is back the connectors that could not reach it meanwhile are linked again. A
    convenience: the worker tries again within the hour, so a failure never fails the job. Chat's web search
    and speech come from apps of their own (``chat_ops.HELPERS``), offered only while those run.
    """
    from ctl.chat.chat_ops import HELPERS, sync_agents

    capabilities = set(service.manifest.capabilities)
    if not capabilities & {"tool_gateway", *HELPERS} and not ("chat" in capabilities and running):
        return

    try:
        if running and "tool_gateway" in capabilities:
            from ctl.chat.mcp_ops import reconcile_lifecycle

            reconcile_lifecycle(root, log)
        ok, detail = sync_agents(log)
    except Exception as exc:  # any failure here must leave the app's own start or stop standing
        ok, detail = False, str(exc)
    if not ok:
        log(f"Chat assistants were not updated: {detail}")


def was_running(state: ControlState | None, service: Service) -> bool:
    """Whether the household expects the app to be running (a stopped app stays stopped)."""
    installation = state.installation(service.id) if state else None
    return not installation or installation["state"] != "stopped"
