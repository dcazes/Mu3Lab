"""The password vault (Vaultwarden), sign-in (Authentik), the browser extension and the sign-in relay."""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ctl.catalog.platform_apps import by_capability
from ctl.engine import service_state
from ctl.engine.project import Facts, render
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.install import common
from ctl.integrations.authentik import Authentik, AuthentikError, password_hash
from ctl.lifecycle import compose_settings
from ctl.manifest.catalog import load as load_app_catalog
from ctl.store.env_secrets import clear_authentik_bootstrap, ensure_authentik_env, read_runtime_env

# home only: sign-in (Authentik) and the vault (Vaultwarden) are home-only apps (placement), so their Docker commands carry no machine


def _authentik_containers(ctx: dict) -> list[dict]:
    """Read container state from Docker's Compose label without secrets."""
    rc, output = actions.docker_container_statuses(by_capability("identity_provider").id)
    if rc != 0:
        return []
    containers = []
    for line in output.splitlines():
        name, _, status = line.partition("\t")
        if name:
            containers.append({"name": name, "status": status or "unknown"})
    return containers


def _authentik_readiness(ctx: dict, step: dict, timeout: int = common.AUTHENTIK_READINESS_TIMEOUT) -> dict:
    """Wait honestly for the first Authentik boot, including migrations.

    Compose only promises that containers have started.  Authentik's own
    health checks plus its HTTP readiness endpoint are the actual completion
    condition.  Connection resets are expected while the server is warming
    up, so this retries through the supplied bounded grace period unless a
    container exits.
    """
    started = time.monotonic()
    previous = ""
    while True:
        if ctx.get("stopped", lambda: False)():
            return {"ok": False, "error": "Authentik readiness wait was stopped."}
        containers = _authentik_containers(ctx)
        summary = "; ".join(f"{item['name']}: {item['status']}" for item in containers)
        if any("Exited" in item["status"] or "Dead" in item["status"] for item in containers):
            return {"ok": False, "error": "Authentik container exited during startup: " + summary}
        health = _authentik_check(ctx)
        elapsed = int(time.monotonic() - started)
        if health.get("status") == "ok":
            common._update_progress(
                ctx,
                step["id"],
                phase="ready",
                activity="Authentik is healthy and accepting requests.",
                timeout_seconds=timeout,
                containers=containers,
            )
            return {"ok": True}
        phase = "Waiting for Authentik's web service" if containers else "Waiting for Authentik containers to appear"
        activity = health.get("detail", "Authentik is still starting.")
        if summary and summary != previous:
            activity = summary + " — " + activity
            previous = summary
        common._update_progress(
            ctx, step["id"], phase=phase, activity=activity, timeout_seconds=timeout, containers=containers
        )
        if elapsed >= timeout:
            minutes = max(1, (timeout + 59) // 60)
            return {
                "ok": False,
                "error": f"Authentik did not become ready within {minutes} minute(s). "
                + (summary or health.get("detail", "No container status was available.")),
            }
        time.sleep(common.AUTHENTIK_READINESS_INTERVAL)


def _compose_image_outdated(projdir: Path) -> bool:
    """Whether the running containers use other images than the checked-in Compose file.

    Only a definite mismatch counts; if Docker cannot answer, a healthy
    service is left alone.
    """
    base = ["docker", "compose", "-f", str(projdir / "docker-compose.yml"), "--project-directory", str(projdir)]

    def lines(argv: list[str]) -> set[str] | None:
        rc, output = actions.docker_cmd(argv, lambda _line: None, timeout=60)
        # Warnings Docker mixes into the output contain spaces; references never do.
        return (
            None if rc else {line.strip() for line in output.splitlines() if line.strip() and " " not in line.strip()}
        )

    wanted = lines([*base, "config", "--images"])
    ids = lines([*base, "ps", "-q"])
    if not wanted or not ids:
        return False
    # `compose ps` shortens digest-pinned images; the container's config keeps
    # the exact reference it was created from.
    running = lines(["docker", "inspect", "--format", "{{.Config.Image}}", *sorted(ids)])
    return running is not None and running != wanted


def vaultwarden_health() -> dict:
    return common._compose_health(common.VAULTWARDEN_PROXY_PORT, "http://127.0.0.1:8081/alive")


def _vaultwarden_check(ctx: dict) -> dict:
    health = vaultwarden_health()
    if health["state"] == "ready" and _compose_image_outdated(
        RuntimePaths().projects / by_capability("password_store").id
    ):
        # Bitwarden's apps update themselves and stop signing in to an old server.
        return {"status": "missing", "state": "outdated", "detail": "Vaultwarden will be updated."}
    return health


def _vaultwarden_account_exists() -> bool:
    """Read only whether Vaultwarden has at least one local user account."""
    import sqlite3

    database = RuntimePaths().data / by_capability("password_store").id / "db.sqlite3"
    if not database.is_file():
        return False
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
        count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        connection.close()
        return int(count) > 0
    except (OSError, sqlite3.Error, TypeError, ValueError):
        # The manual row remains waiting if the database is still being
        # initialized or its schema is not readable yet. Never infer success
        # from a stale acknowledgement alone.
        return False


def fix_vaultwarden(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"](by_capability("password_store").id)
    common._update_progress(
        ctx,
        by_capability("password_store").id,
        phase="pulling_images",
        activity="Pulling the reviewed Vaultwarden image and starting the password manager.",
        timeout_seconds=300,
    )

    def compose_activity(line: str) -> None:
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            common._update_progress(
                ctx,
                by_capability("password_store").id,
                phase="starting_service",
                activity=clean[:180],
                timeout_seconds=300,
            )

    catalog = load_app_catalog(ctx["root"] / "apps")
    project = render(
        catalog.get(by_capability("password_store").id),
        Facts(_tailscale_dns_name_for_install(), RuntimePaths(), catalog),
    )
    # Start from the rendered project, the folder the dashboard watches and controls.
    projdir = project
    # Once Tailscale is joined, keep the private URL a restart or update would otherwise drop.
    env, extra_files = compose_settings.vault_env(projdir, _tailscale_dns_name_for_install())
    rc, out = actions.compose_up(projdir, log, env=env, extra_files=extra_files, on_output=compose_activity)
    log(out or f"(exit {rc})")
    if rc != 0:
        return {"ok": False, "error": "Vaultwarden could not start (see log)."}
    return {"ok": True}


def _account(ctx: dict) -> dict | None:
    """The owner's email/name/password, asked for once by the terminal installer."""
    provider = ctx.get("account")
    return provider() if callable(provider) else None


def check_vaultwarden_setup(ctx: dict) -> dict:
    if _vaultwarden_account_exists():
        return {"status": "ok", "state": "ready", "detail": "Your Vaultwarden account exists."}
    return {"status": "missing", "state": "needs_user", "detail": "Your Vaultwarden account will be created."}


def fix_vaultwarden_setup(check: dict, ctx: dict) -> dict:
    from ctl.integrations import vaultwarden as vaultwarden_api

    account = _account(ctx)
    if not account:
        return {"ok": False, "error": "Your account details are needed. Run ./install.sh in a terminal."}
    try:
        vaultwarden_api.register(
            f"http://127.0.0.1:{common.VAULTWARDEN_PROXY_PORT}", account["email"], account["password"], account["name"]
        )
    except vaultwarden_api.VaultError as exc:
        return {"ok": False, "error": str(exc)}
    ctx["log_fn"]("vaultwarden_setup")("Vaultwarden account created (password not logged).")
    return {"ok": True}


def _browser_extension_check(ctx: dict) -> dict:
    from ctl.household import browser_extension

    server = vaultwarden_tailnet_domain(_tailscale_dns_name_for_install())
    if not server:
        return common._row(
            "browser_extension", "missing", "Vaultwarden's private address is not known yet.", "no_address"
        )
    found = browser_extension.plan(server)
    names = browser_extension.names
    skipped = (
        f" Left {names(found['conflict'])} alone: it already has extension rules from someone else."
        if found["conflict"]
        else ""
    )
    if found["to_write"]:
        return common._row(
            "browser_extension", "missing", f"Bitwarden will be added to {names(found['to_write'])}.", "missing"
        )
    if found["ready"]:
        return common._row("browser_extension", "ok", f"Bitwarden is in {names(found['ready'])}.{skipped}", "ready")
    return common._row(
        "browser_extension",
        "ok",
        ("No Chrome, Chromium or Brave found; the dashboard shows how to add Bitwarden by hand." + skipped).strip(),
        "not_needed",
    )


def fix_browser_extension(check: dict, ctx: dict) -> dict:
    from ctl.household import browser_extension

    log = ctx["log_fn"]("browser_extension")
    server = vaultwarden_tailnet_domain(_tailscale_dns_name_for_install())
    content = browser_extension.render(server)
    for browser in browser_extension.plan(server)["to_write"]:
        res = actions.privilege.run_privileged(["mkdir", "-p", browser.policy_dir], log)
        if res.get("ok"):
            res = actions.write_root_file(browser.policy_path, content, log)
        if res.get("need_terminal") or not res.get("ok"):
            return common._propagate(res)
    return {"ok": True}


def _tailnet_relay_check(ctx: dict) -> dict:
    from ctl.sharing import tailnet_relay

    verdict = tailnet_relay.status(service_state.tailnet_ip(), ctx["log_fn"]("tailnet_relay"))
    status = "ok" if verdict["state"] == "ready" else "missing"
    return common._row("tailnet_relay", status, verdict["detail"], verdict["state"])


def fix_tailnet_relay(check: dict, ctx: dict) -> dict:
    from ctl.sharing import tailnet_relay

    return tailnet_relay.apply(service_state.tailnet_ip(), ctx["log_fn"]("tailnet_relay"))


def _authentik_check(ctx: dict) -> dict:
    return common._compose_health(9001, "http://127.0.0.1:9001/-/health/ready/")


def _authentik_compose_env(account: dict, log) -> dict[str, str]:
    """Generate first-start settings before starting Authentik; never log values."""
    host = _tailscale_dns_name_for_install()
    env_file, added = ensure_authentik_env(
        RuntimePaths().root,
        email=account["email"],
        password_hash=password_hash(account["password"]),
        base_url=common.tailnet_https_origin(host, common.AUTHENTIK_SERVE_PORT).rstrip("/") if host else "",
    )
    if added:
        log("generated Authentik runtime configuration: " + ", ".join(added))
    # The same values every later start uses (backups, restores), so neither can drift.
    return compose_settings.identity_env(env_file=env_file)


def fix_authentik(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"](by_capability("identity_provider").id)
    account = _account(ctx)
    if not account:
        return {"ok": False, "error": "Your account details are needed. Run ./install.sh in a terminal."}
    values = _authentik_compose_env(account, log)
    # Compose needs these values for interpolation. actions.compose_up passes
    # them in the process environment but never includes env values in logs.
    common._update_progress(
        ctx,
        by_capability("identity_provider").id,
        phase="pulling_images",
        activity="Pulling reviewed Authentik images and creating containers.",
        timeout_seconds=common.AUTHENTIK_READINESS_TIMEOUT,
    )

    def compose_activity(line: str) -> None:
        # Progress output is Docker-controlled; retain only a concise current
        # activity line in state while the complete bounded log stays below.
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            common._update_progress(
                ctx,
                by_capability("identity_provider").id,
                phase="pulling_images",
                activity=clean[:180],
                timeout_seconds=common.AUTHENTIK_READINESS_TIMEOUT,
            )

    result: dict[str, Any] = {}

    def start_and_wait() -> None:
        # Docker Compose's documented --wait is the primary completion
        # signal: it waits for the declared container health checks rather
        # than merely reporting that processes were created.
        result["rc"], result["out"] = actions.compose_up(
            ctx["root"] / "apps" / by_capability("identity_provider").id,
            log,
            env=values,
            timeout=1200,
            wait_timeout=common.AUTHENTIK_READINESS_TIMEOUT,
            on_output=compose_activity,
        )

    worker = threading.Thread(target=start_and_wait, daemon=True)
    worker.start()
    while worker.is_alive():
        containers = _authentik_containers(ctx)
        if containers:
            common._update_progress(
                ctx,
                by_capability("identity_provider").id,
                phase="waiting_for_health_checks",
                activity="Docker is waiting for Authentik health checks.",
                timeout_seconds=common.AUTHENTIK_READINESS_TIMEOUT,
                containers=containers,
            )
        time.sleep(2)
    worker.join()
    rc = int(result.get("rc", 1))
    out = str(result.get("out", ""))
    # Streaming compose output was already added to the step log; only the
    # non-streaming error fallback belongs here.
    if not out:
        log(f"(exit {rc})")
    if rc != 0:
        return {"ok": False, "error": "Authentik could not start (see log)."}
    common._update_progress(
        ctx,
        by_capability("identity_provider").id,
        phase="containers_started",
        activity="Containers started; waiting for Authentik readiness.",
        timeout_seconds=common.AUTHENTIK_READINESS_TIMEOUT,
        containers=_authentik_containers(ctx),
    )
    return {"ok": True}


def check_authentik_setup(ctx: dict) -> dict:
    if _authentik_check(ctx).get("status") != "ok":
        return {"status": "missing", "state": "needs_user", "detail": "Authentik is not running yet."}
    try:
        client = Authentik.runtime()
        user = client.user("akadmin")
        values = read_runtime_env(RuntimePaths().projects / by_capability("identity_provider").id / ".env")
        if user and user.get("email") and not values.get("AUTHENTIK_BOOTSTRAP_PASSWORD_HASH"):
            return {"status": "ok", "state": "ready", "detail": "Your Authentik sign-in account exists."}
    except AuthentikError:
        return {"status": "missing", "state": "needs_user", "detail": "Authentik account setup is not ready yet."}
    return {"status": "missing", "state": "needs_user", "detail": "Your Authentik sign-in account will be completed."}


def _tailscale_dns_name_for_install() -> str:
    try:
        proc = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
        return str(data.get("Self", {}).get("DNSName", "")).rstrip(".")
    except (OSError, ValueError, TypeError):
        return ""


def vaultwarden_tailnet_domain(dns_name: str) -> str:
    """Build Vaultwarden's final private URL, rejecting local/bare values."""
    return compose_settings.vault_domain(dns_name)


def fix_authentik_setup(check: dict, ctx: dict) -> dict:
    account = _account(ctx)
    if not account:
        return {"ok": False, "error": "Your account details are needed. Run ./install.sh in a terminal."}
    try:
        client = Authentik.runtime()
        client.wait_for_defaults()
        user = client.user("akadmin")
        if user is None or user.get("email") != account["email"]:
            raise AuthentikError("Authentik did not create your first-start account. Retry the Authentik start step.")
        client.update_user(user["pk"], name=account["name"])
        clear_authentik_bootstrap(RuntimePaths().root)
    except (AuthentikError, OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    ctx["log_fn"]("authentik_setup")("Authentik owner account ready; first-start email and password hash removed.")
    return {"ok": True}
