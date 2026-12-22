"""Control-plane HTTP API: application factory and router wiring."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from ctl import __version__
from ctl.api.errors import (
    ApiError,
    api_error_handler,
    job_conflict_handler,
    response_error_handler,
    validation_error_handler,
)
from ctl.api.routes import (
    ai_models,
    alerts,
    automations,
    backup_hooks,
    calendar,
    camera,
    chat,
    chat_calendar,
    departures,
    home,
    identity,
    imports,
    install_batches,
    jobs,
    machines,
    mcp,
    people,
    ports,
    providers,
    services,
    sharing,
    snapshot,
    storage,
    system,
    vault,
    voice,
)
from ctl.catalog.registry import RegistryError
from ctl.catalog.registry import load as load_registry
from ctl.engine.provisioning import ProvisioningStore
from ctl.engine.service_state import tailnet_dns_name
from ctl.home import camera as camera_stream
from ctl.host import resource_locks
from ctl.household.identity import sync_sign_in
from ctl.integrations.authentik import Authentik, AuthentikError
from ctl.machines import registry as machine_registry
from ctl.status import signals
from ctl.tasks.jobs import JobConflict, JobStore, redact

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dashboard" / "dist"


def _reconcile_runtime_state() -> None:
    """Recover durable milestones on startup; sign-in settings follow in the background."""
    store = ProvisioningStore.runtime()
    if store:
        store.reconcile_runtime()
    try:
        machine_registry.ensure_home()  # the worker adds what Tailscale reports
    except (sqlite3.Error, OSError, ValueError, LookupError) as exc:
        logging.getLogger(__name__).warning("Recording this computer as the home machine deferred: %s", exc)
    # One Authentik import per app, tens of seconds each: answering only after
    # all of them kept the dashboard down for minutes after every restart, past
    # the installer's and the update guard's health checks.
    threading.Thread(target=_reconcile_sign_in, name="sign-in-sync", daemon=True).start()
    # A camera stream helper left running by the previous process stops once it has been idle.
    if jobs := JobStore.runtime():  # none yet on a computer still being set up
        camera_stream.after_restart(jobs)


def _reconcile_sign_in() -> None:
    try:
        sync_sign_in(load_registry().catalog, tailnet_dns_name(), Authentik.runtime())
    except (AuthentikError, OSError, RegistryError, ValueError, resource_locks.Busy) as exc:
        logging.getLogger(__name__).warning("Sign-in reconciliation deferred: %s", redact(str(exc)))
    except Exception:  # an unexpected failure must not go unrecorded in a thread nobody joins
        logging.getLogger(__name__).exception("Sign-in reconciliation failed")


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _reconcile_runtime_state()
    yield


_ROOT_FILE_TYPES = {".webmanifest": "application/manifest+json", ".js": "text/javascript"}


def _mount_dashboard(app: FastAPI, dist: Path) -> None:
    """Serve the built React bundle; unknown /api paths stay JSON 404s."""
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> Response:
        if path.startswith("api/"):
            return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
        # Real files from the build root (manifest, service worker, icons), never outside it.
        candidate = (root / path).resolve()
        if path and candidate.is_file() and root in candidate.parents:
            headers = {"Cache-Control": "no-cache"} if candidate.name == "sw.js" else None
            return FileResponse(candidate, media_type=_ROOT_FILE_TYPES.get(candidate.suffix), headers=headers)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})


def create_app(dist: Path = DIST) -> FastAPI:
    app = FastAPI(title="Mu3Lab control plane", version=__version__, lifespan=_lifespan)
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(JobConflict, job_conflict_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(ResponseValidationError, response_error_handler)
    app.add_exception_handler(ValidationError, response_error_handler)
    app.include_router(system.health_router)
    for module in (
        alerts,
        automations,
        backup_hooks,
        system,
        identity,
        services,
        install_batches,
        jobs,
        machines,
        providers,
        ai_models,
        vault,
        calendar,
        chat_calendar,
        mcp,
        chat,
        people,
        departures,
        imports,
        sharing,
        storage,
        voice,
        ports,
        home,
        camera,
    ):
        app.include_router(module.router)
    app.include_router(camera.live)
    app.include_router(machines.asleep)
    app.include_router(snapshot.router)
    app.middleware("http")(_nudge_after_changes)
    if dist.is_dir():
        _mount_dashboard(app, dist)
    return app


_READS = frozenset({"GET", "HEAD", "OPTIONS"})


async def _nudge_after_changes(request: Request, call_next):
    """A change made here (a download paused, an install reordered, a job cancelled) may be the
    worker's to act on, and the worker sleeps until told: tell it once the change is saved."""
    response = await call_next(request)
    if request.method not in _READS and response.status_code < 400:
        signals.nudge()
    return response
