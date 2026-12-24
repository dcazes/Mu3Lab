"""The standby copy of Mu3Lab's core (docs/multi-machine-plan.md, 16.5).

A machine set up to stand in keeps a copy of the core: Mu3Lab's state and the apps that make a
machine home (Caddy, Authentik, Vaultwarden; Kopia stays with its repository drive and is not part
of it). With the copy, the machine can serve the dashboard, sign-in and the vault while the usual
home is off (16.7), and a planned Move home sends only what changed since.

The copy lands where Move home's first copy does (``core_move.core_items``: home's ``state/`` as
``state.incoming/``, the core apps' folders, volumes and projects in their own places), so the two
share every byte already sent. Databases are never copied as live files while they run: the hot
dumps of the backups (``database_dumps.write``) go with the folders and the live database folders
stay behind; standing in loads the dumps.

Nothing wakes a machine to copy (owner's energy rule). ``tick`` runs often and costs a few reads of
Mu3Lab's own database; only when the chosen interval has passed, or the machine woke since the last
look, does it compute the ``fingerprint`` (a few database reads), and only when that differs from
the last copy's does it queue a copy.
"""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ctl.backup import backup_service, database_dumps
from ctl.catalog.registry import ROOT, Service, load
from ctl.drives import transfer
from ctl.engine import machine_layout
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control, compose_settings
from ctl.machines import agent_client, core_move, drive_list, join, passphrase, placement, registry
from ctl.machines.registry import Machine
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobConflict, JobStore

Log = Callable[[str], None]
INTERVALS = {"15m": 15 * 60, "hourly": 3600, "6h": 6 * 3600, "daily": 24 * 3600, "weekly": 7 * 24 * 3600}
TICK_SECONDS = 15 * 60  # the shortest interval: how often the worker looks
SECRET_SCOPE, SECRET_NAME = "machines", "takeover_passphrase"
KIT = "helper-kit"  # in home's state/: what it needs to step down to an ordinary machine (16.7)
LOOKED = ("machines", "standby-looked")  # records: when the fingerprint was last computed, per machine
PREPARE_WAIT = 30 * 60
POLL_SECONDS = 5.0

# Mu3Lab's tables that change by themselves (status, history, queues): never a reason to copy.
_NOISY_TABLES = frozenset(
    {
        "alert_reads",
        "alerts",
        "app_sizes",
        "audit",
        "batch_requests",
        "call_keys",
        "calls",
        "image_downloads",
        "install_batch_items",
        "install_batches",
        "job_events",
        "job_processes",
        "jobs",
        "machine_joins",
        "machine_wake_requests",
        "mutation_requests",
        "provisioning_steps",
        "schema_version",
        "service_identity_state",
        "service_initializations",
        "sqlite_sequence",
        "status_snapshot",
        "write_confirmations",
        "access_revocations",
    }
)
# Only these columns of these tables count: the rest is a machine's or connection's live state.
_COLUMNS = {
    # Home's address on the home network counts: the stand-in reads it from the copy, to see whether home is off.
    "machines": "id, name, icon, role, power, idle_minutes, wake_for_backups, preferred_home, can_stand_in, "
    "CASE role WHEN 'home' THEN lan_ip END",
    "service_installations": "service_id, state, manifest_version, config_revision",
    "mcp_servers": "server_id, service_id, enabled",
    "provider_connections": "provider_id, label, enabled, config_revision",
    "calendar_connections": "owner_uid, selected_calendar_id",
    "push_subscriptions": "endpoint, person",
}
# Records Mu3Lab writes by itself: what it saw or did, never what a person chose.
NOISY_SCOPES = (
    "status",
    "storage",
    "backup",
    "backup-apps",
    "backup-results",
    "backup-releases",
    "vault",
    "alerts",
    "bootstrap",
    "drives",
    "app-releases",
    "upstream-releases",
    "image-manifests",
    "image-sizes",
    "sign_in_applied",
    "librechat-chat",
    "tool-gateway",
    "machines",
)
_WHERE = {
    "secrets": "expires_at IS NULL",  # short-lived tokens renew by themselves
    "records": "scope NOT IN ({})".format(", ".join(f"'{scope}'" for scope in NOISY_SCOPES)),
}
# Vaultwarden: every item, folder and membership with its change time, and each account's revision
# time (``updated_at``) and security stamp (a new master password). Never devices or logins.
_VAULT_SCRIPT = """
import hashlib, json, sqlite3, sys
db = sqlite3.connect("file:" + sys.argv[1] + "/db.sqlite3?mode=ro", uri=True)
digest = hashlib.sha256()
for query in (
    "SELECT uuid, updated_at, security_stamp, enabled FROM users ORDER BY uuid",
    "SELECT uuid, updated_at, deleted_at FROM ciphers ORDER BY uuid",
    "SELECT uuid, updated_at FROM folders ORDER BY uuid",
    "SELECT uuid, status, atype, access_all FROM users_organizations ORDER BY uuid",
    "SELECT uuid FROM organizations ORDER BY uuid",
):
    for row in db.execute(query):
        digest.update(repr(row).encode())
print(json.dumps({"sha": digest.hexdigest()}))
"""
# Authentik: people (with their password hash), groups and who is in them, apps and their sign-in
# settings, and which second-factor devices exist. Never logins, sessions or "last used" times.
_SIGN_IN_SQL = " UNION ALL ".join(
    f"SELECT '{name}' || md5(coalesce(string_agg(x, '|' ORDER BY x), '')) FROM (SELECT ({columns})::text AS x FROM {name}) t"
    for name, columns in (
        ("authentik_core_user", "id, password, username, email, name, is_active, attributes, path, type"),
        ("authentik_core_user_groups", "authentik_core_user_groups.*"),
        ("authentik_core_group", "authentik_core_group.*"),
        ("authentik_core_application", "authentik_core_application.*"),
        ("authentik_core_provider", "authentik_core_provider.*"),
        ("authentik_stages_authenticator_totp_totpdevice", "id, user_id, confirmed"),
        ("authentik_stages_authenticator_webauthn_webauthndevice", "id, user_id"),
        ("authentik_stages_authenticator_static_staticdevice", "id, user_id"),
    )
)


class StandbyError(RuntimeError):
    """Setting up or refreshing a standby copy failed; the message is safe to show."""


# ================================================================ settings and timing


def _parse(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def should_look(copy_every: str, machine: Machine, looked_at: str | None, now: datetime) -> bool:
    """Whether to compute the fingerprint for ``machine`` now (pure).

    Only while it is on, set up and not home; then when the interval has passed since the last look,
    or the machine woke after it (a change made while it slept waits for exactly this).
    """
    if copy_every not in INTERVALS or not machine.can_stand_in or machine.is_home or machine.state != "on":
        return False
    looked = _parse(looked_at)
    if looked is None:
        return True
    woke = _parse(machine.state_since)
    if woke and woke > looked:
        return True
    return now - looked >= timedelta(seconds=INTERVALS[copy_every])


def due(copy_every: str, machine: Machine, fingerprint_now: str, now: datetime) -> bool:
    """Whether to copy now (pure): something changed and the last copy is at least one interval old."""
    if copy_every not in INTERVALS or not machine.can_stand_in or machine.is_home or machine.state != "on":
        return False
    if fingerprint_now and fingerprint_now == machine.standby_copy_fingerprint:
        return False
    last = _parse(machine.standby_copy_at)
    return last is None or now - last >= timedelta(seconds=INTERVALS[copy_every])


# ================================================================ what changed


def _mu3lab_part(database: Path) -> str:
    digest = hashlib.sha256()
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
            if row[0] not in _NOISY_TABLES
        ]
        for table in tables:
            columns = _COLUMNS.get(table, "*")
            where = f" WHERE {_WHERE[table]}" if table in _WHERE else ""
            digest.update(table.encode())
            for row in sorted(repr(row) for row in connection.execute(f'SELECT {columns} FROM "{table}"{where}')):
                digest.update(row.encode())
    finally:
        connection.close()
    return digest.hexdigest()


def _vault_part(service: Service, paths: RuntimePaths, log: Log) -> str:
    answer = database_dumps.helper_answer(paths.data / service.id, _VAULT_SCRIPT, "/folder", log=log)
    return str(answer.get("sha") or "")


def _sign_in_part(service: Service, root: Path, paths: RuntimePaths, log: Log) -> str:
    databases = database_dumps.databases(service, root, paths)
    if not databases:
        return ""
    project = app_control.project(service, root)
    env, extra = compose_settings.settings(service, project, paths)
    command = 'exec psql -X -tA --username="${POSTGRES_USER:-postgres}" --dbname="${POSTGRES_DB:-postgres}" -c "$0"'
    argv = actions.compose_argv(project, extra, "exec", "-T", databases[0].service, "sh", "-c", command, _SIGN_IN_SQL)
    rc, output = actions.docker_cmd(argv, lambda _line: None, timeout=60, env=env)
    if rc:
        log(f"{service.name}'s sign-in records could not be read: {output.strip()[-200:]}")
        return ""
    return hashlib.sha256(output.strip().encode()).hexdigest()


def fingerprint(paths: RuntimePaths = RuntimePaths(), *, root: Path = ROOT, log: Log = lambda _line: None) -> str:
    """A hash of what a stand-in would lose if it were stale: never of logins, status or history.

    A part that can't be read counts as changed (a time-stamped value), so a copy still runs at the
    chosen interval rather than never.
    """
    from ctl.catalog.platform_apps import by_capability

    services = {service.id: service for service in load().services}
    parts = [_mu3lab_part(paths.state / "mu3lab.db")]
    for capability, read in (
        ("password_store", lambda service: _vault_part(service, paths, log)),
        ("identity_provider", lambda service: _sign_in_part(service, root, paths, log)),
    ):
        try:
            service = services[by_capability(capability).id]
            part = read(service)
        except (KeyError, ValueError, OSError, RuntimeError) as exc:
            log(f"Part of the fingerprint could not be read: {exc}")
            part = ""
        parts.append(part or f"unknown:{datetime.now(UTC).isoformat()}")
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


# ================================================================ the copy


def standby_services(services: Iterable[Service]) -> list[Service]:
    """The core apps a standby copy holds: those that never leave home, except Kopia (it stays with its drive)."""
    kopia = backup_service.service_id()
    return [service for service in core_move.core_services(services) if service.id != kopia]


def items(paths: RuntimePaths, *, root: Path = ROOT, log: Log = lambda _line: None) -> list[core_move.CoreItem]:
    """What a standby copy sends: Move home's core items, with each live database folder left out."""
    layout = machine_layout.gather(paths)
    services = standby_services(load().services)
    found = core_move.core_items(paths, services, layout.installed, root=root, log=log)
    by_id = {service.id: service for service in services}
    result = []
    for item in found:
        service = by_id.get(item.app_id)
        if item.kind == "folder" and service is not None:
            inside = [
                path.split("/", 1)[1]
                for path in database_dumps.ignored(service, root, paths)
                if "/" in path and path.split("/", 1)[0] == Path(item.source).name
            ]
            item = replace(item, exclude=item.exclude + tuple(f"/{folder}/" for folder in inside))
        result.append(item)
    return result


def copy(
    machine: Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    root: Path = ROOT,
    send: Callable[..., None] = core_move.copy_core,
    dump: Callable[[Service, Path, Log, RuntimePaths], str] = database_dumps.write,
    fingerprint_of: Callable[..., str] = fingerprint,
    open_root: Callable[..., None] = core_move.open_root,
    taking_over: Callable[[Machine, RuntimePaths], bool] = lambda m, p: bool(
        agent_client.AgentClient(m, p).health().get("taking_over")
    ),
    combine: Callable[[Machine, RuntimePaths, Log], bool] | None = None,
    prepare: Callable[[Machine, RuntimePaths, Log], None] | None = None,
) -> str:
    """Refresh the machine's standby copy while everything keeps running; returns the fingerprint copied.

    A copy replaces what the machine holds, so its own version, if it has one, is combined first (16.16).

    The fingerprint is read first, so a change made during the copy is seen the next time. After an update of
    Mu3Lab the machine is made ready to serve that version too: its dashboard is otherwise still the old one.
    """
    if machine.state != "on":
        raise StandbyError(f"{machine.name} isn't on, so its copy can't be refreshed now.")
    if machine.is_home:
        raise StandbyError(f"{machine.name} is the home machine, so it keeps no copy of itself.")
    if taking_over(machine, paths):
        raise StandbyError(f"{machine.name} is taking over as home, so its copy is left alone.")
    from ctl.machines import own_version, sync

    combine = combine or sync.combine
    combine(machine, paths, log)
    seen = fingerprint_of(paths, root=root, log=log)
    installed = set(machine_layout.gather(paths).installed)
    for service in standby_services(load().services):
        if service.id in installed:
            try:
                log(dump(service, root, log, paths))
            except database_dumps.DumpFailed as exc:
                raise StandbyError(str(exc)) from exc
    open_root(paths, (registry.home(paths), machine), log)
    send(items(paths, root=root, log=log), machine, log, final=False)
    own_version.forget_base(paths, registry.home(paths).id, machine.id)
    state = _state(paths)
    state.set_machine(
        machine.id,
        standby_copy_at=datetime.now(UTC).isoformat(timespec="seconds"),
        standby_copy_fingerprint=seen,
        standby_copy_generation=int(state.home_epoch()["generation"]),
    )
    log(f"{machine.name}'s copy of the core is up to date.")
    if not is_ready(machine, paths):  # last: a copy without this is still better than none
        (prepare or _prepare)(machine, paths, log)
        _note_ready(machine, paths)
    return seen


def is_ready(machine: Machine, paths: RuntimePaths) -> bool:
    """Whether the machine was made ready (``_prepare``) to serve the Mu3Lab version it runs now (as last reported)."""
    ready = records.get("machines", f"ready:{machine.id}", paths).get("version")
    return not machine.agent_version or ready == machine.agent_version


def _note_ready(machine: Machine, paths: RuntimePaths) -> None:
    records.put("machines", f"ready:{machine.id}", {"version": machine.agent_version}, paths)


def copy_lost(machine: Machine, paths: RuntimePaths) -> None:
    """The machine has no copy any more (a takeover that was undone used it): the next look sends a new one."""
    _state(paths).set_machine(
        machine.id, standby_copy_at=None, standby_copy_fingerprint=None, standby_copy_generation=None
    )
    looked = records.get(*LOOKED, paths)
    at = {key: value for key, value in dict(looked.get("at") or {}).items() if key != machine.id}
    records.put(*LOOKED, looked | {"at": at}, paths)


def _state(paths: RuntimePaths) -> ControlState:
    state = ControlState.runtime(paths)
    if state is None:
        raise StandbyError("Mu3Lab isn't set up on this computer.")
    return state


# ================================================================ the worker's look


def tick(
    paths: RuntimePaths = RuntimePaths(),
    *,
    now: datetime | None = None,
    store: JobStore | None = None,
    fingerprint_of: Callable[..., str] = fingerprint,
    log: Log = lambda _line: None,
    skip: Collection[str] = (),
) -> list[str]:
    """Queue a ``stand-in-copy`` for each set-up machine that is due one; returns their ids.

    ``skip``: machines that can't take one at this moment; the next look asks again.
    Cheap when nothing is due: the settings and machine rows only.
    """
    now = now or datetime.now(UTC)
    state = ControlState.runtime(paths)
    if state is None:
        return []
    from ctl.machines import sync

    copy_every = state.home_settings()["copy_every"]
    try:
        machines = [m for m in registry.all_machines(paths) if m.can_stand_in and not m.is_home and m.id not in skip]
    except LookupError:
        return []
    looked = records.get(*LOOKED, paths)
    at = dict(looked.get("at") or {})
    queued: list[str] = []
    seen: str | None = None
    for machine in machines:
        if not should_look(copy_every, machine, at.get(machine.id), now) or sync.unanswered(machine, paths):
            continue
        if join.machine_job_active(paths):
            break  # a copy would be refused now: look at the next pass, not an interval later
        seen = seen if seen is not None else fingerprint_of(paths, log=log)
        at[machine.id] = now.isoformat(timespec="seconds")
        records.put(*LOOKED, {"at": at, "fingerprint": seen}, paths)
        if not due(copy_every, machine, seen, now) and is_ready(machine, paths):
            continue
        jobs = store or JobStore.runtime(paths)
        if jobs is None:
            break
        try:
            join.queue(jobs, "stand-in-copy", machine.id, "machine-upkeep", f"Copying the core to {machine.name}.")
        except Exception as exc:  # a job already running for the machine: the next look tries again
            log(f"{machine.name}'s copy waits: {exc}")
            continue
        queued.append(machine.id)
    return queued


def send_settings(actor: str, paths: RuntimePaths = RuntimePaths()) -> None:
    """A stand-in decides from its copy's settings whether to take over: refresh it now, not at the next interval."""
    jobs = JobStore.runtime(paths)
    if jobs is None:
        return
    for machine in registry.all_machines(paths):
        if machine.can_stand_in and not machine.is_home and machine.state == "on":
            # A copy already queued or running: the next look sees the change (it is part of the fingerprint).
            with contextlib.suppress(JobConflict):
                join.queue(jobs, "stand-in-copy", machine.id, actor, f"Copying the core to {machine.name}.")


# ================================================================ setting up and switching off


def save_passphrase(text: str, paths: RuntimePaths = RuntimePaths()) -> None:
    """Keep the passphrase (encrypted) so the administrators' vaults get it; raises ValueError when it's too short."""
    if why := passphrase.problem(text):
        raise ValueError(why)
    SecretStore(paths).put(SECRET_SCOPE, SECRET_NAME, {"passphrase": text})


def saved_passphrase(paths: RuntimePaths = RuntimePaths()) -> str:
    value = SecretStore(paths).get(SECRET_SCOPE, SECRET_NAME)
    return str(value.get("passphrase") or "") if isinstance(value, dict) else ""


def write_kit(paths: RuntimePaths, home: Machine, stand_in: Machine) -> None:
    """What this home needs to become an ordinary machine of ``stand_in`` (16.7).

    ``state/helper-kit/`` holds the agent settings and a token; the token is also a secret of this
    home's own machine entry, so the stand-in (whose copy carries the secrets) can reach this agent.
    The home's key is allowed in from the stand-in's address, for Docker only, as on every machine.
    """
    from ctl.install import join as install_join
    from ctl.machines import make_home
    from ctl.machines.agent import _PathsWithState

    folder = paths.state / KIT
    folder.mkdir(mode=0o700, exist_ok=True)
    kit = _PathsWithState(paths.root, folder)
    install_join.write_settings(
        kit, home_tailnet_ip=stand_in.tailnet_ip, home_dns_name=stand_in.dns_name, machine_id=home.id
    )
    # A machine keeps one token for good: a machine that knew it before must still reach it after both changed apart.
    known = paths.state / "agent.token"
    if known.is_file():
        write_atomic(folder / "agent.token", known.read_bytes())
    token = install_join.ensure_token(kit)
    store = SecretStore(paths)
    store.put(f"machine:{home.id}", agent_client.SECRET_NAME, token)
    # The stand-in pins this key when it connects to this machine later (join.connect).
    store.put(f"machine:{home.id}", "ssh_host_key", " ".join(host_key().split()[:2]))
    make_home.authorize_key(paths, stand_in.tailnet_ip)


def host_key() -> str:
    from ctl.machines.agent import HOST_KEY

    try:
        return HOST_KEY.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise StandbyError("This machine's SSH key couldn't be read.") from exc


def _ready_ssh(log: Log) -> None:
    """This home needs an SSH server before another machine can stand in for it: it becomes that one's machine."""
    from ctl.install import join as install_join

    if why := install_join.ready_ssh_server(log):
        raise StandbyError(why)


def remove_kit(paths: RuntimePaths) -> None:
    import shutil

    from ctl.machines import make_home

    shutil.rmtree(paths.state / KIT, ignore_errors=True)
    try:
        make_home.remove_key(paths)
    except OSError:
        pass


def room(machine: Machine, paths: RuntimePaths, log: Log) -> tuple[int, int | None]:
    """(bytes the copy needs, bytes free on the machine's Mu3Lab drive, None when unknown)."""
    needed = sum(transfer.size(item.source, log) or 0 for item in items(paths, log=log) if item.kind != "databases")
    drives = drive_list.of_machine(machine, paths, live=True)
    main = next((drive for drive in drives if drive.id == placement.MAIN), None)
    return needed, main.free_bytes if main else None


def blockers(machine: Machine, paths: RuntimePaths, log: Log) -> list[str]:
    """Why ``machine`` can't be set up to stand in now, as sentences."""
    if machine.is_home:
        return [f"{machine.name} is the home machine."]
    found = list(placement._not_on(machine))
    layout = machine_layout.gather(paths)
    if layout.versions.get(machine.id, "") != layout.versions.get(layout.home.id, ""):
        found.append(f"{machine.name} needs updating first.")
    if found:
        return found
    try:
        needed, free = room(machine, paths, log)
    except agent_client.MachineUnreachable as exc:
        return [str(exc)]
    if free is not None and needed + placement.HEADROOM > free:
        found.append(
            f"{machine.name} has {free / 1e9:.1f} GB free; the copy needs {(needed + placement.HEADROOM) / 1e9:.1f} GB."
        )
    return found


def _prepare(machine: Machine, paths: RuntimePaths, log: Log, sleep: Callable[[float], None] = time.sleep) -> None:
    """The stand-in's units, dashboard and core images (Move home's ``prepare``), followed to the end."""
    client = agent_client.AgentClient(machine, paths)
    before = client.become_home_record().get("updated_at")
    client.become_home("prepare")
    deadline = time.monotonic() + PREPARE_WAIT
    shown = ""
    while time.monotonic() < deadline:
        record = client.become_home_record()
        if record.get("action") == "prepare" and record.get("updated_at") != before:
            if record.get("state") == "done":
                return
            if record.get("state") == "failed":
                raise StandbyError(f"{machine.name} couldn't get ready: {record.get('error') or 'it gave no reason'}")
            if (detail := str(record.get("detail") or "")) and detail != shown:
                shown = detail
                log(f"{machine.name}: {detail}")
        sleep(POLL_SECONDS)
    raise StandbyError(f"{machine.name} didn't get ready in {PREPARE_WAIT // 60} minutes.")


def setup(
    machine: Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    ready_ssh: Callable[[Log], None] = _ready_ssh,
    prepare: Callable[..., None] = _prepare,
    send_hash: Callable[[Machine, str, RuntimePaths], None] = lambda m, h, p: agent_client.AgentClient(
        m, p
    ).set_stand_in(h),
    kit: Callable[[RuntimePaths, Machine, Machine], None] = write_kit,
    refresh: Callable[..., str] = copy,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Set ``machine`` up to stand in: ready it, give it the passphrase's hash, make home's kit, copy."""
    if problems := blockers(machine, paths, log):
        raise StandbyError(" ".join(problems))
    secret = saved_passphrase(paths)
    if not secret:
        raise StandbyError("Choose a takeover passphrase first.")
    state = _state(paths)
    home = registry.home(paths)
    ready_ssh(log)
    log(f"Getting {machine.name} ready to serve Mu3Lab.")
    prepare(machine, paths, log, sleep)
    _note_ready(machine, paths)
    send_hash(machine, passphrase.hash_text(secret), paths)
    kit(paths, home, machine)
    state.set_machine(machine.id, can_stand_in=1)
    if not any(m.preferred_home for m in registry.all_machines(paths)):
        state.set_preferred_home(home.id)
    refresh(registry.get(machine.id, paths), log, paths)


def switch_off(
    machine: Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    send_hash: Callable[[Machine, str, RuntimePaths], None] = lambda m, h, p: agent_client.AgentClient(
        m, p
    ).set_stand_in(h),
) -> None:
    """Stop ``machine`` standing in: its page and passphrase go; the copy stays until Remove deletes old copies."""
    state = _state(paths)
    state.set_machine(machine.id, can_stand_in=0, standby_copy_fingerprint=None)
    try:
        send_hash(machine, "", paths)
    except agent_client.MachineUnreachable as exc:
        # Until then it may still take over, and this home needs its kit to step down.
        log(f"{machine.name} wasn't told. It is told once it answers again: {exc}")
        return
    if not any(m.can_stand_in for m in registry.all_machines(paths)):
        remove_kit(paths)


def status(paths: RuntimePaths = RuntimePaths()) -> list[dict[str, Any]]:
    """Each set-up machine: when its copy is from and whether changes wait for it (as of the last look)."""
    from ctl.machines import sync

    state = ControlState.runtime(paths)
    if state is None:
        return []
    last = str(records.get(*LOOKED, paths).get("fingerprint") or "")
    found = []
    for machine in registry.all_machines(paths):
        if not machine.can_stand_in or machine.is_home:
            continue
        synced = sync.status(machine.id, paths)
        found.append(
            {
                "machine": machine.id,
                "copy_at": machine.standby_copy_at or "",
                "waiting": bool(last) and last != (machine.standby_copy_fingerprint or ""),
                "sync_state": "" if synced.get("answers") and synced["state"] != "done" else synced.get("state", ""),
                "sync_at": synced.get("at", ""),
                "sync_people": synced.get("people") or [],
                "sync_told": synced.get("told") or [],
                "sync_error": synced.get("error", ""),
            }
        )
    return found
