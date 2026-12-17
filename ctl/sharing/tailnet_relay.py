"""Let app containers reach this server's private HTTPS address (see platform/tailnet-relay).

Apps that sign in through Authentik fetch its sign-in settings from the
server's private name from inside their containers. Tailscale (1.104 and
later) accepts that connection only over the tailnet or from the host itself,
so it refuses containers. Each such app maps the name to Docker's host
address; the relay listens there, on port 443 only, and forwards the still
encrypted connection to Tailscale.

Every machine runs one, so apps on another machine sign in the same way. Its configuration is per
machine: home's is ``projects/tailnet-relay``; another machine's is ``projects/tailnet-relay-<id>``
(a copy of the compose file and its own ``nginx.conf``, since Docker's host address differs there),
mirrored to that machine and started through its Docker context. The relay always forwards to
home's private address, not its name: nginx looks a name up only when it starts, and the name moves
to another machine when home does.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from collections.abc import Callable
from pathlib import Path

from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, registry

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "platform" / "tailnet-relay"
PORT = 443
PROJECT = "tailnet-relay"
COMPOSE_NAME = "mu3lab-tailnet-relay"  # the Compose project name in platform/tailnet-relay

Log = Callable[[str], None]


class RelayError(RuntimeError):
    """The relay on another machine couldn't be made; the message is safe to show."""


def config_path(paths: RuntimePaths | None = None) -> Path:
    return (paths or RuntimePaths()).projects / "tailnet-relay" / "nginx.conf"


def host_address(log: Log, *, context: str | None = None) -> str:
    """The address Docker gives containers for ``host-gateway``: the default bridge's gateway.

    ``context`` names another machine, whose Docker has its own bridge.
    """
    rc, out = actions.docker_cmd(
        ["docker", "network", "inspect", "bridge", "--format", "{{json .IPAM.Config}}"],
        log,
        timeout=30,
        context=context,
    )
    if rc != 0:
        return ""
    try:
        configs = json.loads(out.strip().splitlines()[-1])
        for config in configs or []:
            gateway = ipaddress.ip_address(str(config.get("Gateway", "")))
            if gateway.version == 4 and gateway.is_private:
                return str(gateway)
    except (ValueError, IndexError, AttributeError, TypeError):
        pass
    return ""


def render(host: str, address: str) -> str:
    """nginx stream configuration: TCP pass-through from ``address:443`` to ``host:443``."""
    ipaddress.IPv4Address(address)
    if not host or any(char.isspace() or char in ";{}'\"" for char in host):
        raise ValueError("This server's private name is not valid.")
    return f"""# Written by Mu3Lab (ctl/sharing/tailnet_relay.py); changes are replaced.
user nginx;
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events {{ worker_connections 512; }}
stream {{
  server {{
    listen {address}:{PORT};
    # Only containers on this computer; Docker's networks use private addresses.
    allow 10.0.0.0/8;
    allow 172.16.0.0/12;
    allow 192.168.0.0/16;
    deny all;
    proxy_connect_timeout 10s;
    proxy_pass {host}:{PORT};
  }}
}}
"""


def _listening(address: str) -> bool:
    try:
        with socket.create_connection((address, PORT), timeout=3):
            return True
    except OSError:
        return False


def status(host: str, log: Log, paths: RuntimePaths | None = None) -> dict[str, str]:
    """``ready`` when the relay runs with the configuration for this server; otherwise ``missing``."""
    if not host:
        return {"state": "missing", "detail": "This server's private address is not known yet."}
    address = host_address(log)
    if not address:
        return {"state": "missing", "detail": "Docker's host address is not known yet."}
    try:
        current = config_path(paths).read_text(encoding="utf-8")
    except OSError:
        current = ""
    if current != render(host, address):
        return {"state": "missing", "detail": "Apps cannot reach this server's private address yet."}
    if not _listening(address):
        return {"state": "missing", "detail": "The relay for apps' sign-in is not running."}
    return {"state": "ready", "detail": "Apps can reach this server's private address."}


def apply(host: str, log: Log, paths: RuntimePaths | None = None) -> dict:
    # home only: this is home's own relay (the folder has no machine suffix); other machines' are made by ``ensure`` below.
    address = host_address(log)
    if not host or not address:
        return {"ok": False, "error": "This server's private address or Docker's host address is not known yet."}
    target = config_path(paths)
    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    target.write_text(render(host, address), encoding="utf-8")
    target.chmod(0o644)  # read by nginx inside the container; holds no secrets
    rc, out = actions.compose_up(SOURCE, log, timeout=300, env={"MU3LAB_RELAY_CONFIG": str(target)}, recreate=True)
    log(out or f"(exit {rc})")
    if rc != 0:
        return {"ok": False, "error": "The relay for apps' sign-in could not start (see log)."}
    for _ in range(15):
        if _listening(address):
            return {"ok": True}
        time.sleep(1)
    return {"ok": False, "error": f"The relay started but nothing answers on {address}:{PORT}."}


def folder_name(machine: registry.Machine) -> str:
    """The runtime project folder of a machine's relay: home's has no suffix."""
    return PROJECT if machine.is_home else f"{PROJECT}-{machine.id}"


def restore(machine_id: str, log: Log, paths: RuntimePaths) -> None:
    """On another machine itself: run its relay again as home last sent it (it stopped becoming home)."""
    config = paths.projects / f"{PROJECT}-{machine_id}" / "nginx.conf"
    if not config.is_file():
        return
    code, output = actions.compose_up(SOURCE, log, timeout=300, env={"MU3LAB_RELAY_CONFIG": str(config)}, recreate=True)
    if code != 0:
        raise RelayError(output.strip()[-200:])


def ensure(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths | None = None,
    *,
    client: agent_client.AgentClient | None = None,
) -> dict:
    """Run the relay on ``machine``, forwarding to home's private address; ``{"ok": True}`` when it is up.

    Another machine's relay is configured for that machine's own Docker host address, mirrored to it
    and started in its Docker context (the folder's name tells ``actions`` which machine). Nothing is
    restarted when the configuration is unchanged and the relay is already running.
    """
    paths = paths or RuntimePaths()
    try:
        home = registry.home(paths)
    except LookupError as exc:
        raise RelayError("Mu3Lab isn't set up on this computer yet.") from exc
    if machine.is_home:
        return apply(home.tailnet_ip, log, paths)
    if not home.tailnet_ip:
        raise RelayError("This computer's private address isn't known yet.")
    address = host_address(log, context=machine.context)
    if not address:
        raise RelayError(f"Docker's host address on {machine.name} isn't known yet.")
    folder = paths.projects / folder_name(machine)
    target = folder / "nginx.conf"
    text = render(home.tailnet_ip, address)
    try:
        before = target.read_text(encoding="utf-8")
    except OSError:
        before = ""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    target.chmod(0o644)  # read by nginx inside the container; holds no secrets
    (folder / "docker-compose.yml").write_text(
        (SOURCE / "docker-compose.yml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    try:
        agent_client.sync_folder(machine, folder.name, paths, client=client)
    except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
        raise RelayError(str(exc)) from exc
    code, output = actions.compose_up(
        folder, log, timeout=600, env={"MU3LAB_RELAY_CONFIG": str(target)}, recreate=before != text
    )
    log(output or f"(exit {code})")
    if code != 0:
        raise RelayError(f"The relay for apps' sign-in on {machine.name} could not start: {output.strip()[-200:]}")
    code, listed = actions.docker_container_statuses(COMPOSE_NAME, context=machine.context)
    if code != 0 or "Up" not in listed:
        raise RelayError(f"The relay for apps' sign-in on {machine.name} started but isn't running.")
    return {"ok": True}
