"""Install any core or optional catalog app through its manifest and shared rules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import yaml

from ctl.catalog.registry import Registry, Service, load
from ctl.catalog.service_config import missing_required
from ctl.chat.chat_ops import sync_agents
from ctl.chat.mcp_ops import preenable, sync_application
from ctl.engine import image_fetch, machine_layout
from ctl.engine.compose import Compose
from ctl.engine.hooks import HookContext, StartPlan, StepFailed, load_app_hooks
from ctl.engine.image_downloads import ImageDownloadStore
from ctl.engine.jobs import _append_runtime_diagnostics, _event, _fail, _failure_code, _job_log, _start_failure_message
from ctl.engine.project import Facts
from ctl.engine.rewire import rewire_consumers
from ctl.engine.routes import apply as apply_route
from ctl.engine.runtime import render_rules
from ctl.engine.service_state import tailnet_dns_name
from ctl.host import actions
from ctl.host.compute import app_mode
from ctl.host.runtime import RuntimePaths
from ctl.household.identity import installed, mode_for, sync_sign_in
from ctl.integrations.authentik import Authentik, AuthentikError
from ctl.lifecycle import app_control, app_releases
from ctl.lifecycle.health import wait_healthy
from ctl.lifecycle.signin_check import SignInError, verify_sign_in, wait_for_provider
from ctl.machines import agent_client, link
from ctl.machines import registry as machines
from ctl.manifest.catalog import App
from ctl.rules import Rule, rules_for
from ctl.status import setup_checks
from ctl.store import onboarding as onboarding_state
from ctl.store import workflows as workflow_secrets
from ctl.store.control_state import ControlState
from ctl.store.workflows import JobIdentity
from ctl.tasks.install_batches import NAMESPACE as BATCH_NAMESPACE
from ctl.tasks.jobs import JobStore, job_params, redact


def context(
    app: App,
    facts: Facts,
    rules: list[Rule],
    owner: JobIdentity | None,
    log: Callable[[str], None],
    stage: Callable[[str, str], None],
) -> HookContext:
    facts = facts.for_app(app)  # callers share one Facts across apps; each app's own machine answers its settings
    project = facts.paths.projects / app.id

    def rerender() -> None:
        render_rules(app, facts, rules, owner)

    def reregister() -> None:
        sync_sign_in(facts.catalog, facts.dns_name, Authentik.runtime(), facts.paths, app_id=app.id)

    return HookContext(
        app,
        project,
        Compose(project, gpu_mode=app_mode(project, app.manifest.service.uses_gpu, facts.card)),
        log,
        stage,
        owner,
        facts,
        rerender=rerender,
        reregister_sign_in=reregister,
    )


def _settle_machine(
    service: Service, state: ControlState | None, job: dict, paths: RuntimePaths
) -> tuple[machines.Machine | None, bool]:
    """The machine a catalog app installs on, with the placement recorded; True when this job placed it.

    The job names the machine (the person's choice, or the suggestion settled when it was queued).
    Without one the app stays where it is placed, and a retry of setup stays where it is. The rules
    are checked again now, since a machine may have gone to sleep since the request was made.
    Core apps and a computer with no machines recorded are home's, and nothing is recorded for them.
    """
    if state is None or service.stage != "optional":
        return None, False
    picked = job_params(job).get("machine", "")
    before = state.placed_on(service.id)
    if not picked and job.get("action") == "retry_setup":
        picked = str(before["id"]) if before else ""
        if not picked:
            return None, False
    try:
        machine_id = machine_layout.chooser(paths)(service.id, picked)
    except ValueError as exc:
        raise StepFailed("choose_machine", "machine_not_allowed", str(exc)) from exc
    if not machine_id:
        return None, False
    machine = machines.get(machine_id, paths)
    if machine.is_home:
        state.unplace_app(service.id)  # a leftover placement from an earlier try
        return machine, False
    state.place_app(service.id, machine.id, None)
    return machine, before is None


def _abandon_machine(
    service_id: str,
    machine: machines.Machine,
    state: ControlState | None,
    paths: RuntimePaths,
    log: Callable[[str], None],
) -> None:
    """Take a failed install off another machine: its containers, its project folder there, and its placement.

    Best effort: the machine may be the reason the install failed. The placement goes either way, so
    nothing is recorded for an app that isn't installed; its data folder is left, as for any failed install.
    """
    project = paths.projects / service_id
    if (project / "docker-compose.yml").is_file():
        rc, _output = actions.compose_down(project, log)
        if rc:
            log(f"Some of {service_id}'s containers may still be on {machine.name}.")
    try:
        agent_client.AgentClient(machine, paths).delete_project(service_id)
    except agent_client.MachineUnreachable as exc:
        log(f"{service_id}'s files may still be on {machine.name}: {exc.detail}")
    if state:
        state.unplace_app(service_id)


def run_install(
    store: JobStore,
    state: ControlState | None,
    job: dict,
    service: Service,
    registry: Registry,
    actor: str,
    root: Path,
    *,
    complete_job: bool = True,
) -> bool:
    """Install one app; a core-suite caller retains completion of the shared parent job."""
    job_id = str(job["id"])
    stage_name, failure_code = "validate_service", "manifest_invalid"
    log = _job_log(store, job_id)
    project: Path | None = None
    machine: machines.Machine | None = None
    placed_here = False

    def stage(name: str, detail: str) -> None:
        nonlocal stage_name
        stage_name = name
        _event(store, job_id, name, detail)

    try:
        if service.stage not in {"core", "optional"}:
            raise StepFailed(
                "validate_service", "install_not_supported", "This service is installed by the foundation workflow."
            )
        app = registry.catalog.get(service.id)
        rules = rules_for(app.manifest)
        missing = missing_required(service)
        if missing:
            raise StepFailed(
                "validate_configuration",
                "configuration_required",
                "Required configuration is missing: " + ", ".join(missing),
            )
        paths = RuntimePaths()
        owner = workflow_secrets.job_identity(job_id, paths)
        account_mode = app.manifest.account.mode
        if (
            (account_mode in {"environment_bootstrap", "api_bootstrap"} and app.manifest.account.needs_owner)
            or any(rule.needs_owner for rule in rules)
        ) and not owner:
            raise StepFailed(
                "account_preflight",
                "identity_email_missing",
                "A verified Authentik email is required. Sign out, sign back in, and retry.",
            )
        if owner:
            owner = onboarding_state.remember_owner(app.id, owner, paths)
        owner_uid = owner["owner_uid"] if owner else ""
        prior_install = state.installation(app.id) if state else None
        if state:
            initialization = (
                "initializing"
                if account_mode in {"environment_bootstrap", "api_bootstrap"}
                else "awaiting_user"
                if account_mode == "oidc_first_login"
                else "not_required"
            )
            state.set_initialization(app.id, account_mode, initialization, job_id=job_id, owner_uid=owner_uid)
            state.set_installation(app.id, "installing", job_id=job_id)
        stage("validate_service", "Curated service contract accepted.")
        machine, placed_here = _settle_machine(service, state, job, paths)
        failure_code = "materialize_failed"
        stage("materialize_runtime", "Preparing the curated runtime project.")
        facts = Facts(tailnet_dns_name(), paths, registry.catalog)
        project = render_rules(app, facts, rules, owner)
        app_releases.align(service, root, paths)
        ctx = context(app, facts, rules, owner, log, stage)
        hooks = load_app_hooks(app)
        for rule in rules:
            rule.before_start(ctx)
        # A choice the owner still has to make does not stop a catalog app's install; it is left stopped at the end.
        setup = setup_checks.first_missing(ctx, rules) if service.stage == "optional" else None
        failure_code = "compose_invalid"
        stage("validate_configuration", "Validating generated Compose configuration.")
        rc, output = ctx.compose.validate(log)
        if rc:
            raise StepFailed(stage_name, failure_code, f"Compose validation failed: {output}")
        failure_code = "image_pull_failed"
        stage("pull_images", "Downloading pinned application images.")
        rc, output = download_images(project, app.id, job_id, log, compose=ctx.compose)
        if rc:
            raise StepFailed(stage_name, failure_code, f"Image pull failed: {output}")
        failure_code = "image_digest_failed"
        stage("resolve_digests", "Resolving images to immutable OCI digests.")
        images = app_releases.pin(service, root, log, paths, gpu_mode=ctx.compose.gpu_mode)
        if state:
            state.set_installation(app.id, "starting", job_id=job_id, manifest_version="3", image_digests=images)
        if app.manifest.sign_in.method == "oidc":
            failure_code = "sign_in_unavailable"
            stage("authentik_ready", "Waiting for Authentik to publish this app's sign-in.")
            ctx.reregister_sign_in()
            wait_for_provider(facts.dns_name, app.id)
        plan = StartPlan()
        for rule in rules:
            rule.plan_start(ctx, plan)
        if state and account_mode == "environment_bootstrap" and not ctx.notes.get("first_admin"):
            state.set_initialization(app.id, account_mode, "existing_account", job_id=job_id, owner_uid=owner_uid)
        failure_code = "compose_start_failed"
        stage("start_service", "Starting application containers.")
        timeout = app.manifest.service.start_timeout_seconds

        def start(recreate: bool, build: bool = False) -> tuple[int, str]:
            return ctx.compose.up(
                log,
                wait_seconds=timeout if plan.wait else None,
                services=plan.services,
                env=plan.env,
                extra=plan.extra_files,
                recreate=recreate,
                build=build,
            )

        # Install and update rebuild source-built images, so a changed Dockerfile is not left behind.
        rc, output = start(bool(prior_install), build=True)
        if rc and _failure_code("", output) == "dependency_unhealthy":
            stage("start_service", "A container stopped during its first start; waiting for its restart.")
            rc, output = start(False)
        if rc:
            raise StepFailed(stage_name, _failure_code(failure_code, output), _start_failure_message(output))
        if machine is not None and (not machine.is_home or (state and state.placements())):
            # Its networks exist now, and everything after this (set-up calls, the health check) reaches the app through the link.
            failure_code = "machine_link_failed"
            stage("link_machine", f"Connecting {machine.name} to this computer.")
            try:
                link.refresh_all(log, paths)
            except link.LinkError as exc:
                raise StepFailed(stage_name, failure_code, f"The connection to {machine.name} failed: {exc}") from exc
            failure_code = "compose_start_failed"

        def finish_start() -> None:
            stage(
                "account_cleanup" if plan.env or plan.extra_files else "start_service",
                "Starting all containers without first-start settings.",
            )
            rc, output = ctx.compose.up(log, wait_seconds=timeout, recreate=bool(plan.env or plan.extra_files))
            if rc:
                raise StepFailed(
                    stage_name, "account_verification_failed" if plan.env else "compose_start_failed", output
                )

        try:
            for rule in rules:
                rule.after_start(ctx)
        except (StepFailed, OSError, ValueError, RuntimeError):
            # Even failed account verification must not leave bootstrap credentials running.
            if plan.needs_final_start:
                finish_start()
            raise
        if plan.needs_final_start:
            finish_start()
        if account_mode == "api_bootstrap":
            failure_code = "account_provisioning_failed"
            stage("account_bootstrap", "Provisioning the application account and first-run defaults.")
            detail = hooks.bootstrap_account(ctx)
            stage("account_verified", detail)
            if state:
                state.set_initialization(app.id, account_mode, "ready", job_id=job_id, owner_uid=owner_uid)
        if state:
            state.set_installation(app.id, "verifying", job_id=job_id, manifest_version="3", image_digests=images)
        failure_code = "health_check_failed"
        stage("verify_application", "Waiting for application health.")
        healthy, detail = wait_healthy(service)
        if not healthy:
            raise StepFailed(
                stage_name, _failure_code(failure_code, detail), f"Application did not become healthy: {detail}"
            )
        for rule in rules:
            rule.after_healthy(ctx)
        hooks.after_healthy(ctx)
        failure_code = "route_configuration_failed"
        stage("configure_route", "Publishing private HTTPS route.")
        routed, detail = apply_route(registry, service, root, log)
        if not routed:
            raise StepFailed(stage_name, failure_code, detail)
        if app.manifest.gated:
            failure_code = "sign_in_unavailable"
            stage("authentik_ready", "Publishing this app's protected sign-in.")
            ctx.reregister_sign_in()
        failure_code = "sign_in_failed"
        stage("verify_sign_in", "Checking that Authentik sign-in works.")
        detail = verify_sign_in(app.id, facts.dns_name, log)
        stage("verify_sign_in", detail)
        mode = mode_for(service)
        sso_only = mode in {"native_oidc", "trusted_header"}
        if sso_only:
            onboarding_state.discard_password(app.id, paths)
        if state:
            state.set_installation(
                app.id, "running", job_id=job_id, manifest_version="3", image_digests=images, route_state="ready"
            )
            if sso_only:
                state.set_service_identity(
                    app.id, mode, "ready", owner_uid=owner_uid, job_id=job_id, detail=detail, verified=True
                )
                state.set_initialization(app.id, account_mode, "ready", job_id=job_id, owner_uid=owner_uid)
        stage("finalize", "Application and private route verified.")
        try:
            preenable(app.id, root)
        except (AuthentikError, OSError, ValueError) as exc:
            log(f"The chat connector could not be prepared: {redact(str(exc))}")
        if not sync_application(app.id, running=True, root=root, log=log):
            log("One enabled MCP needs attention after application installation.")
        # Only a live connector earns an assistant, so sync after the connector starts.
        ok, detail = sync_agents(log)
        if not ok:
            log(f"Chat assistants were not updated: {redact(detail)}")
        onboarding_state.mark_configured(app.id, paths)
        # Apps that work with this one (LiteLLM routing speech) pick it up now.
        rewire_consumers(app, registry.catalog, log, paths)
        finished = f"{service.name} installed and verified."
        batch = job.get("request_namespace") == BATCH_NAMESPACE
        if setup:
            setup_checks.remember(app.id, setup, paths)
        else:
            setup_checks.forget(app.id, paths)
        if batch or setup:
            # Apps chosen in Discover are set up one at a time and then wait stopped, so installing
            # many never runs them all at once; the owner starts the ones they want. An app still
            # waiting on the owner's choice waits stopped too, and its card says what to open.
            failure_code = "stop_after_setup_failed"
            stage("stop_after_setup", f"Setup finished; stopping {service.name} until you start it.")
            app_control.stop(service, root, log)
            if state:
                state.set_installation(
                    app.id, "stopped", job_id=job_id, manifest_version="3", image_digests=images, route_state="ready"
                )
            finished = (
                f"{service.name} installed and verified. It needs setup before it starts: {setup.message}"
                if setup
                else f"{service.name} installed and verified; start it when you want to use it."
            )
        if complete_job:
            store.transition(job_id, "succeeded", actor=actor, detail=finished, step_id="finalize")
        return True
    except (StepFailed, AuthentikError, SignInError, OSError, ValueError, RuntimeError, yaml.YAMLError) as exc:
        failure = exc if isinstance(exc, StepFailed) else StepFailed(stage_name, failure_code, str(exc))
        if project is not None and failure.stage in {"start_service", "verify_application", "verify_sign_in"}:
            _append_runtime_diagnostics(store, job_id, project)
        if placed_here and machine is not None:
            _abandon_machine(service.id, machine, state, paths, log)
        _fail(store, state, job_id, service.id, actor, failure.stage, failure.code, failure.message)
        return False


def running(app: App, paths: RuntimePaths) -> bool:
    """Whether Mu3Lab last saw the app running (or running with a problem)."""
    state = ControlState.runtime(paths)
    installation = state.installation(app.id) if state else None
    return bool(installation and installation["state"] in {"running", "degraded"})


def run_periodic(
    store: JobStore, root: Path, log: Callable[[str], None], *, rules: bool = True, app_upkeep: bool = True
) -> None:
    """Run declared maintenance rules for installed apps, isolating each app's failures.

    ``rules`` are the manifest rules (cheap: each compares a stored digest or setting first);
    ``app_upkeep`` is each running app's own ``hooks.periodic``, which talks to the app and so
    runs only when something happened (the worker decides, see ``ctl/worker.py``).
    """
    if not rules and not app_upkeep:
        return
    catalog = load().catalog
    paths = RuntimePaths()
    facts = Facts(tailnet_dns_name(), paths, catalog)
    for app in catalog.apps:
        if not installed(app, paths):
            continue
        try:
            app_rules = rules_for(app.manifest)
            ctx = context(
                app,
                facts,
                app_rules,
                onboarding_state.read(app.id, paths).get("owner"),
                log,
                lambda name, detail: log(f"{name}: {detail}"),
            )
            for rule in app_rules if rules else ():
                detail = rule.periodic(ctx)
                if detail:
                    log(redact(detail))
                    store.record_audit(actor="worker", event="application.rule", detail=redact(detail))
            if app_upkeep and running(app, paths):
                # The app's own upkeep (apps/<id>/hooks.py), only while it runs: it talks to the app.
                detail = load_app_hooks(app).periodic(ctx)
                if detail:
                    log(redact(detail))
                    store.record_audit(actor="worker", event="application.upkeep", detail=redact(detail))
        except (StepFailed, AuthentikError, OSError, ValueError, RuntimeError) as exc:
            log(f"{app.manifest.name} maintenance deferred safely: {redact(str(exc))}")


def download_images(
    project: Path, service_id: str, job_id: str, log: Callable[[str], None], *, compose: Compose | None = None
) -> tuple[int, str]:
    """Download images with Mu3Lab's verified parallel fetcher, else Docker's pull."""
    downloads = ImageDownloadStore.runtime()

    def report(snapshot: dict) -> None:
        if downloads:
            downloads.update(service_id, job_id, snapshot)

    compose = compose or Compose(project)
    rc, images = actions.compose_image_list(project, log, extra_files=compose.overrides())
    if rc == 0 and images:
        try:
            # Into the app's own machine's Docker, which is the one that runs it.
            context = actions.project_context(project)
            image_fetch.fetch_images(
                images, RuntimePaths().runtime / "image-cache", log, report=report, context=context
            )
            return 0, ""
        except image_fetch.FetchError as exc:
            log(f"Fast download unavailable ({exc}); using Docker's own download instead.")
    # Docker's pull reports no totals, so the dashboard shows it without a percentage.
    report({"state": "docker"})
    return actions.compose_pull(project, log, extra_files=compose.overrides())
