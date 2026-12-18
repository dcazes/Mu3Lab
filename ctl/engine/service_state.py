"""Mu3Lab :: ctl/engine/service_state.py

WHAT: Read-only health and reachability projections for curated services.
WHY: The browser must never infer service state from a hard-coded card or a
     user-provided URL. Lifecycle mutations belong to authenticated jobs.
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ctl.catalog.registry import Service
from ctl.host import process
from ctl.host.actions import docker_argv, project_context
from ctl.host.runtime import RuntimePaths
from ctl.machines import LINK_UNREACHABLE_HEADER, PROBE_AGENT, versions
from ctl.machines.registry import Machine


def tailscale_status(run=process.completed) -> dict[str, object]:
    """Return a minimal, sanitized projection of this node's Tailscale status."""
    try:
        proc = run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {
            "state": "unavailable",
            "backend_state": "",
            "online": False,
            "dns_name": "",
            "detail": "Tailscale status is unavailable.",
        }
    if proc.returncode != 0:
        return {
            "state": "disconnected",
            "backend_state": "",
            "online": False,
            "dns_name": "",
            "detail": "Tailscale is installed but its status could not be read.",
        }
    try:
        data = json.loads(proc.stdout)
        if not isinstance(data, dict):
            raise ValueError("Tailscale status JSON is not an object")
        backend_value = data.get("BackendState", "")
        backend_state = str(backend_value) if backend_value is not None else ""
        self_data = data.get("Self")
        if not isinstance(self_data, dict):
            self_data = {}
        online = self_data.get("Online") is True
        dns_value = self_data.get("DNSName", "")
        dns_name = str(dns_value).rstrip(".") if dns_value is not None else ""
        # When this machine's sign-in ends; absent when key expiry is off for it.
        key_expiry = str(self_data.get("KeyExpiry") or "")
    except (TypeError, ValueError, AttributeError):
        return {
            "state": "unavailable",
            "backend_state": "",
            "online": False,
            "dns_name": "",
            "detail": "Tailscale status is unavailable.",
        }

    if backend_state.casefold() == "running" and online:
        state = "connected"
        detail = "Connected to the tailnet."
    else:
        state = "disconnected"
        if backend_state.casefold() == "needslogin":
            detail = "Tailscale needs sign-in."
        elif backend_state.casefold() == "running" and not online:
            detail = "Tailscale is running, but this device is offline."
        else:
            detail = "Tailscale is not connected."
    return {
        "state": state,
        "backend_state": backend_state,
        "online": online,
        "dns_name": dns_name,
        "detail": detail,
        "key_expiry": key_expiry,
    }


def tailnet_dns_name(run=process.completed) -> str:
    """Return this node's MagicDNS name without exposing local fallback URLs."""
    return str(tailscale_status(run=run)["dns_name"])


def tailnet_node_id(run=process.completed) -> str:
    """This node's stable Tailscale ID (``Self.ID``), which Tailscale's API takes as the device ID."""
    try:
        proc = run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    node = (data.get("Self") or {}).get("ID") if isinstance(data, dict) else ""
    return str(node) if isinstance(node, str) and re.fullmatch(r"[A-Za-z0-9]+", node) else ""


def tailnet_online(node_id: str = "", run=process.completed) -> bool | None:
    """Whether Tailscale's own service sees this machine, or the machine with ``node_id``, online; None if it can't say."""
    try:
        proc = run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
        machines = [data["Self"]] if not node_id else list((data.get("Peer") or {}).values())
        online = next(m.get("Online") for m in machines if not node_id or m.get("ID") == node_id)
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, KeyError, TypeError, StopIteration):
        return None
    return online if isinstance(online, bool) else None


def tailnet_ip(run=process.completed) -> str:
    """This node's tailnet IPv4 address, or "" when Tailscale cannot say.

    Ports that HTTPS routes cannot carry (WebRTC media) are published on this
    address only, so they are reachable over the tailnet and nowhere else.
    """
    try:
        proc = run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        try:
            address = ipaddress.IPv4Address(line.strip())
        except ValueError:
            continue
        # Tailscale hands out addresses from the shared 100.64.0.0/10 range only.
        if address in ipaddress.IPv4Network("100.64.0.0/10"):
            return str(address)
    return ""


@dataclass(frozen=True)
class HomeAddress:
    """This server's address on the home network, and that network (for an app's own home-only filter)."""

    ip: str
    network: str
    device: str = ""  # the interface, so another machine can report its hardware address too


def home_address(run=process.completed) -> HomeAddress | None:
    """The private IPv4 address of the interface the default route leaves by, or None.

    Apps kept off the tailnet (Jellyfin) listen on this address only, so they are
    reachable on the home network and nowhere else. Tailscale and Docker addresses
    are never the answer: neither carries the default route.
    """
    try:
        routes = run(["ip", "-j", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=5)
        if routes.returncode != 0:
            return None
        candidates = sorted(json.loads(routes.stdout or "[]"), key=lambda route: int(route.get("metric") or 0))
        for route in candidates:
            device = str(route.get("dev") or "")
            if not device:
                continue
            shown = run(["ip", "-j", "-4", "addr", "show", "dev", device], capture_output=True, text=True, timeout=5)
            if shown.returncode != 0:
                continue
            for link in json.loads(shown.stdout or "[]"):
                for info in link.get("addr_info") or []:
                    if info.get("family") != "inet" or info.get("scope") != "global":
                        continue
                    interface = ipaddress.IPv4Interface(f"{info['local']}/{info['prefixlen']}")
                    if interface.ip.is_private and interface.ip not in ipaddress.IPv4Network("100.64.0.0/10"):
                        return HomeAddress(str(interface.ip), str(interface.network), device)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None
    return None


def machine_address(machine: Machine | None) -> HomeAddress | None:
    """Where an app on the home network listens: its machine's home-network address (home's is read live)."""
    if machine is None or machine.is_home:
        return home_address()
    return HomeAddress(machine.lan_ip, machine.lan_cidr, machine.lan_iface) if machine.lan_ip else None


def home_url(service: Service, address: HomeAddress | None) -> str:
    """``http://<home address>:<port>`` for an app on the home network, else ""."""
    port = service.manifest.service.home_port
    if port is None or address is None:
        return ""
    path = str(service.ui.get("path", ""))
    if path and not path.startswith("/"):
        path = "/" + path
    return f"http://{address.ip}:{port}{path}"


# The Docker networks app connectors listen on; ContextForge may reach these and nothing else private.
CONNECTOR_NETWORKS = ("mu3lab_mcp", "mu3lab_mcp_upstream")


def connector_networks(run=process.completed, *, context: str | None = None) -> str:
    """ContextForge's SSRF allowlist as a JSON list of CIDRs, or "" when Docker cannot say.

    ContextForge refuses to register a connector at a private address unless it
    is listed. The list holds the connector networks' subnets (Docker picks them
    from its address pool) and this computer's address on Docker's default
    bridge, which ``host.docker.internal`` names (Kopia's connector listens there).
    ``context`` names another machine's Docker, whose networks these are.
    """
    argv = ["docker", "network", "inspect", *CONNECTOR_NETWORKS, "bridge"]
    try:
        proc = run(docker_argv(argv, context=context), capture_output=True, text=True, timeout=15)
        networks = json.loads(proc.stdout) if proc.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    allowed: list[str] = []
    for network in networks if isinstance(networks, list) else []:
        for config in (network.get("IPAM") or {}).get("Config") or []:
            try:
                if network.get("Name") == "bridge":
                    allowed.append(f"{ipaddress.ip_address(config.get('Gateway', ''))}/32")
                else:
                    allowed.append(str(ipaddress.ip_network(config.get("Subnet", ""))))
            except ValueError:
                continue
    named = {network.get("Name") for network in networks if isinstance(network, dict)}
    if not set(CONNECTOR_NETWORKS) <= named:
        return ""
    return json.dumps(allowed)


def public_url(service: Service, dns_name: str) -> str:
    """Build a browser URL only for a manifest-declared UI contract."""
    if not dns_name or service.route != "ready" or not bool(service.ui.get("available", False)):
        return ""
    port = service.private_https_port or service.https_port
    suffix = "" if port == 443 else f":{port}"
    path = str(service.ui.get("path", ""))
    if path and not path.startswith("/"):
        path = "/" + path
    return f"https://{dns_name}{suffix}{path}"


def _tcp_open(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(2)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def _healthy(service: Service, machine: Machine | None = None) -> tuple[bool, str]:
    """Probe declared loopback health targets; never raises to the API.

    An app on another machine is reached through machine-link, whose listener on this machine's
    loopback address accepts a connection whether or not the app answers, so only an HTTP request
    says anything (``machine`` is that machine; None or home probes as always). A 502 that carries
    ``X-Mu3Lab-Link-Unreachable`` is the link itself failing: the machine can't be reached.
    """
    health = service.health
    through_link = machine is not None and not machine.is_home
    if health["kind"] == "tcp" and not through_link:
        port = int(health["port"])
        return _tcp_open(port), f"TCP port {port}"
    # A TCP-only check through the link asks the loopback listener for ``/``: anything but a 5xx means the app answered.
    url = str(health["url"]) if health["kind"] == "http" else f"http://127.0.0.1:{int(health['port'])}/"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": PROBE_AGENT, **health.get("headers", {})})
        with urllib.request.urlopen(request, timeout=3) as response:
            return 200 <= response.status < 400, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        if through_link and machine is not None and exc.headers.get(LINK_UNREACHABLE_HEADER):
            return False, f"{machine.name} isn't reachable"
        if through_link and health["kind"] == "tcp" and exc.code < 500:
            return True, f"HTTP {exc.code}"
        return False, f"unreachable: {exc.reason}"
    except (urllib.error.URLError, OSError) as exc:
        return False, f"unreachable: {exc.reason if isinstance(exc, urllib.error.URLError) else exc}"


ROUTE_PROBE_TTL = 60.0
# A failed probe is repeated sooner, so a blip is confirmed or cleared quickly.
ROUTE_FAILURE_TTL = 30.0
_route_probes: dict[str, tuple[float, bool, float]] = {}


def route_probe(url: str, now=time.monotonic, clock=time.time) -> tuple[bool, float]:
    """Whether the app's private HTTPS address really answers, and when that was checked.

    A published Tailscale port only shows the route is configured. This
    fetches it through Tailscale and Caddy with certificate checks on. A
    redirect to sign in, or an app's own "please log in", still counts as
    answering; 404 (for example an app the sign-in gate does not know) and
    server errors do not. Results are reused briefly; a reused result keeps
    its original check time so it is never counted as a second observation.
    """
    cached = _route_probes.get(url)
    if cached and now() - cached[0] < (ROUTE_PROBE_TTL if cached[1] else ROUTE_FAILURE_TTL):
        return cached[1], cached[2]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            return None

    try:
        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(
            urllib.request.Request(url, method="GET", headers={"User-Agent": PROBE_AGENT}), timeout=4
        ) as response:
            answered = response.status < 400
    except urllib.error.HTTPError as exc:
        answered = exc.code in {301, 302, 303, 307, 308, 401, 403}
        exc.close()
    except (urllib.error.URLError, OSError, ValueError):
        answered = False
    checked_at = clock()
    _route_probes[url] = (now(), answered, checked_at)
    return answered, checked_at


def route_answers(url: str, now=time.monotonic) -> bool:
    return route_probe(url, now=now)[0]


def _tailnet_route_present(port: int) -> bool | None:
    """Check only the local Tailscale Serve configuration; None when it cannot be read."""
    try:
        proc = process.completed(["tailscale", "serve", "status"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return port in serve_ports(proc.stdout)


def tailnet_serve_status(run=process.completed) -> dict[str, object]:
    """Return whether local Serve status is readable and its HTTPS ports."""
    try:
        proc = run(["tailscale", "serve", "status"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {"state": "unavailable", "ports": []}
    if proc.returncode != 0:
        return {"state": "unavailable", "ports": []}
    return {"state": "available", "ports": sorted(serve_ports(proc.stdout))}


def serve_ports(output: str) -> set[int]:
    """HTTPS listener ports in `tailscale serve status` text output.

    A listener on the default port prints as ``https://host`` with no port, so
    a missing port means 443. Proxy targets (``http://127.0.0.1:19461``) are
    backends, not listeners, and are ignored.
    """
    ports = {int(value) for value in re.findall(r"https=(\d{2,5})", output)}
    for token in output.split():
        if not token.startswith("https://"):
            continue
        try:
            ports.add(urlsplit(token).port or 443)
        except ValueError:
            continue
    return ports


def tailnet_serve_ports() -> set[int]:
    """Read Tailscale Serve once and return configured HTTPS ports."""
    ports = tailnet_serve_status()["ports"]
    return {int(port) for port in ports} if isinstance(ports, list) else set()


def _compose_state(compose_file: Path, run=process.completed) -> str:
    """Read containers by Compose labels without evaluating private env files, on the project's machine."""
    try:
        proc = run(
            docker_argv(
                [
                    "docker",
                    "ps",
                    "--all",
                    "--filter",
                    f"label=com.docker.compose.project.working_dir={compose_file.parent.resolve()}",
                    "--format",
                    "{{json .}}",
                ],
                context=project_context(compose_file.parent),
            ),
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if proc.returncode != 0 or not proc.stdout.strip():
        return "absent"
    try:
        rows = []
        for line in proc.stdout.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        # One-shot migration containers commonly remain as Exited (0) after
        # a successful deployment. They must not make the whole multi-service
        # application look stopped when the long-lived containers are running.
        long_lived = [
            row
            for row in rows
            if not (
                str(row.get("State", "")).lower() == "exited" and "exited (0)" in str(row.get("Status", "")).lower()
            )
        ]
        states = {str(row.get("State", "")).lower() for row in long_lived}
    except (ValueError, TypeError):
        return "unknown"
    if states and states == {"running"}:
        return "running"
    return "stopped"


def compose_states(run=process.completed, context: str | None = None) -> dict[str, str]:
    """Inspect all Compose working directories on one machine (``context``) with one bounded Docker call."""
    try:
        proc = run(
            docker_argv(
                [
                    "docker",
                    "ps",
                    "--all",
                    "--format",
                    '{{.Label "com.docker.compose.project.working_dir"}}\t{{.State}}',
                ],
                context=context,
            ),
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    collected: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        directory, separator, state = line.partition("\t")
        if not separator or not directory:
            continue
        collected.setdefault(str(Path(directory).resolve()), []).append(state.lower())
    return {
        directory: ("running" if states and set(states) == {"running"} else "stopped")
        for directory, states in collected.items()
    }


def compose_snapshot(
    run=process.completed, context: str | None = None
) -> tuple[dict[str, str], dict[str, list[dict[str, str]]]]:
    """Inspect all Compose projects and safe container fields on one machine (``context``) in one Docker call."""
    try:
        proc = run(
            docker_argv(
                [
                    "docker",
                    "ps",
                    "--all",
                    "--format",
                    '{{.Label "com.docker.compose.project.working_dir"}}\t'
                    '{{.Label "com.docker.compose.service"}}\t{{.Names}}\t{{.State}}\t{{.Status}}\t{{.Image}}',
                ],
                context=context,
            ),
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return {}, {}
    if proc.returncode != 0:
        return {}, {}
    containers: dict[str, list[dict[str, str]]] = {}
    states: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 6 or not parts[0]:
            continue
        directory = str(Path(parts[0]).resolve())
        state = parts[3].lower()
        states.setdefault(directory, []).append(state)
        health = "unknown"
        match = re.search(r"\((healthy|unhealthy|health: starting)\)", parts[4].lower())
        if match:
            health = match.group(1).replace("health: ", "")
        containers.setdefault(directory, []).append(
            {
                "service": parts[1],
                "name": parts[2],
                "state": state,
                "status": parts[4],
                "health": health,
                "image": parts[5],
            }
        )
    # Compose projects commonly include a migration container. A successful
    # one-shot exit is evidence of completion, not a stopped application.
    project_states = {}
    for directory in states:
        rows = containers.get(directory, [])
        long_lived = [row["state"] for row in rows if not (row["state"] == "exited" and "Exited (0)" in row["status"])]
        project_states[directory] = "running" if long_lived and set(long_lived) == {"running"} else "stopped"
    return project_states, containers


def status(
    service: Service,
    dns_name: str,
    root: Path,
    route_ports: set[int] | None = None,
    project_states: dict[str, str] | None = None,
    *,
    serve_readable: bool = True,
    previous: dict | None = None,
    now: float | None = None,
    machine: Machine | None = None,
) -> dict:
    """Return browser-safe service state without starting, stopping, or logging in.

    ``machine`` is the machine the app runs on (None is home); see ``_healthy``.

    ``previous`` is this service's last observation; its checks carry route
    history (last success, consecutive failures) into this cycle.
    """
    from ctl.status.checks import Check, process_check, route_check

    now = time.time() if now is None else now
    runtime_file = RuntimePaths().projects / service.id / "docker-compose.yml"
    compose_file = runtime_file if runtime_file.is_file() else service.compose_path(root) / "docker-compose.yml"
    if not compose_file.is_file():
        lifecycle_state, detail = "planned", "This curated stack is not installed yet."
    else:
        compose_state = (
            (project_states or {}).get(str(compose_file.parent.resolve()), "absent")
            if project_states is not None
            else _compose_state(compose_file)
        )
        source_file = service.compose_path(root) / "docker-compose.yml"
        if compose_state == "absent" and source_file != compose_file and source_file.is_file():
            # Older installers started some foundation stacks from the checkout, not the rendered project.
            compose_state = (
                (project_states or {}).get(str(source_file.parent.resolve()), "absent")
                if project_states is not None
                else _compose_state(source_file)
            )
        ok, detail = _healthy(service, machine)
        if ok and compose_state == "running":
            lifecycle_state = "ready"
        elif compose_state == "absent":
            lifecycle_state = "planned"
            detail = "This curated stack is not installed yet."
        elif compose_state == "stopped":
            lifecycle_state = "stopped"
            detail = "Compose project is installed but not running."
        elif compose_state == "running":
            lifecycle_state = "starting"
        else:
            lifecycle_state = "needs_attention"
    prior_checks = (previous or {}).get("checks") or {}
    process = process_check(Check.load(prior_checks.get("process")), lifecycle_state, detail, now)
    route_port = service.private_https_port
    route_required = route_port is not None
    route_configured: bool | None
    if route_port is None or service.route == "ready":
        route_configured = True
    elif route_ports is not None:
        route_configured = (route_port in route_ports) if serve_readable else None
    else:
        route_configured = _tailnet_route_present(route_port)
    healthy = lifecycle_state == "ready"
    health_state = "healthy" if healthy else ("starting" if lifecycle_state == "starting" else "unknown")
    probe = (
        route_probe(f"https://{dns_name}:{route_port}{service.ui.get('path', '') or '/'}")
        if route_required and healthy and dns_name and route_configured is not False
        else None
    )
    route = route_check(
        Check.load(prior_checks.get("route")),
        required=route_required,
        configured=route_configured,
        healthy=healthy,
        dns_known=bool(dns_name),
        probe=probe,
        now=now,
    )
    # "verified" means a real request through the private address succeeded
    # (or a working route is inside its short grace period after one miss);
    # a published port alone is only "configured".
    route_state = (
        "not_required"
        if not route_required
        else "verified"
        if route.satisfied
        else "configured"
        if route_configured is not False and healthy
        else service.route
    )
    route_ready = route_required and route.satisfied
    # A healthy process is not yet a usable app unless its declared private
    # route has also been verified. Keep that distinction visible so the UI
    # cannot call a merely-installed service "ready".
    if healthy and route_required and not route_ready:
        lifecycle_state = "needs_setup"
        detail = route.detail or "The app is healthy, but its required private HTTPS route has not passed verification."
    setup_state = (
        "configured" if lifecycle_state == "ready" else ("blocked" if lifecycle_state == "blocked" else "needs_setup")
    )
    ui = dict(service.ui)
    ui_available = bool(ui.get("available", False))
    url = public_url(service, dns_name) if route_ready else ""
    # An app on the home network opens at its home address once it is healthy, unless its
    # tailnet address works (Seerr has both): that one opens from anywhere on the tailnet.
    at_home = service.manifest.service.home_port is not None
    at_home_url = home_url(service, machine_address(machine)) if at_home and healthy and ui_available else ""
    if at_home_url and not route_ready:
        url = at_home_url
    if route_ready and ui_available and not url and dns_name:
        port = service.private_https_port or service.https_port
        suffix = "" if port == 443 else f":{port}"
        path = str(ui.get("path", ""))
        url = f"https://{dns_name}{suffix}{path}"
    ui_state = (
        "unavailable" if not ui_available else "ready" if (route_ready or at_home) and bool(url) else "route_pending"
    )
    ui_reason = (
        str(ui.get("unavailable_reason", ""))
        if not ui_available
        else "This computer is not on a home network right now."
        if ui_state == "route_pending" and at_home and healthy
        else "Private UI route is not ready yet."
        if ui_state == "route_pending"
        else ""
    )
    from ctl.lifecycle import app_releases

    approved = str(service.update.get("approved_version", ""))
    release = (
        app_releases.status(service, root)
        if app_releases.updatable(service)
        # Foundation apps are pinned and move only when ./install.sh runs.
        else {"installed_version": approved, "approved_version": approved, "update_available": False}
    )
    from ctl.lifecycle import compute_switch

    # An app on a machine that is being brought up to date isn't offered its update: "Update ready" and
    # "Update all" never offer what would be refused. (An asleep machine's apps already show as asleep.)
    blocked = ""
    if (
        machine is not None
        and machine.state in {"on", "updating"}
        and release.get("update_available")
        and (why := versions.refusal(machine))
    ):
        release = {**release, "update_available": False}
        blocked = why

    return {
        **service.public(),
        "compute": compute_switch.info(service, root),
        "update": {
            "repository": str(service.update.get("repository", "")),
            "supporting_only": False,
            "files_only": False,
            "blocked_reason": blocked,
            **release,
        },
        "state": lifecycle_state,
        "detail": detail,
        "lifecycle_state": lifecycle_state,
        "health_state": health_state,
        "setup_state": setup_state,
        "route_state": route_state,
        "identity_mode": service.auth,
        "backup_state": "declared",
        "last_job_id": "",
        "last_error": detail if lifecycle_state == "needs_attention" else "",
        "user_action": (
            "Review health diagnostics"
            if lifecycle_state == "needs_attention"
            else "Start this service"
            if lifecycle_state == "stopped"
            else "Wait for the health check"
            if lifecycle_state == "starting"
            else "Open securely"
            if route_ready
            else "Open at home"
            if at_home and url
            else "Private HTTPS route pending"
            if healthy
            else service.setup_action or detail
        ),
        "url": url,
        # Its home-network address, also when the tailnet one is what opens (``url``).
        "home_url": at_home_url,
        "route_ready": route_ready,
        # The app's other private addresses, offered once its main route works.
        "links": [
            {"label": target.label, "url": f"https://{dns_name}:{target.private_https_port}"}
            for target in service.route_targets[1:]
            if route_ready and dns_name and getattr(target.route, "link", True)
        ],
        "ui": {
            "state": ui_state,
            "url": url or None,
            "label": "Open at home" if at_home else "Open securely",
            "launch_label": str(ui.get("label", "Open")),
            "authentication": str(ui.get("authentication", service.auth)),
            "reason": ui_reason,
        },
        "compose_present": (runtime_file.is_file() if service.stage == "optional" else compose_file.is_file()),
        "checks": {"process": process.public(), "route": route.public()},
        "blocking_check": "route" if healthy and route_required and not route_ready else None,
    }
