"""Caddy in front of the dashboard, and requiring sign-in for it."""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

from ctl.bootstrap import stamps
from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import load as load_registry
from ctl.engine import routes
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.household.identity import gate_applied, gate_blueprint, sync_sign_in
from ctl.install import common, identity
from ctl.integrations.authentik import Authentik, AuthentikError

# home only: the front door (Caddy) runs on home only; other machines' links are made by ctl/machines/link.py


def _ingress_boundary_digest(root: Path) -> str:
    source = root / "apps" / by_capability("private_proxy").id
    return stamps.digest(root, [source / "Caddyfile", source / "Caddyfile.authenticated"])


def _ingress_boundary_stamp() -> Path:
    return RuntimePaths().projects / by_capability("private_proxy").id / ".ingress-boundary.sha256"


def _safe_caddy_configuration(root: Path) -> Path:
    """Never restart a legacy runtime dashboard proxy that can trust caller identity."""
    source = root / "apps" / by_capability("private_proxy").id
    target = RuntimePaths().projects / by_capability("private_proxy").id / "Caddyfile"
    if not target.is_file():
        return source / "Caddyfile"
    deployed = target.read_text(encoding="utf-8")
    authenticated = (source / "Caddyfile.authenticated").read_text(encoding="utf-8")
    if not routes.base_matches(authenticated, deployed):
        # Retain optional app routes, but deny the dashboard until the gate step succeeds.
        target.write_text(routes.rebase((source / "Caddyfile").read_text(encoding="utf-8"), deployed), encoding="utf-8")
    return target


def fix_caddy(check: dict, ctx: dict) -> dict:
    from ctl.store import env_secrets as _secrets

    log = ctx["log_fn"]("caddy")
    projdir = ctx["root"] / "apps" / by_capability("private_proxy").id
    if not (projdir / "docker-compose.yml").is_file():
        return {"ok": False, "error": "apps/ingress/docker-compose.yml missing from checkout."}
    source_caddy = _safe_caddy_configuration(ctx["root"])
    common._update_progress(
        ctx,
        "caddy",
        phase="pulling_images",
        activity="Pulling the reviewed Caddy image and starting private ingress.",
        timeout_seconds=300,
    )

    def compose_activity(line: str) -> None:
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            common._update_progress(ctx, "caddy", phase="starting_ingress", activity=clean[:180], timeout_seconds=300)

    ingress_token = _secrets.platform_values().get("MU3LAB_INGRESS_TOKEN", "")
    if not ingress_token:
        return {"ok": False, "error": "The private ingress token is missing; repair the Secret keys file step."}
    rc, out = actions.compose_up(
        projdir,
        log,
        env=routes.ingress_env(source_caddy, ingress_token),
        on_output=compose_activity,
        recreate=True,  # Config file contents may change without changing the Compose mount path.
    )
    log(out or f"(exit {rc})")
    if rc != 0:
        return {"ok": False, "error": "docker compose up failed (see log)."}
    # `up -d` returns the instant the container STARTS, not when Caddy
    # listens — without this poll, verify races the boot every time
    # (the exact failure seen live: container Started, port not yet bound).
    import time as _time

    for _ in range(30):
        if common._tcp_open(common.CADDY_PORT) and common._caddy_health_status() == 204:
            log(f"Caddy health endpoint answering on :{common.CADDY_PORT}")
            stamps.write(_ingress_boundary_stamp(), _ingress_boundary_digest(ctx["root"]))
            return {"ok": True}
        _time.sleep(2)
    return {
        "ok": False,
        "error": f"Caddy container started but its health endpoint on "
        f":{common.CADDY_PORT} never answered (see `docker logs mu3lab-ingress-caddy-1`).",
    }


def _gate_digest(host: str) -> str:
    return hashlib.sha256(gate_blueprint(load_registry().catalog, host, RuntimePaths()).encode()).hexdigest()


def _dashboard_protection_outdated(ctx: dict, host: str) -> bool:
    """A Mu3Lab update changed the sign-in gate or the Authentik apps it relies on."""

    target = RuntimePaths().projects / by_capability("private_proxy").id / "Caddyfile"
    source = ctx["root"] / "apps" / by_capability("private_proxy").id / "Caddyfile.authenticated"
    stamp = RuntimePaths().projects / by_capability("private_proxy").id / ".authentik-gate.sha256"
    try:
        if not routes.base_matches(source.read_text(encoding="utf-8"), target.read_text(encoding="utf-8")):
            return True
        # Installing an app from the dashboard updates the gate in Authentik without touching the stamp.
        return stamps.read(stamp) != _gate_digest(host) and not gate_applied(load_registry().catalog, host)
    except (OSError, ValueError):
        return True


def check_dashboard_protection(ctx: dict) -> dict:
    host = identity._tailscale_dns_name_for_install() or "127.0.0.1"
    target = RuntimePaths().projects / by_capability("private_proxy").id / "Caddyfile"
    if target.is_file():
        if host != "127.0.0.1" and _dashboard_protection_outdated(ctx, host):
            return {"status": "missing", "state": "needs_apply", "detail": "The sign-in gate has an update."}
        verdict = _dashboard_access_probe_with_retry(host)
        if verdict["state"] == "ready":
            return {"status": "ok", "state": "ready", "detail": "The dashboard requires signing in."}
        return {"status": "missing", "state": "needs_attention", "detail": verdict["detail"]}
    return {"status": "missing", "state": "needs_apply", "detail": "Sign-in will be required for the dashboard."}


def _dashboard_access_probe_with_retry(host: str | None = None) -> dict:
    """Allow Caddy a brief bind interval after a container recreation."""
    verdict = _dashboard_access_probe(host)
    for _ in range(5):
        if verdict["state"] == "ready" or "Connection refused" not in verdict.get("detail", ""):
            break
        time.sleep(1)
        verdict = _dashboard_access_probe(host)
    return verdict


def fix_dashboard_protection(check: dict, ctx: dict) -> dict:
    from ctl.store import env_secrets as _secrets

    ingress_token = _secrets.platform_values().get("MU3LAB_INGRESS_TOKEN", "")
    if not ingress_token:
        return {"ok": False, "error": "The private ingress token is missing; repair the Secret keys file step."}
    host = identity._tailscale_dns_name_for_install()
    if not host:
        return {
            "ok": False,
            "error": "Tailscale MagicDNS name is unavailable; cannot create a private Authentik application.",
        }

    try:
        client = Authentik.runtime()
        client.wait_for_defaults()
        sync_sign_in(load_registry().catalog, host, client)
    except (AuthentikError, OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    log = ctx["log_fn"]("dashboard_protection")
    common._update_progress(
        ctx,
        "dashboard_protection",
        phase="configuring_identity",
        activity="Waiting for Authentik to publish the generated provider and embedded outpost.",
        timeout_seconds=240,
    )

    source = ctx["root"] / "apps" / by_capability("private_proxy").id / "Caddyfile.authenticated"
    target = RuntimePaths().projects / by_capability("private_proxy").id / "Caddyfile"
    target.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    stamps.write(target.parent / ".authentik-gate.sha256", _gate_digest(host))
    # Keep the routes of apps installed from the dashboard across updates.
    deployed = target.read_text(encoding="utf-8") if target.is_file() else ""
    target.write_text(routes.rebase(source.read_text(encoding="utf-8"), deployed), encoding="utf-8")
    common._update_progress(
        ctx,
        "dashboard_protection",
        phase="starting_auth_gate",
        activity="Starting Caddy with the Authentik forward-auth gate.",
        timeout_seconds=240,
    )
    ingress_result: dict[str, Any] = {}

    def ingress_activity(line: str) -> None:
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            common._update_progress(
                ctx, "dashboard_protection", phase="starting_auth_gate", activity=clean[:180], timeout_seconds=240
            )

    ingress_result["rc"], ingress_result["out"] = actions.compose_up(
        ctx["root"] / "apps" / by_capability("private_proxy").id,
        log,
        env=routes.ingress_env(target, ingress_token),
        recreate=True,  # the file path is unchanged on updates, so Caddy must restart to read it
        on_output=ingress_activity,
    )
    log(str(ingress_result.get("out") or f"(exit {ingress_result['rc']})"))
    if int(ingress_result.get("rc", 1)) != 0:
        return {"ok": False, "error": "Caddy could not apply the Authentik protection policy."}

    # Blueprint discovery is asynchronous. Wait for the actual security
    # property, not a container-start message. Then ask for one browser-based
    # signed-in verification; the user never configures a provider manually.
    started = time.monotonic()
    while time.monotonic() - started < 180:
        verdict = _dashboard_access_probe(host)
        if verdict["state"] == "ready":
            return {"ok": True}
        common._update_progress(
            ctx,
            "dashboard_protection",
            phase="waiting_for_identity",
            activity="Waiting for Authentik to publish the generated provider to the embedded outpost.",
            timeout_seconds=180,
        )
        time.sleep(3)
    return {
        "ok": False,
        "error": "Authentik did not publish the generated dashboard provider within 3 minutes; configuration and logs were preserved.",
    }


def _authentik_redirect_is_expected(location: str | None, host: str | None = None) -> bool:
    """Accept only a private HTTPS redirect to this install's Authentik."""
    from urllib.parse import urlsplit

    expected_host = (host or identity._tailscale_dns_name_for_install() or "").rstrip(".").lower()
    if not location or not expected_host:
        return False
    parsed = urlsplit(location)
    try:
        port = parsed.port
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname == expected_host and port in (None, 443) and bool(parsed.path)


def _dashboard_access_probe(host: str | None = None) -> dict:
    """Require an unauthenticated request to be denied by the auth gate."""
    import urllib.error as _url_error
    import urllib.request as _url_request

    class _NoRedirect(_url_request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = _url_request.build_opener(_NoRedirect)
    request = _url_request.Request(
        f"http://127.0.0.1:{common.CADDY_PORT}/",
        headers={
            # Caddy is loopback-bound, but Authentik selects the forward-auth
            # provider by the original tailnet host. A loopback Host header is
            # not a valid security test and correctly returns 404. Caddy passes
            # the port through, and the provider's external host includes it.
            "Host": f"{host or (identity._tailscale_dns_name_for_install() or '127.0.0.1')}:{common.DASHBOARD_SERVE_PORT}",
            "X-Forwarded-Proto": "https",
        },
    )

    def redirect_verdict(status: int, headers) -> dict:
        location = headers.get("Location")
        if _authentik_redirect_is_expected(location, host):
            return {
                "status": "ok",
                "state": "ready",
                "detail": "Anonymous dashboard access redirects to private Authentik.",
            }
        return {
            "status": "missing",
            "state": "needs_attention",
            "detail": (
                f"Dashboard returned HTTP {status} with an unexpected "
                "authentication redirect; expected private Authentik "
                f"at {common.tailnet_https_origin(host or 'the tailnet host', common.AUTHENTIK_SERVE_PORT)}."
            ),
        }

    try:
        with opener.open(request, timeout=5) as response:
            if response.status in (401, 403):
                return {
                    "status": "ok",
                    "state": "ready",
                    "detail": "Anonymous dashboard access is denied by Authentik.",
                }
            if response.status in (302, 303, 307, 308):
                return redirect_verdict(response.status, response.headers)
            return {
                "status": "missing",
                "state": "needs_attention",
                "detail": f"Dashboard returned HTTP {response.status} without authentication.",
            }
    except _url_error.HTTPError as exc:
        if exc.code in (302, 303, 307, 308):
            return redirect_verdict(exc.code, exc.headers)
        if exc.code in (401, 403):
            return {"status": "ok", "state": "ready", "detail": "Anonymous dashboard access is denied by Authentik."}
        return {
            "status": "missing",
            "state": "needs_attention",
            "detail": f"Dashboard protection probe returned HTTP {exc.code}.",
        }
    except OSError as exc:
        return {
            "status": "missing",
            "state": "needs_attention",
            "detail": f"Dashboard protection probe could not reach Caddy: {exc}",
        }


def _caddy_check(ctx: dict) -> dict:
    if stamps.read(_ingress_boundary_stamp()) != _ingress_boundary_digest(ctx["root"]):
        return {
            "name": "caddy",
            "status": "missing",
            "state": "down",
            "blocking": False,
            "detail": "The ingress identity boundary needs to be applied.",
            "action": "Restart Caddy with the current policy.",
        }
    if not common._tcp_open(common.CADDY_PORT):
        return {
            "name": "caddy",
            "status": "missing",
            "detail": f"Nothing listening on :{common.CADDY_PORT}.",
            "action": "step 3 starts Caddy.",
            "state": "down",
            "blocking": False,
        }
    if common._caddy_health_status() != 204:
        return {
            "name": "caddy",
            "status": "missing",
            "detail": f"Caddy health endpoint on :{common.CADDY_PORT} is not answering.",
            "action": "step 3 restarts Caddy.",
            "state": "down",
            "blocking": False,
        }
    return {
        "name": "caddy",
        "status": "ok",
        "detail": f"Caddy health endpoint answering on :{common.CADDY_PORT}.",
        "action": "",
        "state": "ready",
        "blocking": False,
    }
