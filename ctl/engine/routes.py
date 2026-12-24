"""Deterministic private route generation for curated optional services."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import Registry, RouteTarget, Service
from ctl.engine.launch import caddy_handler
from ctl.engine.service_state import status as service_status
from ctl.engine.service_state import tailnet_dns_name
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.store.control_state import ControlState
from ctl.store.env_secrets import platform_values, read_runtime_env
from ctl.store.secret_file import write_atomic

# home only: routes are published by home's front door, for apps on any machine

START = "# BEGIN MU3LAB GENERATED APP ROUTES"
END = "# END MU3LAB GENERATED APP ROUTES"
# The Authentik outpost header that carries each kind of trusted identity.
# The dashboard's private port (ctl/install/common.py DASHBOARD_SERVE_PORT), the one page that may frame apps.
DASHBOARD_PORT = "8446"
RETURN_HEADER = "X-Mu3Lab-Return"  # the address someone asked for, for the "asleep" page
IDENTITY_HEADERS = {"username": "X-Authentik-Username", "email": "X-Authentik-Email"}


# App logins Caddy adds after Authentik admits someone (``route.upstream_basic_auth``).
UPSTREAM_AUTH_FILE = "upstream-auth.env"


def upstream_auth_name(service_id: str, route_name: str = "") -> str:
    """The environment value Caddy reads an app's login header from (one per route that adds one)."""
    name = f"{service_id}_{route_name}" if route_name else service_id
    return "MU3LAB_UPSTREAM_AUTH_" + name.upper().replace("-", "_")


def write_upstream_auth(registry: Registry, paths: RuntimePaths | None = None) -> Path:
    """Write each installed app's login header for Caddy into a private file, and return it."""
    paths = paths or RuntimePaths()
    lines = []
    for service in registry.services:
        for route in service.route_targets:
            auth = route.route.upstream_basic_auth
            if auth is None:
                continue
            env = read_runtime_env(paths.projects / service.id / ".env")
            user, password = env.get(auth.user_env, ""), env.get(auth.password_env, "")
            if user and password:
                token = base64.b64encode(f"{user}:{password}".encode()).decode()
                lines.append(f"{upstream_auth_name(service.id, route.name)}={token}\n")
    target = paths.projects / by_capability("private_proxy").id / UPSTREAM_AUTH_FILE
    target.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    write_atomic(target, "".join(lines).encode())  # private (0600) from its first byte
    return target


def ingress_env(caddyfile: Path, ingress_token: str, registry: Registry | None = None) -> dict[str, str]:
    """Everything Caddy's Compose project needs; every start of Caddy uses this."""
    from ctl.catalog.registry import load

    secrets_file = write_upstream_auth(registry or load())
    return {
        "MU3LAB_CADDYFILE": str(caddyfile),
        "MU3LAB_INGRESS_TOKEN": ingress_token,
        "MU3LAB_INGRESS_SECRETS": str(secrets_file),
    }


def _generated_services(registry: Registry, root: Path, exclude: frozenset[str] = frozenset()) -> list[Service]:
    """Return installed generated routes, including installer-managed core apps."""
    state = ControlState.runtime()
    enabled: list[Service] = []
    for service in registry.services:
        if (
            service.manifest.route is None
            or not service.manifest.route.generated
            or service.proxy_port is None
            or service.id in exclude
        ):
            continue
        installed = state.installation(service.id) if state else None
        # Its record first: asking takes seconds for each app on a machine that is off.
        if (installed and installed["state"] in {"running", "stopped", "degraded"}) or service_status(
            service, tailnet_dns_name(), root
        )["state"] in {"ready", "running", "starting", "stopped", "needs_setup"}:
            enabled.append(service)
    return enabled


def _write_candidate(registry: Registry, root: Path, exclude: frozenset[str] = frozenset()) -> tuple[Path, Path, str]:
    """Render from the checked-in base so runtime route files cannot go stale."""
    paths = RuntimePaths()
    target = paths.projects / by_capability("private_proxy").id / "Caddyfile"
    source = root / "apps" / by_capability("private_proxy").id / "Caddyfile.authenticated"
    if not source.is_file():
        raise OSError("Authenticated Caddy base configuration is missing.")
    target.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    candidate = target.with_suffix(".candidate")
    base = source.read_text(encoding="utf-8")
    services = _generated_services(registry, root, exclude)
    state = ControlState.runtime()
    candidate.write_text(
        render(base, services, frozenset(state.placements()) if state else frozenset()), encoding="utf-8"
    )
    ingress_token = platform_values().get("MU3LAB_INGRESS_TOKEN", "")
    return target, candidate, ingress_token


def _same(target: Path, candidate: Path) -> bool:
    try:
        return target.read_bytes() == candidate.read_bytes()
    except OSError:
        return False


def _activate_candidate(root: Path, target: Path, candidate: Path, ingress_token: str, log) -> tuple[bool, str]:
    """Validate and activate the rendered Caddy configuration."""
    if not ingress_token:
        candidate.unlink(missing_ok=True)
        return False, "Private ingress token is missing."
    ingress = root / "apps" / by_capability("private_proxy").id
    rc, output = actions.compose_up(
        ingress,
        log,
        env=ingress_env(candidate, ingress_token),
        recreate=True,
    )
    if rc:
        candidate.unlink(missing_ok=True)
        return False, output or "Caddy rejected the generated route."
    candidate.replace(target)
    rc, output = actions.compose_up(
        ingress,
        log,
        env=ingress_env(target, ingress_token),
        recreate=True,
    )
    if rc:
        return False, output or "Caddy could not activate the stable route file."
    return True, "Caddy routes activated."


def _block(service: Service, target: RouteTarget | None = None, *, elsewhere: bool = False) -> str:
    """One Caddy listener: the app's main route, or ``target`` (one of its extra routes).

    ``elsewhere``: the app runs on another machine, so a failed request shows the "asleep" page.
    """
    target = target or service.route_targets[0]
    route = target.route
    host = "{http.request." + route.forwarded_host + "}"
    identity = IDENTITY_HEADERS[route.trusted_value]
    lines = [f":{target.proxy_port} {{", "\tbind 127.0.0.1", "\troute {"]

    def proxy(indent: str, trusted: bool = False, strip: bool = False) -> None:
        lines.append(f"{indent}reverse_proxy 127.0.0.1:{target.upstream_port} {{")
        if strip:
            lines.append(f"{indent}\theader_up -{route.trusted_header}")
        if trusted:
            # Caddy applies deletes after sets: deleting this header here would
            # discard the verified identity along with any client-sent value.
            lines.extend(
                [
                    f"{indent}\t# Set replaces the client header; deletes run after sets.",
                    f"{indent}\theader_up {route.trusted_header} {{http.request.header.{identity}}}",
                ]
            )
        if route.upstream_basic_auth:
            # Replaces anything the visitor sent; the value reaches Caddy as an environment value.
            lines.append(
                f'{indent}\theader_up Authorization "Basic {{env.{upstream_auth_name(service.id, target.name)}}}"'
            )
        lines.extend(
            [
                f"{indent}\theader_up X-Forwarded-Proto https",
                f"{indent}\theader_up X-Forwarded-Host {host}",
            ]
        )
        if route.dashboard_frame:
            # Same rule as Authentik's framed sign-in pages (Caddyfile.authenticated).
            lines.extend(
                [
                    f"{indent}\theader_down -X-Frame-Options",
                    f"{indent}\theader_down Content-Security-Policy \"frame-ancestors 'self' "
                    f'https://{{http.request.host}}:{DASHBOARD_PORT}"',
                ]
            )
        lines.append(f"{indent}}}")

    if route.token_bypass:
        bypass = route.token_bypass
        lines[2:2] = [
            "\t@api_token {",
            f"\t\tpath {bypass.path}",
            *([f"\t\theader {bypass.header} {json.dumps(bypass.header_prefix + '*')}"] if bypass.header else []),
            "\t}",
        ]
        lines.append("\t\thandle @api_token {")
        proxy("\t\t\t", strip=True)
        lines.append("\t\t}")
        lines.append("\t\thandle {")
    indent = "\t\t\t" if route.token_bypass else "\t\t"
    if route.access in {"gate", "trusted_header"}:
        lines.extend(
            [
                f"{indent}reverse_proxy /outpost.goauthentik.io/* 127.0.0.1:9001",
                f"{indent}forward_auth 127.0.0.1:9001 {{",
                f"{indent}\turi /outpost.goauthentik.io/auth/caddy",
                f"{indent}\theader_up Host {{http.request.hostport}}",
                f"{indent}\theader_up X-Forwarded-Host {{http.request.hostport}}",
                f"{indent}\theader_up X-Forwarded-Proto https",
            ]
        )
        headers = route.copy_identity_headers
        if route.access == "trusted_header" and identity not in headers:
            headers = (*headers, identity)
        if headers:
            lines.append(f"{indent}\tcopy_headers {' '.join(headers)}")
        lines.extend([f"{indent}\ttrusted_proxies private_ranges", f"{indent}}}"])
    for blocked in route.blocked_paths:
        lines.append(f"{indent}respond {blocked.path} {json.dumps(blocked.message)} {blocked.status}")
    for redirect in route.redirects:
        lines.append(f"{indent}redir {redirect.path} {redirect.to} {redirect.status}")
    # The sign-in launcher belongs to the app's main address only.
    launcher = caddy_handler(service.manifest) if not target.name else ""
    if launcher:
        lines.extend(launcher.strip("\n").splitlines())
        lines.append(f"{indent}handle {{")
        proxy(indent + "\t", trusted=route.access == "trusted_header")
        lines.append(f"{indent}}}")
    else:
        proxy(indent, trusted=route.access == "trusted_header")
    if route.token_bypass:
        lines.append("\t\t}")
    lines.append("\t}")
    if elsewhere:
        # The page needs no identity: the token only proves the request came through Caddy. The
        # original address travels in its own header, because the rewrite replaces the URI. Only a
        # page load gets the page: an app's own calls (a POST, an API client) keep the real error,
        # so they can tell an app still starting from Mu3Lab's answer (the page refuses a POST).
        lines.extend(
            [
                "\thandle_errors 502 503 504 {",
                "\t\t@page method GET HEAD",
                "\t\thandle @page {",
                f"\t\t\trewrite * /machine-asleep?app={service.id}",
                "\t\t\treverse_proxy 127.0.0.1:8787 {",
                "\t\t\t\theader_up X-Mu3Lab-Proxy-Token {env.MU3LAB_INGRESS_TOKEN}",
                f"\t\t\t\theader_up {RETURN_HEADER} https://{{http.request.hostport}}{{http.request.orig_uri}}",
                "\t\t\t}",
                "\t\t}",
                "\t}",
            ]
        )
    lines.append("}")
    return "\n".join(lines)


def render(base: str, services: list[Service], elsewhere: frozenset[str] = frozenset()) -> str:
    """Replace the owned generated section; preserve hand-reviewed base routes."""
    if START in base:
        before = base.split(START, 1)[0].rstrip()
        after_section = base.split(START, 1)[1]
        after = after_section.split(END, 1)[1].lstrip() if END in after_section else ""
    else:
        before, after = base.rstrip(), ""
    body = "\n\n".join(
        _block(service, target, elsewhere=service.id in elsewhere)
        for service in services
        for target in service.route_targets
    )
    pieces = [before, START, body, END]
    if after:
        pieces.append(after.rstrip())
    return "\n\n".join(piece for piece in pieces if piece != "") + "\n"


def base_matches(base: str, deployed: str) -> bool:
    """Whether the deployed Caddyfile was rendered from this checked-in base."""
    return deployed.split(START, 1)[0].strip() == base.split(START, 1)[0].strip()


def rebase(base: str, deployed: str) -> str:
    """Render a new checked-in base while keeping the deployed app routes."""
    if START not in deployed:
        return render(base, [])
    section = deployed.split(START, 1)[1]
    body = section.split(END, 1)[0].strip() if END in section else ""
    before = base.split(START, 1)[0].rstrip()
    return "\n\n".join(piece for piece in (before, START, body, END) if piece) + "\n"


# Rendering and activating the one Caddy configuration: two app updates side by side take turns.
INGRESS_LOCK = "private-ingress"


def apply(registry: Registry, current: Service, root: Path, log, *, only_if_changed: bool = False) -> tuple[bool, str]:
    """Render Caddy and publish one route, using registry-owned port values.

    ``only_if_changed`` (after an app update): when the rendered routes are exactly the ones Caddy
    already serves, nothing is restarted. Restarting the private ingress briefly takes every app's
    address away, and an update that kept its ports changes nothing there.
    """
    if current.private_https_port is None or current.proxy_port is None:
        return True, "Service is internal-only; no private route is required."
    from ctl.host import resource_locks

    with resource_locks.hold(INGRESS_LOCK):
        try:
            target, temporary, ingress_token = _write_candidate(registry, root)
        except OSError as exc:
            return False, str(exc)
        if only_if_changed and _same(target, temporary):
            temporary.unlink(missing_ok=True)
            return True, "Private HTTPS route unchanged."
        activated, detail = _activate_candidate(root, target, temporary, ingress_token, log)
    if not activated:
        return False, detail
    for route in current.route_targets:
        published = actions.tailscale_serve(route.private_https_port, route.proxy_port, log)
        if not published.get("ok"):
            terminal_command = published.get("terminal_command")
            if terminal_command:
                return False, (
                    "Administrator action required before this route can be published. "
                    f"Run `{terminal_command}` once, then retry the installation."
                )
            return False, str(published.get("log", ["Tailscale Serve failed."])[-1])
    return True, "Private HTTPS route published."


def withdraw(registry: Registry, current: Service, root: Path, log) -> tuple[bool, str]:
    """Remove one uninstalled app's Caddy route and Tailscale HTTPS port."""
    if current.private_https_port is None or current.proxy_port is None:
        return True, "Service is internal-only; no private route to remove."
    try:
        target, temporary, ingress_token = _write_candidate(registry, root, frozenset({current.id}))
    except OSError as exc:
        return False, str(exc)
    activated, detail = _activate_candidate(root, target, temporary, ingress_token, log)
    if not activated:
        return False, detail
    for route in current.route_targets:
        removed = actions.tailscale_serve_off(route.private_https_port, log)
        if not removed.get("ok"):
            terminal_command = removed.get("terminal_command")
            if terminal_command:
                return False, (
                    "Administrator action required before this route can be removed. "
                    f"Run `{terminal_command}` once, then retry the uninstall."
                )
            return False, str(removed.get("log", ["Tailscale Serve failed."])[-1])
    return True, "Private HTTPS route removed."


def reconcile_core(registry: Registry, root: Path, log) -> tuple[bool, str]:
    """Repair core UI routes without reinstalling or recreating core apps."""
    try:
        target, temporary, ingress_token = _write_candidate(registry, root)
    except OSError as exc:
        return False, str(exc)
    activated, detail = _activate_candidate(root, target, temporary, ingress_token, log)
    if not activated:
        return False, detail
    for service in _generated_services(registry, root):
        for route in service.route_targets:
            published = actions.tailscale_serve(route.private_https_port, route.proxy_port, log)
            if not published.get("ok"):
                terminal_command = published.get("terminal_command")
                if terminal_command:
                    return (
                        False,
                        f"Administrator action required before this route can be published. Run `{terminal_command}` once, then retry.",
                    )
                return False, str(published.get("log", ["Tailscale Serve failed."])[-1])
    return True, "Core UI routes and Tailscale HTTPS endpoints are active."
