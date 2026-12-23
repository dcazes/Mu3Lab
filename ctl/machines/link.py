"""machine-link: the control port new computers join through, and the links that make an app on
another machine answer like a local one (docs/multi-machine-plan.md, 8.5 and 9.1).

One Caddy container per machine (``platform/machine-link``, Docker project ``mu3lab-link``; home's
folder is ``projects/mu3lab-link``, another machine's ``projects/mu3lab-link-<id>``, mirrored to it).
It holds, in the same Caddyfile:

- on home only, the control port: it listens on the home machine's tailnet address, port 7732,
  forwards a single request, ``POST /api/v1/machines/join``, to the dashboard's API with the key the
  API trusts from the ingress, and answers 404 to everything else. The join code is what lets a
  computer in. It is open only while it is needed: while a join code is open (or was just used, so
  the answer to that computer isn't cut off) and while any computer has finished joining. ``refresh``
  makes it so; ``join.create`` and ``join.cancel`` call it, and so does the worker's upkeep loop,
  which is what closes it after a code expires;
- **inbound** listeners on this machine's tailnet address for every app that runs here, which accept
  only requests carrying this machine's link token;
- **outbound** listeners on 127.0.0.1 for every app that runs on another machine, which forward to
  that machine's inbound listener with its token.

A second container in the project, ``aliases``, answers for the Docker service names of apps on other
machines (``http://litellm:4000``) on the shared Docker networks and forwards the same way.
``refresh_all`` brings every machine's link right and is the call to make whenever a machine joins or
leaves or an app is installed, uninstalled or moved.

Link tokens never go into a file: they reach Compose in the environment of the start command, as the
ingress key does. The Caddyfiles hold ``{env.NAME}`` placeholders only.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import LINK_CONTROL_PORT, LINK_HEADER, LINK_UNREACHABLE_HEADER, PROBE_AGENT, agent_client, registry
from ctl.manifest.catalog import COMPOSE_FILE, App, Catalog, cached, shared_services
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "platform" / "machine-link"
PROJECT = "mu3lab-link"
API = "127.0.0.1:8787"
JOIN_PATH = "/api/v1/machines/join"
HOOKS_PATH = "/api/v1/backup-hooks/*"
GENERATION_PATH = "/api/v1/machines/generation"
HOOKS_ALIAS = "mu3lab-hooks"  # what a machine's backup client calls home's backup hooks (ctl/backup/remote.py)
# A code used this recently keeps the port open, so the answer to that computer isn't cut off.
LINGER = timedelta(minutes=2)
CADDYFILE = "Caddyfile"
ALIASES = "aliases.Caddyfile"
PEERS = "docker-compose.peers.yml"
LOGS = "logs"  # in the link's folder: ``<machine id>.log`` is touched whenever someone uses an app on that machine
ALIAS_LOG = "{machine}.aliases.log"  # the same for apps that called it container to container, through ``aliases``
# Apps whose calls through ``aliases`` count as someone using the other machine: chat and voice reach the model
# runner and speech app this way (LiteLLM). Other apps' container calls are left out, since some poll on a timer
# (ContextForge checks every connector hourly) and would keep a machine awake for nobody.
USED_THROUGH_ALIASES = frozenset({"model_runner", "speech"})
LOG_MOUNT = "/var/log/mu3lab-link"  # where the container sees it
SECRET_NAME = "link_token"
PEER_ENV = "MU3LAB_LINK_PEER_"
DIAL_TIMEOUT = "2s"
# Machines whose Docker can't answer now: nothing is sent to them until they are back (``refresh_all``).
UNAVAILABLE = frozenset({"asleep", "going_to_sleep", "waking", "offline", "updating", "leaving"})
Log = Callable[[str], None]

_HEADER = """# Written by Mu3Lab (ctl/machines/link.py); changes are replaced.
{
	auto_https off
	admin off
	# Keep the scheme and host people used (HTTPS at home's front door): otherwise each hop rewrites
	# X-Forwarded-Proto to http, and apps that build their sign-in return address from it break.
	# Only the front door, containers and the other machines (tailnet, with the link token) reach these.
	servers {
		trusted_proxies static private_ranges 100.64.0.0/10 fd7a:115c:a1e0::/48
	}
}
"""


class LinkError(RuntimeError):
    """The link couldn't be started or stopped; the message is safe to show."""


@dataclass(frozen=True, order=True)
class Peer:
    """Another machine, as a machine's link reaches its apps."""

    id: str
    name: str
    tailnet_ip: str

    @property
    def env(self) -> str:
        """The environment variable that holds the machine's link token."""
        return PEER_ENV + re.sub(r"[^A-Z0-9]", "_", self.id.upper())

    @classmethod
    def of(cls, machine: registry.Machine) -> Peer:
        if not machine.tailnet_ip:
            raise LinkError(f"{machine.name} doesn't have a private network address yet.")
        return cls(machine.id, machine.name, machine.tailnet_ip)


@dataclass(frozen=True, order=True)
class Alias:
    """A Docker service name of an app on another machine, answered on the shared networks."""

    name: str
    container_port: int
    peer: Peer
    host_port: int
    logged: bool = False  # a call counts as use of the peer (``USED_THROUGH_ALIASES``)


@dataclass(frozen=True)
class Plan:
    """Everything one machine's link needs: its files, and the environment the start command carries."""

    caddyfile: str
    aliases: str
    override: str
    env: dict[str, str]  # holds the tokens: passed to Compose, never written

    def files(self) -> dict[str, str]:
        return {CADDYFILE: self.caddyfile, ALIASES: self.aliases, PEERS: self.override}


def folder_name(machine: registry.Machine) -> str:
    """The runtime project folder of a machine's link: home's has no suffix."""
    return PROJECT if machine.is_home else f"{PROJECT}-{machine.id}"


def project_dir(paths: RuntimePaths = RuntimePaths(), machine: registry.Machine | None = None) -> Path:
    return paths.projects / (folder_name(machine) if machine else PROJECT)


def last_use(machine: registry.Machine, paths: RuntimePaths = RuntimePaths()) -> float | None:
    """When (epoch seconds) someone last asked an app on ``machine`` through home's link; None if never.

    The logs hold no probes (``_outbound``), so their newest modification time is the answer: the
    link's own, and the aliases container's for chat and voice reaching a model or speech app.
    """
    folder = project_dir(paths) / LOGS
    seen = []
    for name in (f"{machine.id}.log", ALIAS_LOG.format(machine=machine.id)):
        with contextlib.suppress(OSError):
            seen.append((folder / name).stat().st_mtime)
    return max(seen, default=None)


def caddyfile_path(paths: RuntimePaths = RuntimePaths()) -> Path:
    return project_dir(paths) / CADDYFILE


# ---------------------------------------------------------------- Caddyfiles


def _control(tailnet_ip: str) -> str:
    """The control port: the join request and the backup hooks go to the API, everything else is 404.

    The key goes in from Caddy's environment (``MU3LAB_JOIN_TOKEN``), never into this text, so
    the file holds nothing private. Client-supplied identity and key headers are dropped first, and
    the source address is the connection's own, which the API's rate limit reads.
    """
    return f"""
http://{tailnet_ip}:{LINK_CONTROL_PORT} {{
	bind {tailnet_ip}
	@join {{
		method POST
		path {JOIN_PATH}
	}}
	handle @join {{
		request_body {{
			max_size 64KB
		}}
		route {{
			request_header -X-Authentik-*
			request_header -X-Mu3Lab-Proxy-Token
			request_header -X-Mu3Lab-Join-Token
			reverse_proxy {API} {{
				header_up X-Mu3Lab-Join-Token {{env.MU3LAB_JOIN_TOKEN}}
				header_up X-Forwarded-For {{http.request.remote.host}}
			}}
		}}
	}}
	@hooks {{
		method POST
		path {HOOKS_PATH}
	}}
	handle @hooks {{
		request_body {{
			max_size 8KB
		}}
		route {{
			request_header -X-Authentik-*
			request_header -X-Mu3Lab-Proxy-Token
			request_header -X-Mu3Lab-Join-Token
			request_header -{LINK_HEADER}
			# A backup waits for its databases to be copied, so this answers late; the hook's own bearer
			# token is the authentication (ctl/api/routes/backup_hooks.py).
			reverse_proxy {API}
		}}
	}}
	@generation {{
		method GET
		path {GENERATION_PATH}
	}}
	handle @generation {{
		route {{
			request_header -X-Authentik-*
			request_header -X-Mu3Lab-Proxy-Token
			request_header -X-Mu3Lab-Join-Token
			request_header -{LINK_HEADER}
			# Which home generation this machine serves: a home coming back asks it (home_guard, plan 16.7).
			reverse_proxy {API}
		}}
	}}
	handle {{
		respond 404
	}}
}}
"""


def _inbound(tailnet_ip: str, port: int, sources: Iterable[str] = ()) -> str:
    """An app of this machine, for the other machines: only a request with this machine's token passes.

    The site is ``:<port>`` bound to the address, not ``http://<address>:<port>``: that would match only
    requests whose Host header is the address, and the callers' Host (the private name) is passed through.

    ``sources`` are the other machines' tailnet addresses. A request must come from one of them *and*
    carry the token, so a token that leaks (a container's environment, a log) is useless to any other
    device on the tailnet. Tailscale vouches for the address of a connection; the token alone is a
    password that every machine with apps holds. With no other machine known the token stands alone.
    """
    where = sorted(set(sources))
    return f"""
:{port} {{
	bind {tailnet_ip}
	@link {{
{f"		remote_ip {' '.join(where)}{chr(10)}" if where else ""}		header {LINK_HEADER} {{env.MU3LAB_LINK_TOKEN}}
	}}
	handle @link {{
		request_header -{LINK_HEADER}
		reverse_proxy 127.0.0.1:{port}
	}}
	handle {{
		respond 403
	}}
}}
"""


def _words(name: str) -> str:
    """A machine's name made safe to sit inside a quoted Caddyfile string."""
    return re.sub(r'[\\"{}\x00-\x1f]', "", name).strip() or "That computer"


def _upstream(peer: Peer, port: int) -> str:
    """The proxy to another machine's inbound listener, and the answer when it can't be reached.

    Only a failure of this hop carries ``X-Mu3Lab-Link-Unreachable``: an app that answers 502 itself
    passes through untouched, so "the computer is off" and "the app is down" stay apart.
    """
    return f"""	reverse_proxy http://{peer.tailnet_ip}:{port} {{
		header_up {LINK_HEADER} {{env.{peer.env}}}
		transport http {{
			dial_timeout {DIAL_TIMEOUT}
		}}
	}}
	handle_errors {{
		header {LINK_UNREACHABLE_HEADER} {peer.id}
		respond "{_words(peer.name)} isn't reachable" 502
	}}
"""


def _outbound(peer: Peer, port: int) -> str:
    """An app of another machine, on this one's loopback address as if it ran here (any Host passes through).

    Requests are logged to a file per machine (``last_use``) minus Mu3Lab's own probes and with the
    request itself left out: only that something was asked, and when, is kept.
    """
    return f"""
:{port} {{
	bind 127.0.0.1
{_upstream(peer, port)}{_use_log(f"{peer.id}.log")}}}
"""


def _use_log(file: str) -> str:
    """Log that a request came (never the request itself), minus Mu3Lab's own probes (``last_use``)."""
    return f"""	@probe header User-Agent {PROBE_AGENT}
	log_skip @probe
	log {{
		output file {LOG_MOUNT}/{file} {{
			mode 0644
			roll_size 1mb
			roll_keep 2
		}}
		format filter {{
			wrap json
			fields {{
				request delete
			}}
		}}
	}}
"""


def render(
    tailnet_ip: str,
    *,
    control: bool = True,
    inbound: Iterable[int] = (),
    outbound: Iterable[tuple[Peer, int]] = (),
    sources: Iterable[str] = (),
) -> str:
    """A machine's link Caddyfile: the control port (home), then inbound and outbound listeners.

    ``sources``: the addresses the inbound listeners accept requests from (the other machines').
    """
    parts = [_HEADER]
    if control:
        parts.append(_control(tailnet_ip))
    where = tuple(sources)
    parts.extend(_inbound(tailnet_ip, port, where) for port in sorted(set(inbound)))
    parts.extend(_outbound(peer, port) for peer, port in sorted(set(outbound)))
    return "".join(parts)


def render_aliases(entries: Iterable[Alias]) -> str:
    """The Caddyfile of the container that answers for remote apps' Docker service names.

    A site per alias and container port, matched on the name the caller used, so two services that
    share a container port don't collide. Each forwards straight to the other machine's inbound
    listener on the published host port; a ``logged`` one also counts as use of that machine.
    """
    parts = [_HEADER]
    for entry in sorted(entries):
        used = _use_log(ALIAS_LOG.format(machine=entry.peer.id)) if entry.logged else ""
        parts.append(
            f"\nhttp://{entry.name}:{entry.container_port} {{\n{_upstream(entry.peer, entry.host_port)}{used}}}\n"
        )
    return "".join(parts)


def render_override(peers: Iterable[Peer], networks: dict[str, list[str]]) -> str:
    """The Compose override: each peer's token as an environment variable, and the aliases per network.

    Only variable names are written; Compose fills in the values from the start command's environment.
    """
    environment = {peer.env: f"${{{peer.env}:?link key missing}}" for peer in sorted(set(peers))}
    services: dict[str, dict] = {}
    if environment:
        services["link"] = {"environment": dict(environment)}
    if environment or networks:
        services["aliases"] = {
            **({"environment": dict(environment)} if environment else {}),
            **(
                {"networks": {name: {"aliases": names} for name, names in sorted(networks.items())}} if networks else {}
            ),
        }
    document = {"services": services}
    return "# Written by Mu3Lab (ctl/machines/link.py); changes are replaced.\n" + yaml.safe_dump(
        document, sort_keys=False, default_flow_style=False
    )


# ---------------------------------------------------------------- what to link


def installed(app: App, paths: RuntimePaths) -> bool:
    """Core apps are always present; an optional app is installed while its project exists on home."""
    return app.manifest.tier != "optional" or (paths.projects / app.id / COMPOSE_FILE).is_file()


def apps_by_machine(paths: RuntimePaths, catalog: Catalog) -> dict[str, list[App]]:
    """The installed apps on each machine (every machine has a key), by machine id."""
    state = ControlState.runtime(paths)
    if state is None:
        raise LinkError("Mu3Lab isn't set up on this computer yet.")
    machines = registry.all_machines(paths)
    home_id = next(machine.id for machine in machines if machine.is_home)
    placements = state.placements()
    found: dict[str, list[App]] = {machine.id: [] for machine in machines}
    for app in catalog.apps:
        # An app whose machine was forgotten (lost) has no machine to be linked to.
        if installed(app, paths) and placements.get(app.id, home_id) in found:
            found[placements.get(app.id, home_id)].append(app)
    return found


def linked_ports(app: App) -> list[int]:
    """The ports the home ingress and other apps reach an app on: its own and its extra routes'.

    ``tailnet`` and ``home`` extra ports aren't linked: devices reach them on the app's own machine.
    """
    manifest = app.manifest
    return sorted({manifest.service.local_port, *(route.local_port for route in manifest.extra_routes)})


def alias_services(app: App) -> list[tuple[int, int, dict[str, tuple[str, ...]]]]:
    """``(host port, container port, names by network)`` for each loopback port a shared-network service publishes.

    The host port is what the app's machine listens on (and links to); the container port is what
    another app's container calls the service on. They often differ (``127.0.0.1:9001:9000``).
    A service that publishes nothing can't be linked and has no entry (``placement`` keeps its
    callers on the same machine).
    """
    compose = app.folder / COMPOSE_FILE
    if not compose.is_file():
        return []
    return [
        (host, container, service.aliases)
        for service in shared_services(compose)
        for host, container in service.published
    ]


def link_token(machine: registry.Machine, paths: RuntimePaths = RuntimePaths()) -> str:
    """A machine's link token (SecretStore ``machine:<id>`` / ``link_token``).

    Another machine's was made when it joined. The home machine's is made the first time it is needed.
    """
    vault, scope = SecretStore(paths), f"machine:{machine.id}"
    value = vault.get(scope, SECRET_NAME)
    if isinstance(value, str) and value:
        return value
    if not machine.is_home:
        raise LinkError(f"Mu3Lab has no link key for {machine.name}.")
    value = secrets.token_hex(32)
    vault.put(scope, SECRET_NAME, value)
    return value


JOIN_SCOPE = "machine-join"
JOIN_SECRET = "control_token"


def join_token(paths: RuntimePaths = RuntimePaths()) -> str:
    """The key home's link control port adds to a join request (SecretStore ``machine-join`` / ``control_token``).

    It is its own key, not the front door's: the control port can only ever vouch for join requests,
    and the API's join route trusts nothing else. Made the first time it is needed.
    """
    vault = SecretStore(paths)
    value = vault.get(JOIN_SCOPE, JOIN_SECRET)
    if isinstance(value, str) and value:
        return value
    value = secrets.token_hex(32)
    vault.put(JOIN_SCOPE, JOIN_SECRET, value)
    return value


def from_join_port(supplied: str, paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether a request carries the join key, so it came through home's link control port."""
    expected = SecretStore(paths).get(JOIN_SCOPE, JOIN_SECRET)
    return isinstance(expected, str) and bool(expected and supplied) and secrets.compare_digest(expected, supplied)


def build(
    machine: registry.Machine,
    paths: RuntimePaths = RuntimePaths(),
    catalog: Catalog | None = None,
    *,
    machines: list[registry.Machine] | None = None,
) -> Plan:
    """The link of one machine, from data: the apps installed on each machine and their compose files."""
    apps = apps_by_machine(paths, catalog or cached())
    everyone = machines if machines is not None else registry.all_machines(paths)
    others = [other for other in everyone if other.id != machine.id]
    folder = project_dir(paths, machine)
    env = {
        "MU3LAB_LINK_CADDYFILE": str(folder / CADDYFILE),
        "MU3LAB_ALIASES_CADDYFILE": str(folder / ALIASES),
        "MU3LAB_LINK_LOGS": str(folder / LOGS),
        # Only the home machine's link forwards the join request, with the join key (``join_token``).
        "MU3LAB_JOIN_TOKEN": "unused",
    }
    if machine.is_home:
        env["MU3LAB_JOIN_TOKEN"] = join_token(paths)
    if not machine.tailnet_ip:
        raise LinkError(f"{machine.name} doesn't have a private network address yet.")
    inbound: set[int] = set()
    outbound: set[tuple[Peer, int]] = set()
    aliases: dict[tuple[str, int], Alias] = {}
    names: dict[str, set[str]] = {}
    peers: set[Peer] = set()
    # The names this machine's own apps answer to on the shared networks. An alias for a remote
    # app's service of the same name ("app", "edge", "api"...) would make Docker hand some callers
    # the link instead of the local container (one app's edge reached another app's "app").
    local: dict[str, set[str]] = {}
    if others:
        for app in apps.get(machine.id, []):
            inbound.update(linked_ports(app))
            inbound.update(host for host, _container, _names in alias_services(app))
            compose = app.folder / COMPOSE_FILE
            for service in shared_services(compose) if compose.is_file() else ():
                for network, called in service.aliases.items():
                    local.setdefault(network, set()).update(called)
    for other in others:
        for app in apps.get(other.id, []):
            ports, services = linked_ports(app), alias_services(app)
            peer = Peer.of(other)
            peers.add(peer)
            outbound.update((peer, port) for port in ports)
            for host, container, by_network in services:
                for network, called_by in by_network.items():
                    for name in called_by:
                        if name in local.get(network, ()):
                            continue
                        # Two remote apps may use the same name and port: the first one (by app id) keeps it.
                        logged = bool(USED_THROUGH_ALIASES & set(app.manifest.capabilities))
                        kept = aliases.setdefault((name, container), Alias(name, container, peer, host, logged))
                        if kept.peer == peer and kept.host_port == host:
                            names.setdefault(network, set()).add(name)
    if not machine.is_home and apps.get(machine.id):
        # The backup client here calls home's backup hooks by this name (home's control port, which
        # checks the hook's own bearer token and ignores the link's header).
        home = next(other for other in others if other.is_home)
        peer = Peer.of(home)
        peers.add(peer)
        aliases[(HOOKS_ALIAS, LINK_CONTROL_PORT)] = Alias(HOOKS_ALIAS, LINK_CONTROL_PORT, peer, LINK_CONTROL_PORT)
        names.setdefault("mu3lab_backend", set()).add(HOOKS_ALIAS)
    if peers:
        tokens = {other.id: link_token(other, paths) for other in others if other.id in {peer.id for peer in peers}}
        env.update({peer.env: tokens[peer.id] for peer in peers})
    env["MU3LAB_LINK_TOKEN"] = link_token(machine, paths) if others else "unused"
    return Plan(
        caddyfile=render(
            machine.tailnet_ip,
            control=machine.is_home,
            inbound=inbound,
            outbound=outbound,
            sources=[other.tailnet_ip for other in others if other.tailnet_ip],
        ),
        aliases=render_aliases(aliases.values()),
        override=render_override(peers, {network: sorted(found) for network, found in names.items()}),
        env=env,
    )


# ---------------------------------------------------------------- start, stop, keep right


def wanted(paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> bool:
    """Whether home's link should run: a code is open or was just used, or a computer has joined.

    A computer still ``joining`` doesn't count: it already has its answer, and a new join brings a
    new code, which opens the port again.
    """
    state = ControlState.runtime(paths)
    if state is None:
        return False
    moment = now or datetime.now(UTC)
    stamp = moment.isoformat(timespec="seconds")
    since = (moment - LINGER).isoformat(timespec="seconds")
    if state.open_joins(stamp) or state.joins_used_since(since):
        return True
    return any(row["role"] != "home" and row["state"] != "joining" for row in state.machines())


def is_open(paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether Mu3Lab has opened home's link (its Caddyfile exists); ``stop`` removes the files."""
    return caddyfile_path(paths).is_file()


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _write(folder: Path, files: dict[str, str]) -> bool:
    """Write the files that differ, atomically; True when any did."""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    (folder / LOGS).mkdir(mode=0o755, exist_ok=True)  # made here, so Docker doesn't make it for root
    changed = False
    for name, text in files.items():
        target = folder / name
        if _read(target) == text:
            continue
        changed = True
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.chmod(0o644)  # read by Caddy inside the container; holds no secrets
        os.replace(temporary, target)
    return changed


def _is_current(folder: Path, plan: Plan) -> bool:
    return all(_read(folder / name) == text for name, text in plan.files().items())


def _forget_files(folder: Path) -> None:
    """Remove the written files, so the next ``refresh`` starts the link again."""
    for name in (CADDYFILE, ALIASES, PEERS):
        (folder / name).unlink(missing_ok=True)


def _home(paths: RuntimePaths) -> registry.Machine:
    try:
        return registry.home(paths)
    except LookupError as exc:
        raise LinkError("Mu3Lab isn't set up on this computer yet.") from exc


def apply(log: Log, paths: RuntimePaths = RuntimePaths(), catalog: Catalog | None = None) -> None:
    """Write home's link files for its current state and start (or restart) the link."""
    home = _home(paths)
    if not home.tailnet_ip:
        raise LinkError("This computer doesn't know its private network address yet.")
    plan = build(home, paths, catalog)
    folder = project_dir(paths, home)
    changed = _write(folder, plan.files())
    code, output = actions.compose_up(
        SOURCE, log, timeout=300, env=plan.env, extra_files=[folder / PEERS], recreate=changed
    )
    if code != 0:
        _forget_files(folder)  # so the next pass tries again instead of finding everything "current"
        raise LinkError(f"The joining port couldn't be opened: {output.strip()[-200:]}")


def stop(log: Log, paths: RuntimePaths = RuntimePaths()) -> None:
    """Stop home's link and remove its files. Safe to run when it is already stopped."""
    folder = project_dir(paths)
    # Compose reads the whole file, so every required name needs a value, though none is used here.
    env = {
        "MU3LAB_LINK_CADDYFILE": str(folder / CADDYFILE),
        "MU3LAB_ALIASES_CADDYFILE": str(folder / ALIASES),
        "MU3LAB_LINK_LOGS": str(folder / LOGS),
        "MU3LAB_LINK_TOKEN": "unused",
        "MU3LAB_JOIN_TOKEN": "unused",
    }
    code, output = actions.compose_down(SOURCE, log, env=env)
    if code != 0:
        raise LinkError(f"The joining port couldn't be closed: {output.strip()[-200:]}")
    _forget_files(folder)


def _containers(log: Log, *which: str) -> list[str]:
    code, output = actions.docker_cmd(
        ["docker", "ps", *which, "--filter", f"label=com.docker.compose.project={PROJECT}"], log, timeout=60
    )
    if code != 0:
        raise LinkError(f"This machine's link couldn't be looked at: {output.strip()[-200:]}")
    return re.findall(r"^[0-9a-f]{12,64}$", output, re.MULTILINE)


def release(log: Log) -> None:
    """Stop this machine's own link while it becomes home, whatever it was configured for.

    Until now sign-in, the vault and the front door ran at the old home, so the link listens on their
    ports here and answers for their names. ``refresh_all`` replaces it once this machine is home;
    ``resume`` starts it again when that is abandoned (the containers keep their keys).
    """
    if found := _containers(log, "-q"):
        code, output = actions.docker_cmd(["docker", "stop", "--time", "3", *found], log, timeout=60)
        if code != 0:
            raise LinkError(f"This machine's link couldn't be stopped: {output.strip()[-200:]}")


def resume(log: Log) -> None:
    """Start the link ``release`` stopped."""
    if found := _containers(log, "-aq"):
        code, output = actions.docker_cmd(["docker", "start", *found], log, timeout=60)
        if code != 0:
            raise LinkError(f"This machine's link couldn't be started again: {output.strip()[-200:]}")


def refresh(log: Log = lambda _line: None, paths: RuntimePaths = RuntimePaths(), *, resend: bool = False) -> str:
    """Open, update or close home's link as needed; returns "opened", "closed" or "unchanged".

    ``resend`` starts it even when the files say it is current (see ``refresh_remote``).
    """
    if wanted(paths):
        try:
            current = target_is_current(paths)
        except (LookupError, LinkError):
            current = False
        if is_open(paths) and current and not resend:
            return "unchanged"
        apply(log, paths)
        return "opened"
    if is_open(paths):
        stop(log, paths)
        return "closed"
    return "unchanged"


def target_is_current(paths: RuntimePaths = RuntimePaths(), catalog: Catalog | None = None) -> bool:
    """Whether home's files on disk are what its current state would write."""
    home = registry.home(paths)
    return bool(home.tailnet_ip) and _is_current(project_dir(paths, home), build(home, paths, catalog))


def refresh_remote(
    machine: registry.Machine,
    log: Log = lambda _line: None,
    paths: RuntimePaths = RuntimePaths(),
    catalog: Catalog | None = None,
    *,
    client: agent_client.AgentClient | None = None,
    resend: bool = False,
) -> str:
    """Bring another machine's link right: "unchanged", or "updated" after sending it and starting it again.

    ``resend`` sends it even when home's copy says it is current: the machine may have been home meanwhile.
    """
    plan = build(machine, paths, catalog)
    folder = project_dir(paths, machine)
    if not resend and _is_current(folder, plan):
        return "unchanged"
    changed = _write(folder, plan.files())
    # The remote Docker reads the compose file and the Caddyfiles from its own disk, at this same path.
    _copy_text(SOURCE / COMPOSE_FILE, folder / COMPOSE_FILE)
    try:
        # A folder that was replaced there took the running containers' mounts with it: they are made again.
        replaced = agent_client.sync_folder(machine, folder.name, paths, client=client)
    except (agent_client.MachineUnreachable, agent_client.MachineAsleep):
        _forget_files(folder)
        raise
    code, output = actions.compose_up(
        folder, log, timeout=600, env=plan.env, extra_files=[folder / PEERS], recreate=changed or replaced
    )
    if code != 0:
        _forget_files(folder)
        raise LinkError(f"{machine.name}'s link couldn't be started: {output.strip()[-200:]}")
    return "updated"


def _copy_text(source: Path, target: Path) -> None:
    text = source.read_text(encoding="utf-8")
    if _read(target) != text:
        target.write_text(text, encoding="utf-8")
        target.chmod(0o644)


def refresh_all(
    log: Log = lambda _line: None,
    paths: RuntimePaths = RuntimePaths(),
    catalog: Catalog | None = None,
    *,
    client: Callable[[registry.Machine], agent_client.AgentClient] | None = None,
    resend: bool = False,
) -> dict[str, str]:
    """Bring every machine's link right; idempotent, and a machine whose files are current isn't touched.

    Call it when a machine joins or leaves and when an app is installed, uninstalled or moved: each
    machine's link then differs. Home's follows ``refresh`` (it closes with nothing to join or link).
    A machine that can't be reached now is skipped and reported ("skipped"); the others are still
    done, and the problems are raised together at the end as one ``LinkError``.
    """
    results: dict[str, str] = {}
    problems: list[str] = []
    try:
        machines = registry.all_machines(paths)
    except LookupError as exc:
        raise LinkError("Mu3Lab isn't set up on this computer yet.") from exc
    for machine in machines:
        try:
            if machine.is_home:
                results[machine.id] = refresh(log, paths, resend=resend)
            elif machine.state in UNAVAILABLE:
                results[machine.id] = "skipped"
            else:
                results[machine.id] = refresh_remote(
                    machine, log, paths, catalog, client=client(machine) if client else None, resend=resend
                )
        except (LinkError, agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
            results[machine.id] = "failed"
            problems.append(str(exc))
    if problems:
        raise LinkError(" ".join(problems))
    return results


def forget(machine: registry.Machine, paths: RuntimePaths = RuntimePaths()) -> None:
    """Delete home's copies of a machine's link and relay folders (it is being forgotten)."""
    for prefix in registry.PER_MACHINE_PREFIXES:
        with contextlib.suppress(OSError):
            shutil.rmtree(paths.projects / f"{prefix}{machine.id}")
