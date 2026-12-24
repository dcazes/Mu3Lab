"""Home's side of adding a computer (docs/multi-machine-plan.md, 8.4).

An administrator asks for a code (``create``). The new computer sends it back with its facts
(``accept``), and a worker job finishes the set-up from here (``setup``): Docker over SSH, then the
shared networks. Only the hash of a code is kept; a code works once, for 30 minutes, and only five
tries a minute are heard from one address.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from ctl.alerts import checks as alert_checks
from ctl.host import actions, preflight
from ctl.host.runtime import RuntimePaths
from ctl.machines import KEY_MARKER, PROTOCOL, SERVICE_ID, link, registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.machines.registry import Machine
from ctl.sharing import tailnet_relay
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobConflict, JobStore, redact
from ctl.updates import platform_releases

ROOT = Path(__file__).resolve().parents[2]
CODE_LIFETIME = timedelta(minutes=30)
TRIES_PER_MINUTE = 5
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
HOME_KEY_SCOPE, HOME_KEY_NAME = "machines", "ssh_key"
INCLUDE_MARK = "# Mu3Lab: its computers' SSH settings"
_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
_DNS = re.compile(r"[A-Za-z0-9.-]{1,253}")
_TOKEN = re.compile(r"[0-9a-f]{32,128}")
_NODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")

_tries: dict[str, deque[float]] = {}
_tries_lock = threading.Lock()


class JoinRefused(Exception):
    """A computer can't join (or a code can't be made); ``message`` is safe to show, ``status`` the HTTP answer."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class SetupFailed(RuntimeError):
    """Finishing a computer's set-up stopped; the message is safe to show."""


# ---------------------------------------------------------------- codes


def _new_code() -> str:
    """80 random bits in Crockford base32, grouped as ``XXXX-XXXX-XXXX-XXXX``."""
    number = int.from_bytes(secrets.token_bytes(10), "big")
    letters = "".join(CROCKFORD[(number >> shift) & 31] for shift in range(75, -1, -5))
    return "-".join(letters[i : i + 4] for i in range(0, 16, 4))


def _normal(code: str) -> str:
    """A typed code as stored: capitals, no dashes or spaces, look-alike letters read as the digits."""
    text = re.sub(r"[\s-]", "", code).upper().translate(str.maketrans("OIL", "011"))
    return text if len(text) == 16 and all(letter in CROCKFORD for letter in text) else ""


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _allowed(source: str) -> bool:
    """Whether this address may try again: at most ``TRIES_PER_MINUTE`` in the last minute."""
    now = time.monotonic()
    with _tries_lock:
        for address in [key for key, times in _tries.items() if not times or now - times[-1] > 60]:
            del _tries[address]
        times = _tries.setdefault(source, deque())
        while times and now - times[0] > 60:
            times.popleft()
        if len(times) >= TRIES_PER_MINUTE:
            return False
        times.append(now)
        return True


def release(root: Path = ROOT) -> str:
    """The release the new computer must run: this checkout's tag, else its exact commit."""
    tag = platform_releases.exact_tag(root)
    if tag:
        return tag
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def command(code: str, home_name: str, root: Path = ROOT) -> str:
    """What to run on the new computer."""
    ref = release(root)
    if not ref:
        raise JoinRefused("Mu3Lab can't tell which version this computer runs.", 409)
    repository = platform_releases.REPOSITORY
    return f"git clone {repository} mu3lab && cd mu3lab && git checkout {ref} && ./install.sh --join {home_name}/{code}"


def create(actor: str, paths: RuntimePaths = RuntimePaths(), *, root: Path = ROOT) -> dict[str, Any]:
    """Make a join code for an administrator; returns ``id``, ``code``, ``expires_at`` and ``command``."""
    state = _state(paths)
    home = registry.Machine.from_row(state.home_machine())
    dns_name = home.dns_name.strip(".")
    if not dns_name:
        raise JoinRefused("This computer doesn't know its private network name yet. Try again in a minute.", 409)
    code = _new_code()
    now = datetime.now(UTC).replace(microsecond=0)
    join_id = secrets.token_hex(6)
    expires_at = (now + CODE_LIFETIME).isoformat()
    state.create_join(join_id, _hash(_normal(code)), actor, now=now.isoformat(), expires_at=expires_at)
    try:
        link.refresh(lambda _line: None, paths)
    except link.LinkError as exc:
        state.cancel_join(join_id, registry.now())
        raise JoinRefused(f"Mu3Lab couldn't open its door for new computers. {exc}", 503) from exc
    return {"id": join_id, "code": code, "expires_at": expires_at, "command": command(code, dns_name, root)}


def status(
    join_id: str, paths: RuntimePaths = RuntimePaths()
) -> tuple[Literal["waiting", "joined", "expired"], Machine | None]:
    """A code's state ("waiting", "joined" or "expired") and the machine that used it."""
    row = _state(paths).join(join_id)
    if row is None:
        raise LookupError("There is no such code.")
    if row["used_at"]:
        found = _state(paths).machine(row["machine_id"]) if row["machine_id"] else None
        return "joined", Machine.from_row(found) if found else None
    return ("waiting" if row["expires_at"] > registry.now() else "expired"), None


def cancel(join_id: str, paths: RuntimePaths = RuntimePaths()) -> None:
    """End an unused code now."""
    state = _state(paths)
    if state.join(join_id) is None:
        raise LookupError("There is no such code.")
    state.cancel_join(join_id, registry.now())
    with contextlib.suppress(link.LinkError):
        link.refresh(lambda _line: None, paths)  # closes the port if this was the last open code


def _state(paths: RuntimePaths) -> ControlState:
    state = ControlState.runtime(paths)
    if state is None:
        raise JoinRefused("Mu3Lab isn't set up on this computer yet.", 503)
    return state


# ---------------------------------------------------------------- the home SSH key


def ssh_dir(paths: RuntimePaths) -> Path:
    return paths.state / "ssh"


def _keygen(private: Path) -> None:
    """Make an ed25519 key pair at ``private`` (and ``private.pub``) with no passphrase."""
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", KEY_MARKER, "-f", str(private)],
        check=True,
        capture_output=True,
        timeout=30,
    )


def _write_private(path: Path, text: str, mode: int) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(mode)


def home_key(paths: RuntimePaths = RuntimePaths()) -> str:
    """Home's SSH public key line, making the key pair on first use.

    The pair lives in the secret store, and is written to ``state/ssh/id_ed25519`` (0600) because
    the ssh client needs a file.
    """
    secrets_store = SecretStore(paths)
    folder = ssh_dir(paths)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = folder / "id_ed25519"
    saved = secrets_store.get(HOME_KEY_SCOPE, HOME_KEY_NAME)
    if not isinstance(saved, dict) or not saved.get("private") or not saved.get("public"):
        for leftover in (private, private.with_suffix(".pub")):
            leftover.unlink(missing_ok=True)
        try:
            _keygen(private)
        except (OSError, subprocess.SubprocessError) as exc:
            raise JoinRefused("Mu3Lab couldn't make its SSH key. Is OpenSSH installed here?", 503) from exc
        private.chmod(0o600)
        saved = {
            "private": private.read_text(encoding="utf-8"),
            "public": private.with_suffix(".pub").read_text().strip(),
        }
        secrets_store.put(HOME_KEY_SCOPE, HOME_KEY_NAME, saved)
    if not private.is_file():
        _write_private(private, str(saved["private"]), 0o600)
    public = private.with_suffix(".pub")
    if not public.is_file():
        _write_private(public, f"{saved['public']}\n", 0o644)
    return str(saved["public"])


# ---------------------------------------------------------------- a computer asks to join


def _unique_id(state: ControlState, hostname: str) -> str:
    """An id from the hostname that no machine has ever had."""
    taken = {row["id"] for row in state.machines()}
    base = registry.slug(hostname)
    candidate, number = base, 1
    while candidate in taken:
        number += 1
        suffix = f"-{number}"
        candidate = f"{base[: 40 - len(suffix)]}{suffix}"
    return candidate


def _facts(payload: dict[str, Any]) -> dict[str, Any]:
    """The new computer's report, checked: it ends up in ssh settings and Docker commands."""
    facts = payload.get("facts")
    if not isinstance(facts, dict):
        raise JoinRefused("That computer's report is incomplete.")
    reported_lan = facts.get("lan")
    lan: dict[str, Any] = reported_lan if isinstance(reported_lan, dict) else {}
    try:
        tailnet_ip = str(ipaddress.ip_address(str(facts.get("tailnet_ip") or "")))
    except ValueError:
        raise JoinRefused("That computer's report has no private network address.") from None
    node_id = str(payload.get("node_id") or "")
    user = str(facts.get("ssh_user") or "")
    dns_name = str(facts.get("dns_name") or "")
    host_key = str(facts.get("ssh_host_key") or "").strip()
    token = str(payload.get("agent_token") or "")
    if not (
        _NODE.fullmatch(node_id)
        and _USER.fullmatch(user)
        and _DNS.fullmatch(dns_name)
        and re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{40,100}( [^\r\n]*)?", host_key)
        and _TOKEN.fullmatch(token)
    ):
        raise JoinRefused("That computer's report is incomplete.")
    return {
        "tailnet_ip": tailnet_ip,
        "node_id": node_id,
        "ssh_user": user,
        "dns_name": dns_name,
        "host_key": " ".join(host_key.split()[:2]),
        "token": token,
        "lan": {key: str(lan.get(key) or "") for key in ("ip", "mac", "iface", "cidr")},
        "stored": {key: value for key, value in facts.items() if key != "ssh_host_key"},
    }


def _connected_from(claimed: str, source_ip: str) -> bool:
    """Whether a computer's reported private address is the one its request really came from.

    A tailnet address can't be forged by the sender (WireGuard ties it to the device), so this is what
    stops a code holder from registering another device's address as its own. A mapped IPv4 address
    (``::ffff:100.64.0.7``) counts as the IPv4 one.
    """
    try:
        seen = ipaddress.ip_address(source_ip.strip())
        if isinstance(seen, ipaddress.IPv6Address) and seen.ipv4_mapped:
            seen = seen.ipv4_mapped
        return seen == ipaddress.ip_address(claimed)
    except ValueError:
        return False


def accept(
    code: str,
    payload: dict[str, Any],
    source_ip: str,
    paths: RuntimePaths = RuntimePaths(),
    *,
    root: Path = ROOT,
) -> dict[str, Any]:
    """A new computer presents its code: record it, queue its set-up, and answer with what it needs.

    Every check that can send the person away to fix something (version, a computer already joined)
    runs before the code is used up, so they can try again with the same code.
    """
    if not _allowed(source_ip):
        raise JoinRefused("Too many tries. Wait a minute and try again.", 429)
    state = _state(paths)
    now = registry.now()
    wanted = _normal(code)
    open_codes = state.open_joins(now) if wanted else []
    match = next((row for row in open_codes if hmac.compare_digest(row["code_hash"], _hash(wanted))), None)
    if match is None:
        raise JoinRefused("That code isn't right, or it has expired or been used.", 401)
    if payload.get("protocol") != PROTOCOL:
        raise JoinRefused("This computer runs a different version of Mu3Lab's joining. Use the command from Settings.")
    ref = release(root)
    if str(payload.get("version") or "") != ref:
        raise JoinRefused(f"Use Mu3Lab {ref} on the new computer (git checkout {ref}).")
    report = _facts(payload)
    if not _connected_from(report["tailnet_ip"], source_ip):
        raise JoinRefused("This computer reported a private network address other than the one it connected from.")
    for row in state.machines():
        if row["node_id"] != report["node_id"]:
            continue
        if row["state"] != "joining":
            raise JoinRefused(f"This computer is already part of Mu3Lab as {row['name']}.", 409)
        # A computer that began joining and didn't finish is trying again: clear the half-made record.
        if machine_job_active(paths):
            raise JoinRefused("Mu3Lab is busy with another computer. Try again in a minute.", 409)
        undo(Machine.from_row(row), paths)
    hostname = str(payload.get("hostname") or "").strip() or report["dns_name"].split(".")[0]
    machine_id = _unique_id(state, hostname)
    public_key = home_key(paths)
    link_token = secrets.token_hex(32)
    vault, scope = SecretStore(paths), f"machine:{machine_id}"
    vault.put(scope, "agent_token", report["token"])
    vault.put(scope, "link_token", link_token)
    vault.put(scope, "ssh_host_key", report["host_key"])
    lan = report["lan"]
    try:
        state.add_machine(
            machine_id,
            registry.readable(hostname),
            now,
            node_id=report["node_id"],
            tailnet_ip=report["tailnet_ip"],
            dns_name=report["dns_name"],
            ssh_user=report["ssh_user"],
            lan_ip=lan["ip"],
            lan_mac=lan["mac"],
            lan_iface=lan["iface"],
            lan_cidr=lan["cidr"],
            facts_json=json.dumps(report["stored"], sort_keys=True),
            agent_version=str(payload.get("version") or ""),
        )
    except ValueError as exc:
        _forget_secrets(vault, scope)
        raise JoinRefused(str(exc), 409) from exc
    store = JobStore.runtime(paths)
    try:
        if store is None:
            raise JoinRefused("Mu3Lab's job list isn't ready yet.", 503)
        queued = queue(store, "setup", machine_id, "machine-join", f"Setting up {registry.readable(hostname)}.")
    except (JobConflict, JoinRefused) as exc:
        state.delete_machine(machine_id)
        _forget_secrets(vault, scope)
        if isinstance(exc, JoinRefused):
            raise
        raise JoinRefused("Mu3Lab is busy with another computer. Try again in a minute.", 409) from exc
    if state.use_join(match["code_hash"], now) is None:
        # Another computer used the code a moment ago: take back what this request made.
        store.cancel(queued["id"], actor="machine-join")
        state.delete_machine(machine_id)
        _forget_secrets(vault, scope)
        raise JoinRefused("That code isn't right, or it has expired or been used.", 401)
    state.set_join_machine(match["id"], machine_id)
    home = registry.Machine.from_row(state.home_machine())
    return {
        "machine_id": machine_id,
        "home_ssh_key": public_key,
        "link_token": link_token,
        "home_tailnet_ip": home.tailnet_ip,
        "home_dns_name": home.dns_name,
    }


def _forget_secrets(vault: SecretStore, scope: str) -> None:
    """Delete everything kept for a machine: its tokens, SSH host key and backup sign-in."""
    for name in vault.list_names(scope):
        vault.delete(scope, name)


# ---------------------------------------------------------------- machine jobs


ACTIVE_JOB_STATES = frozenset({"queued", "running", "waiting_for_confirmation"})


def machine_job_active(paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether a machine job is queued or running. They share one lock, so only one runs at a time."""
    store = JobStore.runtime(paths)
    if store is None:
        return False
    return any(job["state"] in ACTIVE_JOB_STATES for job in store.jobs_for_service(SERVICE_ID, limit=100))


def queue(store: JobStore, action: str, machine_id: str, actor: str, detail: str) -> dict[str, str]:
    """Queue a worker job for one machine (``setup``, ``remove``); raises ``JobConflict`` when one is running."""
    return store.create(
        kind="lifecycle",
        service_id=SERVICE_ID,
        action=action,
        actor=actor,
        namespace="machines.join" if actor == "machine-join" else f"machines.{action}",
        params={"machine": machine_id},
        detail=detail,
    )


# ---------------------------------------------------------------- finishing the set-up (a worker job)


def _block(machine: Machine, folder: Path) -> str:
    return (
        f"# BEGIN {machine.context}\n"
        f"Host {machine.context}\n"
        f"    HostName {machine.tailnet_ip}\n"
        f"    User {machine.ssh_user}\n"
        f"    IdentityFile {folder / 'id_ed25519'}\n"
        "    IdentitiesOnly yes\n"
        f"    UserKnownHostsFile {folder / 'known_hosts'}\n"
        "    StrictHostKeyChecking yes\n"
        "    ConnectTimeout 5\n"  # a machine that is off says nothing: without this, minutes for each command
        f"# END {machine.context}\n"
    )


def _replace_block(path: Path, name: str, block: str) -> None:
    """Put ``block`` in the file in place of the one between ``# BEGIN name`` and ``# END name``."""
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    pattern = re.compile(rf"# BEGIN {re.escape(name)}\n.*?# END {re.escape(name)}\n", re.DOTALL)
    text = pattern.sub("", text)
    _atomic(path, text + block, 0o600)


def _drop_block(path: Path, name: str) -> None:
    """Take the ``# BEGIN name`` block out of the file; nothing happens when the file or block is gone."""
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(rf"# BEGIN {re.escape(name)}\n.*?# END {re.escape(name)}\n", re.DOTALL)
    if pattern.search(text):
        _atomic(path, pattern.sub("", text), 0o600)


def _atomic(path: Path, text: str, mode: int) -> None:
    temporary = path.with_name(f"{path.name}.mu3lab")
    _write_private(temporary, text, mode)
    os.replace(temporary, path)


def _write_known_hosts(machine: Machine, host_key: str, folder: Path) -> None:
    path = folder / "known_hosts"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept = [line for line in lines if line.split(" ", 1)[0] != machine.tailnet_ip]
    _atomic(path, "".join(f"{line}\n" for line in [*kept, f"{machine.tailnet_ip} {host_key}"]), 0o600)


def _drop_known_host(folder: Path, tailnet_ip: str) -> None:
    path = folder / "known_hosts"
    if not path.is_file():
        return
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if line.split(" ", 1)[0] != tailnet_ip]
    if len(kept) != len(lines):
        _atomic(path, "".join(f"{line}\n" for line in kept), 0o600)


def _include_in_user_config(config: Path, ssh_settings: Path) -> None:
    """Make the user's ssh client read Mu3Lab's own settings file, once.

    ``Include`` is read at the top of ``~/.ssh/config``: anywhere lower it would only apply under
    the ``Host`` block above it. Nothing else in the file is touched.
    """
    line = f"Include {ssh_settings}"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    if line in text.splitlines():
        return
    config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _atomic(config, f"{INCLUDE_MARK}\n{line}\n\n{text}", 0o600)


def _docker(log: Callable[[str], None], argv: list[str], context: str | None = None, **options: Any) -> tuple[int, str]:
    return actions.docker_cmd(argv, log, context=context, **options)


def _create_context(machine: Machine, log: Callable[[str], None]) -> None:
    """Make the Docker context, replacing an old one.

    Mu3Lab's own Docker commands keep their contexts in the person's ``~/.docker/contexts``
    (``actions._docker_config_env``), so making it once also lets their own ``docker context ls``
    see it and keeps it after a reboot.
    """
    _docker(log, ["docker", "context", "rm", "-f", machine.context])
    code, output = _docker(
        log, ["docker", "context", "create", machine.context, "--docker", f"host=ssh://{machine.context}"]
    )
    if code != 0:
        raise SetupFailed(f"Docker wouldn't add {machine.name}: {redact(output)[:300]}")


def _create_networks(machine: Machine, log: Callable[[str], None]) -> None:
    for network in preflight.MU3LAB_NETWORKS:
        code, _output = _docker(lambda line: None, ["docker", "network", "inspect", network], machine.context)
        if code == 0:
            continue
        result = actions.docker_network_create(
            network, log, internal=network in preflight.INTERNAL_NETWORKS, context=machine.context
        )
        if not result["ok"]:
            raise SetupFailed(f"{machine.name} wouldn't create its {network} network.")


def connect(
    machine: Machine,
    log: Callable[[str], None],
    paths: RuntimePaths = RuntimePaths(),
    *,
    user_ssh_config: Path | None = None,
) -> None:
    """Make another machine's Docker reachable from this computer: pin its SSH key, write the SSH settings
    and the Docker context. Joining does it, and so does a machine becoming home (the others are reached
    from the new home the same way)."""
    host_key = SecretStore(paths).get(f"machine:{machine.id}", "ssh_host_key")
    if not isinstance(host_key, str) or not host_key:
        raise SetupFailed(f"Mu3Lab has no record of {machine.name}'s SSH key.")
    folder = ssh_dir(paths)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    log(f"Pinning {machine.name}'s SSH key.")
    _write_known_hosts(machine, host_key, folder)
    _replace_block(folder / "config", machine.context, _block(machine, folder))
    _include_in_user_config(user_ssh_config or Path.home() / ".ssh" / "config", folder / "config")
    log(f"Adding {machine.name} to Docker.")
    _create_context(machine, log)


def setup(
    machine: Machine,
    log: Callable[[str], None],
    paths: RuntimePaths = RuntimePaths(),
    *,
    user_ssh_config: Path | None = None,
) -> None:
    """Finish adding a computer that joined: reach its Docker over SSH, prepare it, mark it on.

    The machine link (every machine's, since the new one changes them all) and the tailnet relay on
    the new machine are made after its Docker networks.
    """
    state = _state(paths)
    connect(machine, log, paths, user_ssh_config=user_ssh_config)
    code, output = _docker(log, ["docker", "info"], machine.context, timeout=60)
    if code != 0:
        raise SetupFailed(f"Mu3Lab can't reach Docker on {machine.name}: {redact(output)[-300:]}")
    log(f"Preparing {machine.name}'s Docker networks.")
    _create_networks(machine, log)
    log(f"Linking {machine.name} to this computer.")
    try:
        link.refresh_all(log, paths)
        tailnet_relay.ensure(machine, log, paths)
    except (link.LinkError, tailnet_relay.RelayError) as exc:
        raise SetupFailed(str(exc)) from exc
    now = registry.now()
    state.set_machine_state(machine.id, "on", now=now)
    state.set_machine(machine.id, last_seen=now)
    alert_checks.machine_joined(machine.id, machine.name, paths)
    log(f"{machine.name} is ready.")


# ---------------------------------------------------------------- starting over


def drop(
    machine: Machine, paths: RuntimePaths = RuntimePaths(), log: Callable[[str], None] = lambda _line: None
) -> None:
    """Take back what home made for a machine, except its row: Docker context, SSH settings, secrets, link folders.

    Every step copes with its thing already being gone, so this can run twice.
    """
    _docker(log, ["docker", "context", "rm", "-f", machine.context])
    folder = ssh_dir(paths)
    _drop_block(folder / "config", machine.context)
    _drop_known_host(folder, machine.tailnet_ip)
    _forget_secrets(SecretStore(paths), f"machine:{machine.id}")
    link.forget(machine, paths)  # home's copies of its link and relay folders


def undo(
    machine: Machine, paths: RuntimePaths = RuntimePaths(), log: Callable[[str], None] = lambda _line: None
) -> None:
    """Take back everything home made for a machine that never finished joining, and delete its row.

    The computer itself isn't asked here (see ``remove``).
    """
    drop(machine, paths, log)
    _state(paths).delete_machine(machine.id)


def remove(
    machine: Machine,
    log: Callable[[str], None],
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[Machine, RuntimePaths], AgentClient] = AgentClient,
) -> None:
    """Remove a computer that never finished joining (a worker job).

    The computer is asked to forget home first, while home still holds its token. If it doesn't
    answer, it keeps trusting home until the installer is run on it again, which replaces that.
    """
    if machine.state != "joining":
        raise SetupFailed(f"{machine.name} can only be removed while it is still being added.")
    try:
        client(machine, paths).forget_home()
    except MachineUnreachable as exc:
        log(f"{machine.name} didn't answer ({exc.detail}). It will forget Mu3Lab when you run the command on it again.")
    undo(machine, paths, log)
    log(f"{machine.name} was removed.")
