"""Backups of apps that run on other machines (docs/multi-machine-plan.md, 15.1).

Home keeps the one Kopia repository. Each other machine that has apps runs a small backup client
(``platform/backup-client``): Kopia connected to home's repository server, with the machine's apps'
data folders mounted read-only, the same before- and after-actions (they call home's backup hooks
through the link) and the same schedule and retention (policies live in the repository, so home sets
them and every machine's client inherits them).

- **Identity.** Kopia ties each server user to one ``user@host`` and refuses another user's writes to
  it (checked against the pinned 0.23.1 image), so machines cannot share ``mu3lab@mu3lab``. Each
  machine backs up as ``mu3lab@machine-<id>`` and the snapshot listing merges the hosts by app
  (``backups.snapshots``): an app that moved still has one history.
- **Connection.** The repository server (a second service of the Kopia app, ``repository-server``)
  listens on home's tailnet address with a self-signed certificate. A client pins the certificate's
  fingerprint and signs in with its machine's own password. It is not sent through the link: Caddy
  would answer with its own certificate, and Kopia cannot add the link's header.
- **Secrets** reach Kopia through private env-files or the start command's environment, never a
  command line or a file the machine keeps (the client's start environment lives in its container).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ctl.backup import backups, media_choice
from ctl.catalog.registry import Service, load
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle.uninstall import backed_up, data_directories
from ctl.machines import LINK_CONTROL_PORT, agent_client, registry
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import redact

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "platform" / "backup-client"
PROJECT = "backup-client"  # home's copy of a machine's client project is ``backup-client-<machine id>``
OVERRIDE = "docker-compose.client.yml"
SERVER_PORT = 51516
SERVICE = "repository-server"  # the Kopia app's service that serves other machines
SCOPE, FINGERPRINT, PASSWORD = "backups", "server_fingerprint", "kopia_password"
HOOKS_ALIAS = "mu3lab-hooks"  # the link answers it on the machine's backend network (ctl/machines/link.py)
CLIENT_PORT = "http://127.0.0.1:51515"  # a client's own control API, inside its container
CERT, KEY = "cert.pem", "key.pem"
VALID_FOR = timedelta(days=3650)
FRESH = timedelta(minutes=5)  # a client's "uploading" is believed this long
_OBJECT = re.compile(r"^k[0-9a-f]{16,64}$")

Log = Callable[[str], None]
_quiet: Log = lambda _line: None  # noqa: E731


class RemoteBackupError(RuntimeError):
    """A backup step for another machine failed; the message is safe to show."""


def _hook_script() -> Path:
    """The before- and after-action script of the Kopia app: a client uses the same one (it calls home through the link)."""
    from ctl.backup import backup_service

    return ROOT / "apps" / backup_service.service_id() / "backup-hook.sh"


def folder_name(machine: registry.Machine) -> str:
    """The runtime project folder of a machine's backup client on home."""
    return f"{PROJECT}-{machine.id}"


def identity_host(machine_id: str) -> str:
    """The Kopia host a machine's backups are made under."""
    return f"{backups.MACHINE_HOST}{machine_id}"


def user_name(machine_id: str) -> str:
    """The Kopia server user of a machine: ``mu3lab@machine-<id>``."""
    return f"{backups.HOST}@{identity_host(machine_id)}"


def client_key(machine_id: str) -> tuple[str, str]:
    """Where Mu3Lab's records of one machine's client are kept (``records`` scope and name)."""
    return "backup", f"client:{machine_id}"


def others(paths: RuntimePaths) -> list[registry.Machine]:
    try:
        return [machine for machine in registry.all_machines(paths) if not machine.is_home]
    except LookupError:
        return []


# ---------------------------------------------------------------- the repository server's certificate


def server_folder(paths: RuntimePaths) -> Path:
    return paths.state / "kopia-repository-server"


def fingerprint_of(certificate: bytes) -> str:
    """What a client pins: the SHA-256 of the certificate, lowercase hex (Kopia's own form)."""
    return x509.load_pem_x509_certificate(certificate).fingerprint(hashes.SHA256()).hex()


def ensure_certificate(paths: RuntimePaths) -> str:
    """Make the repository server's self-signed certificate once; returns its fingerprint (also kept in the store)."""
    folder = server_folder(paths)
    cert, key = folder / CERT, folder / KEY
    store = SecretStore(paths)
    if cert.is_file() and key.is_file():
        found = fingerprint_of(cert.read_bytes())
        if store.get(SCOPE, FINGERPRINT) != found:
            store.put(SCOPE, FINGERPRINT, found)
        return found
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mu3lab-backups")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + VALID_FOR)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    write_atomic(
        key,
        private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
    )
    key.chmod(0o600)
    write_atomic(cert, pem)
    cert.chmod(0o644)
    store.put(SCOPE, FINGERPRINT, fingerprint_of(pem))
    return fingerprint_of(pem)


def server_address(paths: RuntimePaths) -> str:
    """The address the repository server listens on: home's private network address ("" while unknown)."""
    try:
        return registry.home(paths).tailnet_ip
    except LookupError:
        return ""


def server_env(paths: RuntimePaths) -> dict[str, str]:
    """What Compose needs to run the repository server beside Kopia: nothing while home is the only machine.

    ``COMPOSE_PROFILES`` is how Compose is told to include the service on every start and stop, so
    stopping the Kopia app stops it too.
    """
    address = server_address(paths)
    if not others(paths) or not address or not (server_folder(paths) / CERT).is_file():
        return {}
    return {"COMPOSE_PROFILES": "machines", "MU3LAB_BACKUP_SERVER_ADDRESS": address}


# ---------------------------------------------------------------- one Kopia user per machine


def password(machine_id: str, paths: RuntimePaths, *, create: bool = True) -> str:
    """A machine's password for the repository server (SecretStore ``machine:<id>`` / ``kopia_password``)."""
    store, scope = SecretStore(paths), f"machine:{machine_id}"
    value = store.get(scope, PASSWORD)
    if isinstance(value, str) and value:
        return value
    if not create:
        return ""
    value = secrets.token_urlsafe(32)
    store.put(scope, PASSWORD, value)
    return value


# Kopia takes a user's password only as a flag. The script reads it from the private environment, so
# no argument of ours holds it; it is in Kopia's own argument list inside the throwaway container.
_USER_SCRIPT = 'exec kopia server users "$1" "$2" --user-password="$MU3LAB_USER_PASSWORD"'


def user_command(action: str, machine_id: str) -> list[str]:
    """The arguments of one Kopia command that adds or changes (``add``, ``set``) or deletes a machine's user."""
    if action not in {"add", "set", "delete"}:
        raise ValueError(action)
    return [action, user_name(machine_id)]


def _kopia_user(action: str, machine_id: str, log: Log, paths: RuntimePaths, secret: str = "") -> tuple[int, str]:
    backups.ensure_repository(log, paths)
    if action == "delete":
        return backups._kopia(["server", "users", *user_command(action, machine_id)], log, paths=paths, timeout=300)
    return backups._kopia(
        user_command(action, machine_id),
        log,
        paths=paths,
        timeout=300,
        env={"MU3LAB_USER_PASSWORD": secret},
        shell=_USER_SCRIPT,
    )


def add_machine_user(machine: registry.Machine, log: Log = _quiet, paths: RuntimePaths | None = None) -> None:
    """Give a machine its own Kopia user (made again with the stored password when it already exists)."""
    paths = paths or RuntimePaths()
    secret = password(machine.id, paths)
    rc, output = _kopia_user("add", machine.id, log, paths, secret)
    if rc and "already exists" in output:
        rc, output = _kopia_user("set", machine.id, log, paths, secret)
    if rc:
        raise RemoteBackupError(f"{machine.name} could not be given a backup sign-in: {redact(output)[-300:]}")
    refresh_server(log, paths)


def remove_machine_user(machine_id: str, log: Log = _quiet, paths: RuntimePaths | None = None) -> None:
    """Take a machine's Kopia user away (Part A2 calls this when a machine is removed or forgotten).

    Its backups stay in the repository: only the right to write there ends. A user that was never made is fine.
    """
    paths = paths or RuntimePaths()
    if backups.repository_present(paths):
        rc, output = _kopia_user("delete", machine_id, log, paths)
        if rc and "not found" not in output:
            raise RemoteBackupError(f"A machine's backup sign-in could not be removed: {redact(output)[-300:]}")
        refresh_server(log, paths)
    SecretStore(paths).delete(f"machine:{machine_id}", PASSWORD)
    done = records.get("backup", "remote-users", paths)
    if machine_id in done:
        records.put("backup", "remote-users", {key: value for key, value in done.items() if key != machine_id}, paths)


def _service_container(service: str, log: Log) -> str:
    from ctl.backup import backup_service

    rc, output = actions.docker_cmd(
        [
            "docker",
            "ps",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project=mu3lab-{backup_service.service_id()}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        log,
        timeout=30,
    )
    ids = output.split() if rc == 0 else []
    return ids[0] if ids else ""


def refresh_server(log: Log, paths: RuntimePaths) -> None:
    """Tell the running repository server to read its users again (it would take 10 minutes otherwise)."""
    container = _service_container(SERVICE, log)
    address = server_address(paths)
    if not container or not address:
        return
    fingerprint = SecretStore(paths).get(SCOPE, FINGERPRINT)
    rc, output = actions.docker_cmd(
        [
            "docker",
            "exec",
            container,
            "kopia",
            "server",
            "refresh",
            f"--address=https://{address}:{SERVER_PORT}",
            f"--server-cert-fingerprint={fingerprint}",
        ],
        log,
        timeout=60,
    )
    if rc:
        log(f"The backup server did not read its users again yet: {redact(output)[-200:]}")


def ensure_server(log: Log, paths: RuntimePaths) -> bool:
    """Make sure the repository server runs with home's current address; True when it had to be started."""
    from ctl.backup import backup_service
    from ctl.lifecycle import compose_settings

    env = server_env(paths)
    state = records.get("backup", "remote-server", paths)
    if not env or (state.get("address") == env["MU3LAB_BACKUP_SERVER_ADDRESS"] and _service_container(SERVICE, log)):
        return False
    service = load().get(backup_service.service_id())
    project = backup_service.project(paths)
    _env, extra = compose_settings.settings(service, project, paths)
    rc, output = actions.compose_up(project, log, env=env | _env, extra_files=extra, services=[SERVICE], timeout=300)
    if rc:
        raise RemoteBackupError(f"The backup server for other machines did not start: {redact(output)[-300:]}")
    records.put("backup", "remote-server", {"address": env["MU3LAB_BACKUP_SERVER_ADDRESS"]}, paths)
    return True


def ensure_users(log: Log, paths: RuntimePaths) -> None:
    """Add a Kopia user for every machine that has none yet."""
    done = records.get("backup", "remote-users", paths)
    for machine in others(paths):
        if machine.id in done:
            continue
        add_machine_user(machine, log, paths)
        done = {**done, machine.id: True}
        records.put("backup", "remote-users", done, paths)


# ---------------------------------------------------------------- a machine's backup client


@dataclass(frozen=True)
class ClientPlan:
    """What one machine's backup client is made from: its files, and the private environment of its start."""

    override: str
    files: dict[str, str]
    env: dict[str, str]  # holds secrets: passed to Compose, never written

    @property
    def runs(self) -> bool:
        return bool(yaml.safe_load(self.override)["services"]["kopia"].get("volumes"))


def render_client(
    machine: registry.Machine,
    home_address: str,
    fingerprint: str,
    sources: dict[str, list[tuple[str, Path]]],
    *,
    secret: str,
    hook_token: str,
) -> ClientPlan:
    """The client of one machine, from data.

    ``sources`` is each source (an app, or ``media``) and its folders (name, path on that machine); each
    is mounted read-only as ``/data/<source>/<name>``, the path home's own backups use. Nothing here
    is a secret except ``env``, which the start command carries.
    """
    mounts = sorted(f"{path}:/data/{source}/{name}:ro" for source, folders in sources.items() for name, path in folders)
    override = {
        "services": {
            "kopia": {
                "environment": {
                    "MU3LAB_BACKUP_SERVER": f"https://{home_address}:{SERVER_PORT}",
                    "MU3LAB_BACKUP_FINGERPRINT": fingerprint,
                    "MU3LAB_BACKUP_HOST": identity_host(machine.id),
                    "MU3LAB_BACKUP_HOOK_URL": f"http://{HOOKS_ALIAS}:{LINK_CONTROL_PORT}",
                },
                "volumes": mounts,
            }
        }
    }
    return ClientPlan(
        override="# Written by Mu3Lab (ctl/backup/remote.py); changes are replaced.\n"
        + yaml.safe_dump(override, sort_keys=True),
        files={"docker-compose.yml": (SOURCE / "docker-compose.yml").read_text(encoding="utf-8")},
        env={"KOPIA_PASSWORD": secret, "MU3LAB_BACKUP_HOOK_TOKEN": hook_token},
    )


def _apps_on(machine: registry.Machine, root: Path, paths: RuntimePaths) -> list[Service]:
    """The installed, backed-up apps placed on a machine (their projects are on home)."""
    state = ControlState.runtime(paths)
    placed = {app for app, machine_id in (state.placements() if state else {}).items() if machine_id == machine.id}
    return [
        service
        for service in load().services
        if service.id in placed
        and service.manifest.backup.include
        and (paths.projects / service.id / "docker-compose.yml").is_file()
    ]


def _listing(machine: registry.Machine, paths: RuntimePaths, log: Log) -> set[str]:
    """The folders that exist in the machine's data folder (asked of its disk, as root)."""
    from ctl.drives import transfer

    output = transfer.mover(
        ["ls -1A /data 2>/dev/null; true"],
        [(paths.data, "/data", True)],
        log,
        shell=True,
        context=transfer.context_of(machine),
    )
    return {line.strip() for line in output.splitlines() if line.strip()}


def _sources(machine: registry.Machine, root: Path, paths: RuntimePaths, log: Log) -> dict[str, list[tuple[str, Path]]]:
    """Each source on a machine and its folders that exist there: its apps' data, and the libraries recorded on it."""
    from ctl.drives import libraries

    present = _listing(machine, paths, log)
    found: dict[str, list[tuple[str, Path]]] = {}
    for service in _apps_on(machine, root, paths):
        folders = [
            (folder.name, folder)
            for folder in backed_up(service, data_directories(service, root, paths=paths))
            if folder.name in present
        ]
        if folders:
            found[service.id] = folders
    places, skipped = libraries.locations(paths), media_choice.left_out(paths)
    # ``current``: a library on that machine's main drive keeps the default folder, and its record no path.
    held = [
        (path.name, path)
        for library in libraries.catalog(paths)
        if library.id.startswith("media-")
        and library.id in places
        and libraries.record_machine(places[library.id], paths) == machine.id
        and (path := libraries.current(library, paths)).name
        and library.id.removeprefix("media-") not in skipped
    ]
    if held:
        found[backups.MEDIA_SOURCE] = held
    return found


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _client_container(machine: registry.Machine, log: Log) -> str:
    rc, output = actions.docker_cmd(
        ["docker", "ps", "--quiet", "--filter", "label=com.docker.compose.project=mu3lab-backup-client"],
        log,
        timeout=60,
        context=machine.context,
    )
    ids = output.split() if rc == 0 else []
    return ids[0] if ids else ""


def _write(folder: Path, files: dict[str, str]) -> None:
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    for name, text in files.items():
        target = folder / name
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            write_atomic(target, text.encode())
            target.chmod(0o644)  # no secrets in these files


def deploy_client(
    machine: registry.Machine,
    sources: dict[str, list[tuple[str, Path]]],
    log: Log,
    paths: RuntimePaths,
    *,
    client: agent_client.AgentClient | None = None,
) -> None:
    """Send a machine its client project and (re)start it; with nothing to back up there, take it down."""
    from ctl.backup import backup_service

    plan = render_client(
        machine,
        server_address(paths),
        SecretStore(paths).get(SCOPE, FINGERPRINT) or "",
        sources,
        secret=password(machine.id, paths),
        hook_token=backup_service.hook_token(paths),
    )
    folder = paths.projects / folder_name(machine)
    _write(
        folder, {**plan.files, OVERRIDE: plan.override, "backup-hook.sh": _hook_script().read_text(encoding="utf-8")}
    )
    (folder / "backup-hook.sh").chmod(0o755)
    try:
        agent_client.sync_folder(machine, folder.name, paths, client=client)
    except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
        raise RemoteBackupError(str(exc)) from exc
    if not plan.runs:
        rc, output = actions.compose_down(folder, log, env={"KOPIA_PASSWORD": "-", "MU3LAB_BACKUP_HOOK_TOKEN": "-"})
    else:
        rc, output = actions.compose_up(
            folder, log, timeout=600, env=plan.env, extra_files=[folder / OVERRIDE], recreate=True
        )
    if rc:
        raise RemoteBackupError(f"{machine.name}'s backups could not be started: {redact(output)[-300:]}")


def client_status(machine: registry.Machine, container: str, log: Log) -> dict[str, dict[str, Any]] | None:
    """Each source a machine's client knows (by name: its app, or ``media``) with its status; None when it can't be asked.

    The client's own control login is in its environment, so the call is made inside the container.
    """
    script = (
        'curl -s --max-time 10 -u "$KOPIA_SERVER_CONTROL_USER:$KOPIA_SERVER_CONTROL_PASSWORD" '
        f"{CLIENT_PORT}/api/v1/control/sources"
    )
    rc, output = actions.docker_cmd(
        ["docker", "exec", container, "sh", "-c", script], log, timeout=60, context=machine.context
    )
    listing = backups._json(output, dict) if rc == 0 else None
    if listing is None:
        return None
    return {
        str((item.get("source") or {}).get("path")).removeprefix("/data/"): item
        for item in listing.get("sources") or []
        if str((item.get("source") or {}).get("path") or "").startswith("/data/")
    }


def refresh_client(machine: registry.Machine, container: str, log: Log) -> None:
    """Ask a machine's client to read the repository's policies and sources again."""
    script = (
        'curl -s --max-time 10 -X POST -u "$KOPIA_SERVER_CONTROL_USER:$KOPIA_SERVER_CONTROL_PASSWORD" '
        f"{CLIENT_PORT}/api/v1/control/refresh"
    )
    actions.docker_cmd(["docker", "exec", container, "sh", "-c", script], log, timeout=60, context=machine.context)


def trigger(machine: registry.Machine, source: str, log: Log = _quiet) -> None:
    """Back a source up now on its machine's client, as a scheduled run would. Raises OSError."""
    container = _client_container(machine, log)
    if not container:
        raise OSError(f"the backup service on {machine.name} is not running")
    query = f"userName={backups.HOST}&host={identity_host(machine.id)}&path=/data/{source}"
    script = (
        'curl -s --max-time 10 -X POST -u "$KOPIA_SERVER_CONTROL_USER:$KOPIA_SERVER_CONTROL_PASSWORD" '
        f'"{CLIENT_PORT}/api/v1/control/trigger-snapshot?{query}"'
    )
    for attempt in range(2):
        rc, output = actions.docker_cmd(
            ["docker", "exec", container, "sh", "-c", script], log, timeout=60, context=machine.context
        )
        if rc:
            raise OSError(f"{machine.name} did not answer: {redact(output)[-200:]}")
        if _started(output):
            return
        if attempt == 0:
            # A client started a moment ago (the app just arrived) reads its sources only every 10 minutes.
            refresh_client(machine, container, log)
    raise OSError(f"The backup service on {machine.name} doesn't know {source} yet. Try again in a minute.")


def _started(output: str) -> bool:
    """Whether Kopia's answer to trigger-snapshot says the snapshot started (curl exits 0 on a 404 too)."""
    try:
        sources = json.loads(output[output.find("{") :]).get("sources") or {}
    except (ValueError, AttributeError):
        return False
    return any(isinstance(item, dict) and item.get("success") for item in sources.values())


def reconcile(
    root: Path,
    log: Log,
    paths: RuntimePaths,
    *,
    home_container: str,
    apply_policy: Callable[[str, str, list[str]], None],
    policy: Callable[[str, dict[str, Any] | None], list[str]],
) -> dict[str, dict[str, dict[str, Any]] | None]:
    """Keep the repository server, each machine's Kopia user and its backup client in step; about once a minute.

    Returns each machine's client status (None: it couldn't be asked). ``apply_policy(host, source, wanted)``
    sets a source's policy on home's Kopia and ``policy(source, status)`` says what it should be: the
    home service's own helpers, passed in so every machine gets the same actions, schedule and ignores.
    """
    machines = others(paths)
    if not machines or not backups.repository_present(paths) or not server_address(paths):
        return {}
    fingerprint = ensure_certificate(paths)
    if ensure_server(log, paths) or any(
        machine.id not in records.get("backup", "remote-users", paths) for machine in machines
    ):
        ensure_users(log, paths)
    seen: dict[str, dict[str, dict[str, Any]] | None] = {}
    for machine in machines:
        if machine.state != "on":
            continue  # asleep, joining or away: nothing can be asked or sent
        try:
            seen[machine.id] = _client(machine, fingerprint, root, log, paths, home_container, apply_policy, policy)
        except (RemoteBackupError, agent_client.MachineUnreachable, OSError) as exc:
            log(f"{machine.name}'s backups were not brought up to date: {exc}")
            seen[machine.id] = None
    return seen


def _client(
    machine: registry.Machine,
    fingerprint: str,
    root: Path,
    log: Log,
    paths: RuntimePaths,
    home_container: str,
    apply_policy: Callable[[str, str, list[str]], None],
    policy: Callable[[str, dict[str, Any] | None], list[str]],
) -> dict[str, dict[str, Any]] | None:
    from ctl.backup import backup_service

    key = client_key(machine.id)
    record = records.get(*key, paths)
    apps = sorted(service.id for service in _apps_on(machine, root, paths))
    skipped = media_choice.left_out(paths)
    held = [library for library in libraries_on(machine, paths) if library.removeprefix("media-") not in skipped]
    digest = _digest(
        apps,
        fingerprint,
        server_address(paths),
        sorted(held),
        hashlib.sha256((password(machine.id, paths) + backup_service.hook_token(paths)).encode()).hexdigest(),
        record.get("stale", ""),
        # So a Mu3Lab update that changes the client's files reaches the machine too.
        (SOURCE / "docker-compose.yml").read_text(encoding="utf-8"),
        _hook_script().read_text(encoding="utf-8"),
    )
    container = _client_container(machine, log)
    sources = record.get("sources") or {}
    # A client sent before libraries on a main drive counted as sources lacks them: send it again.
    lacking = bool(held) and backups.MEDIA_SOURCE not in sources
    if record.get("digest") != digest or (sources and not container) or lacking:
        found = _sources(machine, root, paths, log)
        deploy_client(machine, found, log, paths)
        sources = {source: [name for name, _path in folders] for source, folders in found.items()}
        record = {**record, "digest": digest, "sources": sources, "stale": "", "policies": {}}
        records.put(*key, record, paths)
        container = _client_container(machine, log)
    status = client_status(machine, container, log) if container else None
    if sources and home_container:
        applied = dict(record.get("policies") or {})
        changed = False
        for source in sources:
            wanted = policy(source, (status or {}).get(source))
            if applied.get(source) != wanted:
                apply_policy(identity_host(machine.id), source, wanted)
                applied[source], changed = wanted, True
        if changed:
            refresh_server(log, paths)
            if container:
                refresh_client(machine, container, log)
        record = {**record, "policies": applied}
    uploading = any(item.get("status") == "UPLOADING" for item in (status or {}).values())
    records.put(
        *key, {**record, "uploading": uploading, "checked_at": datetime.now(UTC).isoformat(timespec="seconds")}, paths
    )
    for source, item in (status or {}).items():
        finished = str((item.get("lastSnapshot") or {}).get("endTime") or "")
        if finished and source in sources:
            backups.record_backup(source, finished, paths)
    return status


def libraries_on(machine: registry.Machine, paths: RuntimePaths) -> list[str]:
    """The media libraries recorded as living on a machine (so a move of one changes its client)."""
    from ctl.drives import libraries

    return [
        library_id
        for library_id, record in libraries.locations(paths).items()
        if library_id.startswith("media-") and libraries.record_machine(record, paths) == machine.id
    ]


def mark_stale(machine_id: str, paths: RuntimePaths) -> None:
    """The folders on a machine changed under its client (a restore swapped them): start it again at the next pass.

    A bind mount follows the folder, not its name, so the client has to be recreated to see the new one.
    """
    key = client_key(machine_id)
    records.put(*key, {**records.get(*key, paths), "stale": datetime.now(UTC).isoformat()}, paths)


def client_state(machine_id: str, paths: RuntimePaths, *, now: datetime | None = None) -> tuple[bool, bool]:
    """``(answered, uploading)``: whether the machine's client answered a moment ago, and whether it was uploading."""
    record = records.get(*client_key(machine_id), paths)
    try:
        answered = (now or datetime.now(UTC)) - datetime.fromisoformat(str(record.get("checked_at"))) < FRESH
    except (TypeError, ValueError):
        return False, False
    return answered, answered and bool(record.get("uploading"))


def backing_up(machine_id: str, paths: RuntimePaths, *, now: datetime | None = None) -> bool:
    """Whether a backup is running on a machine: its client uploads, or an app there is held for its backup."""
    from ctl.backup import backup_service

    return client_state(machine_id, paths, now=now)[1] or backup_service.holding_on(machine_id, paths)


def folders_of(app_id: str, machine_id: str, paths: RuntimePaths) -> list[str]:
    """The data folders a machine's client mounts for an app (what the before-action may back up there)."""
    return list((records.get(*client_key(machine_id), paths).get("sources") or {}).get(app_id) or [])


# ---------------------------------------------------------------- restoring onto a machine


def _one_off(
    machine: registry.Machine,
    script: str,
    args: list[str],
    mounts: list[tuple[str, str]],
    log: Log,
    paths: RuntimePaths,
) -> tuple[int, str]:
    """Run ``script`` once in a Kopia container in the machine's Docker, signed in to the repository server as the machine.

    The script runs once the repository is connected, with ``args`` as ``$@``. ``mounts`` are
    ``(folder on the machine, path in the container)`` pairs, the path optionally ending in ``:ro``.
    """
    fingerprint = SecretStore(paths).get(SCOPE, FINGERPRINT)
    secret = password(machine.id, paths, create=False)
    address = server_address(paths)
    if not fingerprint or not secret or not address:
        raise backups.BackupError(f"{machine.name} has no sign-in to the backups yet.")
    connect = (
        'kopia repository connect server --url="$URL" --server-cert-fingerprint="$FINGERPRINT" '
        '--override-username=mu3lab --override-hostname="$HOST" --no-persist-credentials >/dev/null && '
    )
    name = f"mu3lab-kopia-{secrets.token_hex(6)}"
    with tempfile.TemporaryDirectory(prefix="mu3lab-kopia-") as temporary:
        env_file = Path(temporary) / "env"
        write_atomic(env_file, f"KOPIA_PASSWORD={secret}\n".encode())
        command = [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "sh",
            "--name",
            name,
            "--label",
            backups.CONTAINER_LABEL,
            "--env-file",
            str(env_file),
            "-e",
            f"URL=https://{address}:{SERVER_PORT}",
            "-e",
            f"FINGERPRINT={fingerprint}",
            "-e",
            f"HOST={identity_host(machine.id)}",
            "-e",
            "KOPIA_CONFIG_PATH=/tmp/repository.config",
            "-e",
            "KOPIA_CACHE_DIRECTORY=/tmp/cache",
            "-e",
            "KOPIA_LOG_DIR=/tmp/logs",
            "-e",
            "KOPIA_CHECK_FOR_UPDATES=false",
            *(item for source, target in mounts for item in ("-v", f"{source}:{target}")),
            backups.KOPIA_IMAGE,
            "-c",
            connect + script,
            "sh",
            *args,
        ]
        rc, output = actions.docker_cmd(command, log, timeout=6 * 3600, context=machine.context)
        if rc == 124:
            actions.docker_cmd(
                ["docker", "stop", "--time", str(backups.STOP_SECONDS), name], log, timeout=90, context=machine.context
            )
    return rc, output


def restore_folder(
    machine: registry.Machine,
    root_object: str,
    folder: str,
    target: Path,
    log: Log,
    paths: RuntimePaths,
) -> None:
    """Restore one backed-up folder into ``target`` on ``machine`` (an empty folder beside the live one).

    A one-off Kopia in that machine's Docker signs in to the repository server as the machine and
    restores from the snapshot's content id, which works for a snapshot made by any machine.
    """
    if not _OBJECT.fullmatch(root_object) or not backups._NAME.fullmatch(folder):
        raise backups.BackupError("Unknown backup.")
    rc, output = _one_off(
        machine,
        'kopia snapshot restore --no-ignore-permission-errors "$1/$2" /restore',
        [root_object, folder],
        [(str(target), "/restore")],
        log,
        paths,
    )
    if rc:
        raise backups.BackupError(f"{folder} could not be restored on {machine.name}: {redact(output)[-500:]}")


def snapshot(
    machine: registry.Machine,
    service_id: str,
    folders: list[str],
    reason: str,
    log: Log,
    *,
    version: str = "",
    release_id: str = "",
    paths: RuntimePaths,
) -> dict[str, Any]:
    """Back up an app's (stopped) data folders on ``machine``, as ``backups.snapshot`` does on home.

    Only an update makes its own backup this way. It is saved under the machine's own Kopia identity,
    which is where the app's backups from that machine are listed from (``backups.snapshots``).
    """
    if reason not in backups.REASONS or not backups._NAME.fullmatch(service_id) or not folders:
        raise backups.BackupError("unknown backup reason")
    if any(not backups._NAME.fullmatch(name) for name in folders):
        raise backups.BackupError("Unknown backup.")
    tags = [f"app:{service_id}", f"reason:{reason}", f"folders:{'+'.join(folders)}"]
    if version and backups._VERSION.fullmatch(version):
        tags.append(f"version:{version}")
    if release_id and backups._RELEASE_ID.fullmatch(release_id):
        tags.append(f"release:{release_id}")
    rc, output = _one_off(
        machine,
        'kopia snapshot create "$@"',
        [
            f"/data/{service_id}",
            "--json",
            "--fail-fast",
            f"--description=Mu3Lab {reason} backup of {service_id}",
            *(f"--tags={tag}" for tag in tags),
        ],
        [(str(paths.data / name), f"/data/{service_id}/{name}:ro") for name in folders],
        log,
        paths,
    )
    manifest = backups._json(output, dict)
    if rc or not manifest or not manifest.get("id"):
        raise backups.BackupError(f"The backup did not complete on {machine.name}: {redact(output)[-500:]}")
    summary = (manifest.get("rootEntry") or {}).get("summ") or {}
    if int(summary.get("numFailed") or 0):
        raise backups.BackupError(f"The backup skipped {summary['numFailed']} unreadable files, so it is not complete.")
    backups.record_backup(service_id, datetime.now(UTC).isoformat(timespec="seconds"), paths)
    return {"snapshot_id": str(manifest["id"]), "files": int(summary.get("files") or 0)}
