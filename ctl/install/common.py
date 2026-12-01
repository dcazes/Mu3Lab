"""What every install step shares: ports and timeouts, small host probes, readiness waits."""

from __future__ import annotations

import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from ctl.host import privilege
from ctl.status import preflight
from ctl.tasks import actions

ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Constants: versions, package lists, ports. Reasons inline.
# ---------------------------------------------------------------------------
BASE_PACKAGES = ["curl", "git", "ca-certificates", "gnupg", "python3", "python3-pip", "python3-venv"]
DOCKER_KEY_URL = "https://download.docker.com/linux/{slug}/gpg"
DOCKER_PACKAGES = ["docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin", "docker-compose-plugin"]
# NVIDIA Container Toolkit repository (ASCII-armored key; apt reads .asc).
NVIDIA_KEY_URL = "https://nvidia.github.io/libnvidia-container/gpgkey"
NVIDIA_KEYRING = "/etc/apt/keyrings/nvidia-container-toolkit.asc"
NVIDIA_LIST_PATH = "/etc/apt/sources.list.d/nvidia-container-toolkit.list"
NVIDIA_LIST = f"deb [signed-by={NVIDIA_KEYRING}] https://nvidia.github.io/libnvidia-container/stable/deb/$(ARCH) /\n"


def tailscale_key_url(distro: str, codename: str) -> str:
    """GPG key URL for the Tailscale apt repo; pure and unit-testable."""
    family = "debian" if distro == "debian" else "ubuntu"
    return f"https://pkgs.tailscale.com/stable/{family}/{codename}.gpg"


CADDY_PORT = 19460  # Caddy dashboard listener on loopback
CADDY_HEALTH_PATH = "/__mu3lab_caddy_health"
AUTHENTIK_PROXY_PORT = 19461
VAULTWARDEN_PROXY_PORT = 19462
LOBEHUB_PROXY_PORT = 19474
# Authentik must own standard HTTPS. Its browser UI creates API and WebSocket
# URLs from the public origin and does not reliably preserve a high port.
AUTHENTIK_SERVE_PORT = "443"
DASHBOARD_SERVE_PORT = "8446"
VAULTWARDEN_SERVE_PORT = "8443"
LOBEHUB_SERVE_PORT = "8457"
TS_HOSTNAME = "mu3lab"
TAILSCALE_JOIN_TIMEOUT = "1200s"  # time to create a Tailscale account and approve this computer
TAILSCALE_WORKER_TIMEOUT = 1260  # bounds the worker beyond the CLI's own join window
AUTHENTIK_READINESS_TIMEOUT = 600  # first migrations can legitimately take minutes
AUTHENTIK_READINESS_INTERVAL = 5
AUTHENTIK_HTTP_GRACE_TIMEOUT = 60  # Compose health passed; allow host port to settle
VAULTWARDEN_HTTP_GRACE_TIMEOUT = 60  # Rocket may bind just after Compose starts


def _row(name: str, status: str, detail: str, state: str, action: str = "") -> dict:
    """One check result in the shape every step returns."""
    return {"name": name, "status": status, "detail": detail, "action": action, "state": state, "blocking": False}


# ---------------------------------------------------------------------------
# Live probes (thin wrappers over preflight + subprocess; injectable).
# ---------------------------------------------------------------------------


def _dpkg_present(package: str) -> bool:
    try:
        proc = subprocess.run(["dpkg", "-s", package], capture_output=True, text=True, timeout=15)
        return proc.returncode == 0 and "Status: install ok installed" in proc.stdout
    except OSError:
        return False


def _repo_codename() -> str:
    """Apt codename for Docker repositories (noble, bookworm, ...)."""
    info = preflight._parse_os_release(Path("/etc/os-release").read_text(encoding="utf-8", errors="replace"))
    return info.get("UBUNTU_CODENAME") or info.get("VERSION_CODENAME", "")


def _distro_slug() -> str:
    """'ubuntu' or 'debian' for Docker's download path (derivatives → ubuntu)."""
    info = preflight._parse_os_release(Path("/etc/os-release").read_text(encoding="utf-8", errors="replace"))
    if info.get("ID") == "debian" and "ubuntu" not in info.get("ID_LIKE", ""):
        return "debian"
    return "ubuntu"


def _tcp_open(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(2)
    try:
        return sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()


def _caddy_health_status() -> int:
    """Probe Caddy's own local health handler, not its upstream dashboard."""
    import urllib.error as _url_error
    import urllib.request as _url

    class _NoRedirect(_url.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    request = _url.Request(f"http://127.0.0.1:{CADDY_PORT}{CADDY_HEALTH_PATH}")
    try:
        with _url.build_opener(_NoRedirect).open(request, timeout=5) as response:
            return int(response.status)
    except _url_error.HTTPError as exc:
        return exc.code
    except OSError:
        return 0


def _repair_managed_apt_keys(log: Callable[[str], None]) -> dict:
    """Refresh keys for every Mu3Lab APT source that is currently present.

    ``apt-get update`` validates all configured sources, not only the source
    needed by the current install step.  A test reset can therefore leave a
    valid repository source beside a deleted keyring and
    make an otherwise unrelated package step fail. Repair only the
    source files owned by Mu3Lab; unrelated repositories are untouched.
    """
    managed = [
        (
            (Path("/etc/apt/sources.list.d/docker.list"), Path("/etc/apt/sources.list.d/docker.sources")),
            DOCKER_KEY_URL.format(slug=_distro_slug()),
            (Path("/etc/apt/keyrings/docker.asc"),),
        ),
        (
            (Path("/etc/apt/sources.list.d/tailscale.list"), Path("/etc/apt/sources.list.d/tailscale.sources")),
            tailscale_key_url(_distro_slug(), _repo_codename() or "noble"),
            (Path("/etc/apt/keyrings/tailscale.gpg"),),
        ),
        (
            (Path(NVIDIA_LIST_PATH),),
            NVIDIA_KEY_URL,
            (Path(NVIDIA_KEYRING),),
        ),
    ]
    for sources, url, keyrings in managed:
        present = [source for source in sources if source.is_file()]
        if not present:
            continue
        tmp = Path("/tmp") / f"mu3lab-repair-{keyrings[0].name}"
        res = actions.fetch_url(url, tmp, log)
        if not res["ok"]:
            return _propagate(res)
        data = tmp.read_bytes()
        for keyring in keyrings:
            res = actions.write_root_bytes(str(keyring), data, log, mode="644")
            if not res["ok"]:
                return _propagate(res)
        log("repaired signing key for " + ", ".join(source.name for source in present))
    return {"ok": True}


def _compose_health(port: int, url: str) -> dict:
    if not _tcp_open(port):
        return {"status": "missing", "state": "down", "detail": f"Service is not answering on loopback :{port}."}
    import urllib.request as _url

    try:
        with _url.urlopen(url, timeout=5) as response:
            if 200 <= response.status < 400:
                return {"status": "ok", "state": "ready", "detail": f"Service is healthy on :{port}."}
    except OSError as exc:
        return {"status": "missing", "state": "down", "detail": str(exc)}
    return {"status": "missing", "state": "down", "detail": f"Health check failed on :{port}."}


def _compose_readiness(ctx: dict, step: dict, check: Callable[[], dict], service_name: str, timeout: int) -> dict:
    """Wait for an already-started service to answer its real health check.

    Compose ``up -d`` reports container creation/start, not application
    readiness. A short connection reset during Rocket/Caddy startup is
    expected and must not turn a successful install into a false failure.
    """
    started = time.monotonic()
    while True:
        if ctx.get("stopped", lambda: False)():
            return {"ok": False, "error": f"{service_name} readiness wait was stopped."}
        health = check()
        if health.get("status") == "ok":
            _update_progress(
                ctx,
                step["id"],
                phase="ready",
                activity=f"{service_name} is healthy and accepting requests.",
                timeout_seconds=timeout,
            )
            return {"ok": True}
        elapsed = int(time.monotonic() - started)
        _update_progress(
            ctx,
            step["id"],
            phase="waiting_for_health_checks",
            activity=health.get("detail", f"Waiting for {service_name} to become ready."),
            timeout_seconds=timeout,
        )
        if elapsed >= timeout:
            return {
                "ok": False,
                "error": f"{service_name} did not become ready within "
                f"{max(1, (timeout + 59) // 60)} minute(s): " + health.get("detail", "health check failed"),
            }
        time.sleep(2)


def _update_progress(
    ctx: dict,
    step_id: str,
    *,
    phase: str,
    activity: str,
    timeout_seconds: int | None = None,
    containers: list[dict] | None = None,
) -> None:
    """Publish factual long-step progress when the bootstrap server supports it.

    The pure installer remains usable outside the setup page, so progress is
    an optional context capability rather than a hidden global dependency.
    """
    publish = ctx.get("progress")
    if callable(publish):
        publish(
            step_id,
            {"phase": phase, "activity": activity, "timeout_seconds": timeout_seconds, "containers": containers or []},
        )


def tailnet_https_origin(host: str, port: str) -> str:
    """Return a private HTTPS origin, omitting the standard HTTPS port."""
    host = host.rstrip(".")
    return f"https://{host}/" if port == "443" else f"https://{host}:{port}/"


def _propagate(res: dict) -> dict:
    """Translate an actions.py result into a fix result."""
    if res.get("need_terminal"):
        # The only way to get here is an expired administrator session.
        return {"ok": False, "error": res.get("error") or privilege.SESSION_EXPIRED}
    if not res.get("ok"):
        return {"ok": False, "error": "; ".join(res.get("log", []))[-500:] or "The command failed (see details)."}
    return {"ok": True}
