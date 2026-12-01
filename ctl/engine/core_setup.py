"""Curated core-suite reconciliation and verification.

The executor accepts no user-supplied Compose path or command. It materializes
private configuration, starts reviewed services in dependency order, prepares
the local embedding model, and records exactly which user-input boundary is
still pending rather than claiming a half-configured platform is ready.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from ctl.ai import local_models
from ctl.ai.provider_ops import CHECK_MODEL, PROBE_MAX_TOKENS
from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import Registry, RegistryError, Service, load
from ctl.chat import chat_ops
from ctl.engine import image_fetch
from ctl.engine.compute import app_mode
from ctl.engine.core_wiring import configure as configure_wiring
from ctl.engine.image_downloads import ImageDownloadStore
from ctl.engine.install import run_install
from ctl.engine.provisioning import ProvisioningStore
from ctl.engine.service_state import tailnet_dns_name, tailnet_serve_ports
from ctl.host import process
from ctl.host.runtime import RuntimePaths
from ctl.household.people import owner_identity
from ctl.lifecycle import app_releases
from ctl.store import workflows as workflow_secrets
from ctl.store.env_secrets import read_runtime_env
from ctl.tasks import actions, job_guard
from ctl.tasks.control_state import ControlState
from ctl.tasks.jobs import JobStore, redact


def capacity() -> dict:
    """Return a conservative, non-mutating admission result for the core suite."""
    root = RuntimePaths().root
    target = root if root.exists() else root.parent
    disk = shutil.disk_usage(target)
    memory_total = 0
    try:
        memory_total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        pass
    try:
        docker_ready = (
            process.completed(actions.docker_argv(["docker", "info"]), capture_output=True, timeout=5).returncode == 0
        )
    except (OSError, subprocess.SubprocessError):
        docker_ready = False
    reasons: list[str] = []
    if platform.machine().lower() not in {"x86_64", "amd64"}:
        reasons.append("the first supported release requires x86-64")
    if disk.free < 20 * 1024**3:
        reasons.append("at least 20 GiB free disk is required for the supported AI slice")
    if memory_total and memory_total < 8 * 1024**3:
        reasons.append("at least 8 GiB memory is required for the supported AI slice")
    if not docker_ready:
        reasons.append("Docker is not ready")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "disk_free": disk.free,
        "memory_total": memory_total,
        "docker_ready": docker_ready,
    }


def core_services(registry: Registry | None = None) -> list[Service]:
    """Core services in dependency order; foundation dependencies are already installed."""
    registry = registry or load()
    ordered: list[Service] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(service: Service) -> None:
        if service.id in visited:
            return
        if service.id in visiting:
            raise RegistryError("Core service dependencies contain a cycle.")
        visiting.add(service.id)
        for dependency in service.manifest.depends_on:
            required = registry.get(dependency)
            if required.stage == "optional":
                raise RegistryError(f"{service.name} requires optional app {required.name}.")
            if required.stage == "core":
                visit(required)
        visiting.remove(service.id)
        visited.add(service.id)
        ordered.append(service)

    for service in registry.services:
        if service.stage == "core":
            visit(service)
    return ordered


def plan(root: Path) -> dict:
    """Return a safe, deterministic plan without mutating the host."""
    admission = capacity()
    try:
        services = core_services()
    except RegistryError as exc:
        return {"ready": False, "error": str(exc), "services": [], "missing": [], "capacity": admission}
    missing = [service.id for service in services if not (service.compose_path(root) / "docker-compose.yml").is_file()]
    ready = bool(services) and not missing and admission["ok"]
    error = (
        ""
        if ready
        else (
            "No core apps are declared."
            if not services
            else "Missing app manifests for " + ", ".join(missing)
            if missing
            else "; ".join(admission["reasons"])
        )
    )
    return {
        "ready": ready,
        "error": error,
        "services": [service.id for service in services],
        "missing": missing,
        "capacity": admission,
    }


def _http_ok(url: str, *, headers: dict[str, str] | None = None) -> bool:
    try:
        request = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 400
    except (OSError, urllib.error.URLError):
        return False


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15,
) -> tuple[int, dict]:
    """Call a fixed local integration endpoint without logging its payload."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        method=method,
        data=data,
        headers={
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if data else {}),
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except (ValueError, OSError):
            return exc.code, {}
    except (OSError, urllib.error.URLError, ValueError):
        return 0, {}


def _stream_chat_ok(url: str, payload: dict, headers: dict[str, str]) -> bool:
    """Require at least one OpenAI-compatible SSE delta and a clean terminator."""
    request = urllib.request.Request(
        url,
        method="POST",
        data=json.dumps({**payload, "stream": True}).encode("utf-8"),
        headers={"Accept": "text/event-stream", "Content-Type": "application/json", **headers},
    )
    saw_delta = False
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if response.status != 200:
                return False
            for raw in response:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                value = line[5:].strip()
                if value == "[DONE]":
                    return saw_delta
                try:
                    event = json.loads(value)
                except ValueError:
                    continue
                if isinstance(event.get("choices"), list):
                    saw_delta = True
    except (OSError, urllib.error.URLError):
        return False
    return False


CHAT_ATTEMPTS = 3


def _chat_ok(payload: dict, headers: dict[str, str], *, sleep=time.sleep) -> bool:
    """Stream one short chat, retrying a moment later if the providers stumble.

    FreeLLMAPI already falls through its ranked models, so a failure here means
    every model it tried failed at once, usually a brief outage at a provider.
    """
    for attempt in range(CHAT_ATTEMPTS):
        if _stream_chat_ok("http://127.0.0.1:4000/v1/chat/completions", payload, headers):
            return True
        if attempt + 1 < CHAT_ATTEMPTS:
            sleep(20)
    return False


EMBEDDING_ATTEMPTS = 4
EMBEDDING_TIMEOUT = 120


def _embedding_ok(headers: dict[str, str], *, sleep=time.sleep, dimensions: int = 0) -> bool:
    """Ask for one embedding, allowing for the model's first load into memory.

    The first request after Ollama starts loads the model, which can take well
    over a minute on a CPU; a short timeout reported a healthy install as failed.
    """
    dimensions = dimensions or local_models.embedding_model().dimensions
    for attempt in range(EMBEDDING_ATTEMPTS):
        status, embedding = _http_json(
            "http://127.0.0.1:4000/v1/embeddings",
            "POST",
            {"model": "mu3lab-embed", "input": "Mu3Lab readiness check"},
            headers=headers,
            timeout=EMBEDDING_TIMEOUT,
        )
        vectors = embedding.get("data") if isinstance(embedding, dict) else None
        first = vectors[0] if isinstance(vectors, list) and vectors and isinstance(vectors[0], dict) else {}
        vector = first.get("embedding")
        if (
            status == 200
            and isinstance(vector, list)
            and len(vector) == dimensions
            and all(isinstance(value, (int, float)) for value in vector)
        ):
            return True
        if attempt + 1 < EMBEDDING_ATTEMPTS:
            sleep(10)
    return False


def _stopped_service(runtime: RuntimePaths, service_ids: list[str]) -> str:
    """Name the first checked service someone stopped from the dashboard, if any."""
    control = ControlState.runtime(runtime)
    if not control:
        return ""
    registry = load()
    for service_id in service_ids:
        if (control.installation(service_id) or {}).get("state") == "stopped":
            return registry.get(service_id).name
    return ""


def _turned_off(runtime: RuntimePaths) -> str:
    """Name a service the checks need that someone turned off from the dashboard."""
    checked = [by_capability(name).id for name in ("model_proxy", "model_runner", "provider_gateway")]
    return _stopped_service(runtime, [*checked, chat_ops.default_app().id])


def _verify_services(runtime: RuntimePaths) -> tuple[bool, str]:
    """Check what setup wires up by itself, none of which needs a provider key."""
    litellm_env = read_runtime_env(runtime.projects / by_capability("model_proxy").id / ".env")
    key = litellm_env.get("LITELLM_MASTER_KEY", "")
    if not key or not _http_ok("http://127.0.0.1:4000/v1/models", headers={"Authorization": f"Bearer {key}"}):
        return False, "LiteLLM did not expose its authenticated model registry"
    if not _http_ok("http://127.0.0.1:11434/api/tags"):
        return False, "Ollama model registry did not answer"
    chat = chat_ops.default_app()
    name = chat.manifest.name
    health = load().get(chat.id).health
    if health.get("kind") == "http" and not _http_ok(str(health["url"]), headers=health.get("headers") or {}):
        return False, f"{name} did not answer its private health endpoint"
    oidc = chat.manifest.sign_in.oidc
    chat_env = read_runtime_env(runtime.projects / chat.id / ".env")
    if oidc and not all(chat_env.get(key) for key in (oidc.env.client_id, oidc.env.client_secret)):
        return False, f"{name}'s Authentik sign-in configuration is incomplete"
    return True, ""


def _verify_platform(runtime: RuntimePaths, wiring: dict) -> tuple[bool, str]:
    """Check application-level contracts after container health has passed."""
    ok, detail = _verify_services(runtime)
    if not ok:
        return False, detail
    key = read_runtime_env(runtime.projects / by_capability("model_proxy").id / ".env").get("LITELLM_MASTER_KEY", "")
    chat = chat_ops.default_app()
    name = chat.manifest.name
    local = local_models.local_only(runtime)
    if not wiring["chat_configured"]:
        if local:
            return False, "Local only is on, but no local chat model is chosen"
        return False, "Waiting for at least one external inference-provider key"
    # Local only: chat goes to the local model and FreeLLMAPI holds no usable key, by design.
    if not local and not _http_ok("http://127.0.0.1:3001/readyz"):
        return False, "FreeLLMAPI has no currently usable configured provider"
    headers = {"Authorization": f"Bearer {key}"}
    chat_payload = {
        "model": CHECK_MODEL,
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": PROBE_MAX_TOKENS,  # reasoning models think first; 4 tokens left them empty
        "temperature": 0,
    }
    if not _chat_ok(chat_payload, headers):
        if local:
            return (
                False,
                f"The local chat model did not answer a short streamed chat through LiteLLM ({CHAT_ATTEMPTS} tries).",
            )
        return False, (
            f"No AI provider answered a short streamed chat through LiteLLM and FreeLLMAPI ({CHAT_ATTEMPTS} tries). "
            "If your providers are working, run the check again in a few minutes."
        )
    if not _embedding_ok(headers):
        return False, "The local embedding model did not return vectors through LiteLLM"
    host = tailnet_dns_name()
    if not host:
        return False, f"The private hostname disappeared before {name} route verification"
    if chat.manifest.route and chat.manifest.route.https_port not in tailnet_serve_ports():
        return False, f"{name}'s private Tailscale route is not published"
    return (
        True,
        f"Private {name} route, streamed chat and embeddings passed live checks. Authentik sign-in is configured; "
        f"it is confirmed the first time you sign in to {name}.",
    )


SIGN_IN_POLL_SECONDS = 5


def _images(service: Service, root: Path) -> list[str]:
    """The images this app's install will run: its kept release, else the approved one for its build."""
    paths = RuntimePaths()
    variant = app_mode(paths.projects / service.id, service.manifest.service.uses_gpu)
    release = app_releases.installed(service, root, paths) or app_releases.approved(service, root, variant)
    return list(release.images.values())


class _DownloadsAhead:
    """Download every core app's images, in install order, while the job waits and installs.

    A new install queues the core job before the owner's sign-in exists, so
    the big AI images download during the rest of setup and after the
    terminal hands off. Anything that fails here is downloaded again by the
    app's own install, which falls back to Docker's pull.
    """

    def __init__(self, services: list[Service], root: Path, job_id: str, log: Callable[[str], None]) -> None:
        self.services, self.root, self.job_id, self.log = services, root, job_id, log
        self.ready = {service.id: threading.Event() for service in services}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="mu3lab-core-downloads", daemon=True)

    def _run(self) -> None:
        downloads = ImageDownloadStore.runtime()
        try:
            for service in self.services:
                if self.stop.is_set():
                    return

                def report(snapshot: dict, service_id: str = service.id) -> None:
                    if downloads:
                        downloads.update(service_id, self.job_id, snapshot)

                try:
                    images = _images(service, self.root)
                    image_fetch.fetch_images(
                        images, RuntimePaths().runtime / "image-cache", self.log, report=report, stop=self.stop
                    )
                except image_fetch.Paused:
                    return
                except Exception as exc:  # the app's own install downloads it again
                    self.log(f"{service.name}: early download stopped ({redact(str(exc))}); retried when it installs.")
                finally:
                    self.ready[service.id].set()
        finally:
            for event in self.ready.values():
                event.set()

    def wait(self, service_id: str) -> None:
        while not self.ready[service_id].wait(SIGN_IN_POLL_SECONDS):
            job_guard.checkpoint()


def _sign_in_ready(job_id: str, actor: str) -> bool:
    """Whether the core apps can install: the dashboard is protected and, for setup's own job, the owner is known."""
    provisioning = ProvisioningStore.runtime()
    if provisioning is None:
        return True
    phases = {item["phase_id"]: item["actual_state"] for item in provisioning.summary()["phases"]}
    if phases.get("dashboard_protection") != "verified":
        return False
    if actor != "bootstrap":
        return True
    return workflow_secrets.job_identity(job_id) is not None or owner_identity() is None


def _wait_for_sign_in(job_id: str, actor: str, log: Callable[[str], None]) -> None:
    if _sign_in_ready(job_id, actor):
        return
    log("Downloading the core apps; they install once sign-in setup has finished.")
    while not _sign_in_ready(job_id, actor):
        job_guard.checkpoint()
        time.sleep(SIGN_IN_POLL_SECONDS)


def app_progress(store: JobStore, job: dict, downloads: ImageDownloadStore | None) -> list[dict]:
    """Where each core app is in the core job, for the dashboard's Home page."""
    job_id = str(job["id"])
    started, verified = "", set()
    for event in store.events(job_id, limit=1000):
        kind, detail = str(event.get("event") or ""), str(event.get("detail") or "")
        if kind == "step.started" and detail.startswith("Installing "):
            started = detail.removeprefix("Installing ").rstrip(".")
        elif kind == "step.verified":
            verified.add(detail)
    finished = job.get("state") in {"succeeded", "waiting_for_confirmation"}
    failed = job.get("state") in {"failed", "cancelled"}
    progress = downloads.for_job(job_id) if downloads else {}
    apps = []
    for service in core_services():
        download = progress.get(service.id)
        if finished or service.id in verified:
            state = "ready"
        elif service.name == started:
            state = "failed" if failed else "installing"
        elif download and download["state"] == "done":
            state = "downloaded"
        elif download and not failed:
            state = "downloading"
        else:
            state = "waiting"
        apps.append(
            {
                "service_id": service.id,
                "name": service.name,
                "state": state,
                "download": download if state == "downloading" else None,
            }
        )
    return apps


def _run(
    store: JobStore,
    job_id: str,
    actor: str,
    root: Path,
    logger: Callable[[str], None] | None = None,
    worker_id: str = "",
) -> None:
    """Install each declared core app under one durable parent job."""
    log = logger or (lambda line: store.append_event(job_id, "log", line))
    provisioning = ProvisioningStore.runtime()
    current = "prepare"
    try:
        if provisioning:
            provisioning.update("core", "running", detail="Installing the curated core suite.")
        store.transition(job_id, "running", actor=actor, detail="Core suite execution started.")
        checked = plan(root)
        if not checked["ready"]:
            raise ValueError("Core suite blocked: " + checked["error"])
        registry = load()
        control = ControlState.runtime()
        parent = {"id": job_id}
        services = core_services(registry)
        ahead = _DownloadsAhead(services, root, job_id, log)
        ahead.thread.start()
        try:
            _wait_for_sign_in(job_id, actor, log)
            for service in services:
                current = service.id
                ahead.wait(service.id)
                if worker_id and not store.heartbeat(job_id, worker_id, step_id=current):
                    raise RuntimeError("job lease was lost")
                store.append_event(job_id, "step.started", f"Installing {service.name}.")
                if not run_install(store, control, parent, service, registry, actor, root, complete_job=False):
                    if provisioning:
                        provisioning.update(
                            "core",
                            "failed",
                            error=f"{service.name} installation failed; see the core job for details.",
                        )
                    return
                log(f"{service.name}: installed and verified")
                store.append_event(job_id, "step.verified", service.id)
        finally:
            ahead.stop.set()
        runtime = RuntimePaths()
        wiring = configure_wiring(runtime, registry.catalog)
        if not wiring["chat_configured"]:
            # Setup ends with what it can do by itself. Adding a provider is the
            # owner's step; it queues its own verification job when it passes.
            verified, detail = _verify_services(runtime)
            if verified:
                detail = "Core apps installed. Add an AI provider to finish the chat checks."
                if provisioning:
                    _mark_verified(provisioning, "core", "Core services and their private routes are healthy.")
                    provisioning.update("configuration", "waiting_for_user", detail=detail)
                store.transition(job_id, "succeeded", actor=actor, detail=detail)
                return
        else:
            verified, detail = _verify_platform(runtime, wiring)
        if not verified:
            store.transition(job_id, "failed", actor=actor, detail=detail)
            if provisioning:
                provisioning.update("core", "failed", detail=detail, error=detail)
            return
        if provisioning:
            _mark_verified(provisioning, "core", "Core services and private integration checks passed.")
            _mark_verified(provisioning, "verification", detail)
        store.transition(
            job_id, "succeeded", actor=actor, detail="Core suite installed and passed application-level checks."
        )
    except (OSError, ValueError, RuntimeError) as exc:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=f"Core setup failed during {current}: {redact(str(exc))}",
            error_code="core_executor_failure",
            step_id=current,
        )
        if provisioning:
            provisioning.update("core", "failed", error="Core installation failed; see the core job for details.")


def start(
    store: JobStore,
    actor: str,
    root: Path,
    idempotency_key: str | None = None,
    *,
    actor_subject: str = "",
    prepare=None,
) -> dict[str, str]:
    """Queue core reconciliation; the persistent worker owns execution."""
    del root  # retained in the public call shape while release layout is migrated
    return store.create(
        kind="lifecycle",
        service_id="core-suite",
        action="install",
        actor=actor,
        actor_subject=actor_subject,
        namespace="core.install",
        prepare=prepare,
        detail="Reconcile the reviewed core platform",
        idempotency_key=idempotency_key,
    )


def start_verify(
    store: JobStore, actor: str, idempotency_key: str | None = None, *, actor_subject: str = ""
) -> dict[str, str]:
    """Queue contract verification without pulling or recreating services."""
    return store.create(
        kind="verification",
        service_id="core-suite",
        action="verify",
        actor=actor,
        actor_subject=actor_subject,
        namespace="core.verify",
        detail="Verify live core platform contracts",
        idempotency_key=idempotency_key,
    )


def _mark_verified(provisioning: ProvisioningStore, phase_id: str, detail: str) -> None:
    """Record a passing check, even when an earlier check of this phase failed.

    A failed phase may only move on by being run again, so a passing re-check
    is recorded as a run that then verified, never a jump from failed.
    """
    provisioning.update(phase_id, "running", detail=detail)
    provisioning.update(phase_id, "verified", detail=detail)


def _run_verify(store: JobStore, job_id: str, actor: str) -> None:
    provisioning = ProvisioningStore.runtime()
    store.transition(job_id, "running", actor=actor, detail="Live platform verification started.", step_id="verify")
    try:
        runtime = RuntimePaths()
        # Turning an app off is a choice, not a broken setup: note it without raising a warning.
        stopped = _turned_off(runtime)
        if stopped:
            detail = f"{stopped} is turned off. Start it from Apps to run these checks."
            if provisioning:
                provisioning.update("verification", "running", detail=detail)
                provisioning.update("verification", "waiting_for_user", detail=detail)
            store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
            return
        wiring = configure_wiring(runtime)
        ok, detail = _verify_platform(runtime, wiring)
        if not ok:
            if provisioning:
                provisioning.update("verification", "failed", detail=detail, error=detail)
            store.transition(
                job_id,
                "failed",
                actor=actor,
                detail=detail,
                error_code="platform_verification_failed",
                step_id="verify",
            )
            return
        if provisioning:
            _mark_verified(provisioning, "core", "Core services remain configured and reachable.")
            _mark_verified(provisioning, "verification", detail)
        store.transition(job_id, "succeeded", actor=actor, detail=detail, step_id="complete")
    except (OSError, ValueError, RuntimeError) as exc:
        detail = "Platform verification failed safely: " + redact(str(exc))
        if provisioning:
            provisioning.update("verification", "failed", error=detail)
        store.transition(
            job_id, "failed", actor=actor, detail=detail, error_code="platform_verification_failed", step_id="verify"
        )


def execute_claimed(store: JobStore, job: dict, worker_id: str, root: Path) -> None:
    """Dispatch one already-claimed, allowlisted core job."""
    if job.get("service_id") != "core-suite" or job.get("action") not in {"install", "verify"}:
        store.transition(
            str(job["id"]),
            "failed",
            actor=worker_id,
            detail="The worker rejected an unsupported job.",
            error_code="unsupported_job",
        )
        return
    if job.get("action") == "verify":
        _run_verify(store, str(job["id"]), str(job.get("actor") or "system"))
        return
    _run(store, str(job["id"]), str(job.get("actor") or "system"), root, worker_id=worker_id)
