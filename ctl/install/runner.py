"""Running the steps: the install job, resuming waits, and handing the core apps to the worker."""

from __future__ import annotations

from ctl.catalog.platform_apps import by_capability
from ctl.host import privilege
from ctl.install import dispatch, images, steps

# The core apps start downloading in the worker once Authentik is running:
# every foundation image is in place by then, so they never slow the steps
# the owner is waiting on, and they keep going after the terminal hands off.
CORE_LAUNCH_AFTER = by_capability("identity_provider").id
CORE_ACTIVE_STATES = {"queued", "running", "waiting_for_confirmation", "succeeded"}


def launch_core_setup(ctx: dict) -> None:
    """Queue the worker's core job once, and give it the owner as soon as one exists.

    The job downloads every core image straight away but installs nothing
    until the dashboard is protected (see ``core_setup``), so it can start
    before the owner's Authentik account exists.
    """
    from ctl.engine.core_setup import start as start_core_setup
    from ctl.household.people import owner_identity
    from ctl.store import workflows as workflow_secrets
    from ctl.tasks.jobs import JobStore

    store = JobStore.runtime()
    if store is None:
        return
    bootstrap_root = ctx.get("root")
    active = [item for item in store.jobs_for_service("core-suite", limit=100) if item["state"] in CORE_ACTIVE_STATES]
    if active:
        job_id = str(active[0]["id"])
    elif bootstrap_root:
        job_id = start_core_setup(store, "bootstrap", bootstrap_root)["id"]
        ctx["emit"]({"type": "log", "id": "_install_", "line": "started durable core-platform reconciliation"})
    else:
        ctx["emit"](
            {"type": "log", "id": "_install_", "line": "core-platform launch deferred: bootstrap root unavailable"}
        )
        return
    # Core apps that create the owner's own account (Open WebUI) need to know who that is.
    owner = owner_identity()
    if owner and workflow_secrets.job_identity(job_id) is None:
        workflow_secrets.save_job_identity(
            job_id,
            owner_uid=owner["owner_uid"],
            email=owner["email"],
            username=owner["username"],
            display_name=owner["display_name"],
        )


def _launch_core_quietly(ctx: dict) -> None:
    """An early start is a head start only; the end of the install launches it again."""
    try:
        launch_core_setup(ctx)
    except Exception as exc:
        ctx["emit"]({"type": "log", "id": "_install_", "line": f"early core-platform launch deferred: {exc}"})


def run_job(job: dict, ctx: dict) -> None:
    """Execute steps in order inside the caller's thread. Mutates job dict:
    step statuses pending→installing→verifying→ready|failed|waiting, plus
    job["events"] JSON lines and job["status"]. Stops at first failed/waiting;
    ctx["wait_input"] blocks the join step until the UI supplies a key or a
    continue signal; ctx["stopped"] aborts between steps."""
    job["status"] = "running"
    if not privilege.has_fresh_sudo():
        job["status"] = "failed"
        ctx["emit"]({"type": "error", "detail": privilege.SESSION_EXPIRED})
        job["error"] = privilege.SESSION_EXPIRED
        return
    job["error"] = ""
    joining = steps.joining()
    start_at = next((i for i, s in enumerate(job["steps"]) if s["status"] not in ("ready",)), 0)
    for step in job["steps"][start_at:]:
        if ctx["stopped"]():
            job["status"] = "cancelled"
            return
        meta = next(m for m in steps.active_steps() if m["id"] == step["id"])
        was_waiting = step["status"] == "waiting"
        step["status"] = "installing"
        ctx["emit"]({"type": "step", "id": step["id"], "status": "installing"})
        try:
            check = meta["check"](ctx)
        except Exception as exc:
            _finish_step(job, ctx, step, {"ok": False, "error": f"check crashed: {exc}"})
            job["status"] = "failed"
            return
        action = dispatch.fix_for_state(step["id"], check.get("state", ""))
        if action == "skip" or check.get("status") == "ok":
            _finish_step(
                job,
                ctx,
                step,
                {
                    "ok": True,
                    "skipped": not was_waiting,
                    "detail": check.get("detail", ""),
                },
            )
            if joining:
                continue
            if step["id"] == images.PREFETCH_AFTER:
                images.start_image_prefetch(ctx)
            elif step["id"] == CORE_LAUNCH_AFTER:
                _launch_core_quietly(ctx)
            continue
        if action == "unknown":
            _finish_step(job, ctx, step, {"ok": False, "error": f"no fix mapped for state {check.get('state')!r}"})
            job["status"] = "failed"
            return
        try:
            result = meta["fix"](check, ctx)
        except Exception as exc:
            _finish_step(job, ctx, step, {"ok": False, "error": f"fix crashed: {exc}"})
            job["status"] = "failed"
            return
        if result.get("waiting"):
            # Join steps may resolve via user input: block here until the UI
            # supplies a key/continue, then run the fix ONCE more.
            prompt = result.get("prompt", {})
            if prompt.get("kind") == "tailscale_login" and ctx.get("wait_input"):
                step["status"] = "waiting"
                step["prompt"] = prompt
                ctx["emit"]({"type": "prompt", "id": step["id"], "prompt": prompt})
                ctx["wait_input"](step["id"])  # returns on key, continue, or kill
                if ctx["stopped"]():
                    job["status"] = "cancelled"
                    return
                # Approval can finish while the worker is paused.  The check
                # captured before the browser flow is therefore stale; a
                # fresh probe must decide whether the step is already ready
                # before reusing the join fix and its old worker result.
                try:
                    check = meta["check"](ctx)
                except Exception as exc:
                    _finish_step(job, ctx, step, {"ok": False, "error": f"resume check crashed: {exc}"})
                    job["status"] = "failed"
                    return
                if check.get("status") == "ok" or dispatch.fix_for_state(step["id"], check.get("state", "")) == "skip":
                    result = {"ok": True, "detail": check.get("detail", "")}
                else:
                    result = meta["fix"](check, ctx)  # retry after browser approval
                if result.get("waiting"):
                    _finish_step(job, ctx, step, result)
                    job["status"] = "waiting"
                    return
            else:
                _finish_step(job, ctx, step, result)
                job["status"] = "waiting"
                return
        if not result.get("ok"):
            _finish_step(job, ctx, step, result)
            job["status"] = "failed"
            return
        step["status"] = "verifying"
        ctx["emit"]({"type": "step", "id": step["id"], "status": "verifying"})
        readiness = meta.get("readiness")
        if callable(readiness):
            readiness_result = readiness(ctx, step)
            if not readiness_result.get("ok"):
                _finish_step(job, ctx, step, readiness_result)
                job["status"] = "failed"
                return
        try:
            verify = meta["check"](ctx)
        except Exception as exc:
            _finish_step(job, ctx, step, {"ok": False, "error": f"verify crashed: {exc}"})
            job["status"] = "failed"
            return
        # Most steps must verify fully green. Steps with downstream-owned
        # states (docker → checkpoint/networks) pass while any listed state
        # holds — their own work is done, the rest has a dedicated row.
        acceptable = meta.get("verify_ok_states", ("ready",))
        if verify.get("status") != "ok" and verify.get("state") not in acceptable:
            _finish_step(
                job, ctx, step, {"ok": False, "error": "fix ran but verify still red: " + verify.get("detail", "")}
            )
            job["status"] = "failed"
            return
        _finish_step(
            job,
            ctx,
            step,
            {
                "ok": True,
                "detail": verify.get("detail", ""),
            },
        )
        if joining:
            continue
        if step["id"] == images.PREFETCH_AFTER:
            images.start_image_prefetch(ctx)
        elif step["id"] == CORE_LAUNCH_AFTER:
            _launch_core_quietly(ctx)
    if joining:
        # Joining only connects this computer: nothing of home's core is started here.
        job["status"] = "ready"
        ctx["emit"]({"type": "summary", "phase": "done", "status": "ready", "detail": "This computer joined."})
        return
    # The owner exists now: hand them to the core job before the dashboard
    # is marked protected, which is what lets that job start installing.
    from ctl.engine.provisioning import ProvisioningStore

    provisioning = ProvisioningStore.runtime()
    try:
        launch_core_setup(ctx)
    except Exception as exc:
        if provisioning:
            provisioning.update("core", "failed", error="Could not launch core reconciliation.")
        ctx["emit"]({"type": "log", "id": "_install_", "line": f"core-platform launch deferred: {type(exc).__name__}"})
    # The bootstrap and dashboard now share a durable workflow record.  The
    # early bootstrap UI may still be closed or refreshed, but the real
    # dashboard can always explain exactly what remains after hand-off.
    if provisioning:
        current = {item["phase_id"]: item["actual_state"] for item in provisioning.summary()["phases"]}
        if current.get("foundation") != "verified":
            provisioning.update(
                "foundation", "verified", detail="Host foundation, private ingress, and tailnet route are ready."
            )
        if current.get(by_capability("password_store").id) != "verified":
            provisioning.update(
                by_capability("password_store").id,
                "verified",
                detail="Vaultwarden owner and private route were confirmed during bootstrap.",
            )
        if current.get("tailscale") != "verified":
            provisioning.update(
                "tailscale", "verified", detail="Tailscale and private HTTPS routing passed bootstrap checks."
            )
        if current.get("identity") != "verified":
            provisioning.update(
                "identity", "verified", detail="Dashboard identity protection was verified through Authentik."
            )
        if current.get("dashboard_protection") != "verified":
            provisioning.update(
                "dashboard_protection", "verified", detail="An Authentik-protected dashboard request was verified."
            )
        # A late bootstrap completion must never erase progress made by the
        # durable worker while the bootstrap page was still open.
        if current.get("core") == "pending":
            provisioning.update("core", "pending", detail="Core platform reconciliation will start automatically.")
        if current.get("configuration") == "pending":
            provisioning.update(
                "configuration",
                "pending",
                detail="Inference-provider enrollment will be requested only after core services start.",
            )
        if current.get("verification") == "pending":
            provisioning.update(
                "verification", "pending", detail="Mu3Lab will verify routes and application contracts before handoff."
            )
    job["status"] = "ready"
    ctx["emit"](
        {
            "type": "summary",
            "phase": "done",
            "status": "ready",
            "detail": "Foundation complete; Mu3Lab is finishing its durable core setup in the private dashboard.",
        }
    )


def _finish_step(job: dict, ctx: dict, step: dict, result: dict) -> None:
    # Write-on-transition (logs excepted): every terminal state sets ALL of
    # status/error/prompt/detail, so a retried step can never display a
    # previous attempt's error under a new success. Logs accumulate only.
    if result.get("waiting"):
        step["status"] = "waiting"
        step["prompt"] = result.get("prompt", {})
        step["error"] = ""
        step["detail"] = ""
        ctx["emit"]({"type": "prompt", "id": step["id"], "prompt": step["prompt"]})
    elif result.get("ok"):
        step["status"] = "ready"
        step["error"] = ""
        step["prompt"] = None
        if result.get("skipped"):
            step["detail"] = "already done — skipped"
        else:
            step["detail"] = result.get("detail", "")
        if step.get("progress"):
            step["progress"]["phase"] = "complete"
        ctx["emit"]({"type": "step", "id": step["id"], "status": "ready", "skipped": bool(result.get("skipped"))})
    else:
        step["status"] = "failed"
        step["error"] = result.get("error", "unknown error")
        step["prompt"] = None
        if step.get("progress"):
            step["progress"]["phase"] = "failed"
        ctx["emit"]({"type": "step", "id": step["id"], "status": "failed", "error": step["error"]})


def new_job() -> dict:
    """Blank job with one entry per STEPS id (UI renders rows from this)."""
    return {
        "id": "",
        "status": "queued",
        "error": "",
        "steps": [
            {
                "id": m["id"],
                "label": m["label"],
                "phase": steps.phase_of(m["id"]),
                "status": "pending",
                "log": [],
                "prompt": None,
                "error": "",
                "detail": "",
                "progress": None,
            }
            for m in steps.active_steps()
        ],
        "events": [],
        "inputs": {},
    }
