"""The part of making another machine home that runs on that machine (docs/multi-machine-plan.md, 14.6).

Home's key on another machine is restricted to Docker (``ctl/install/join.py`` ``KEY_OPTIONS``), so
anything that must run here as the user (units, Tailscale Serve, the dashboard build, rendering with
this checkout's paths) is a program the machine's own agent starts:

    python -m ctl.machines.become_home prepare
    python -m ctl.machines.become_home start --input FILE
    python -m ctl.machines.become_home abort

Progress goes to ``state/become-home.json``, which the agent hands to home. ``start`` swaps Mu3Lab's
state in: home's copy arrives as ``state.incoming/`` (never over this machine's own ``state/``, which
holds what the agent answers with), and each step below is its own function so the order can be
tested with fakes. ``abort`` puts this machine back as it was; home's data is never touched here.
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl import power
from ctl.catalog.registry import Service
from ctl.host.runtime import RuntimePaths
from ctl.machines import core_move, home_guard, registry
from ctl.machines.home_address import AddressChange
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore

ROOT = Path(__file__).resolve().parents[2]
RECORD = "become-home.json"
UNIT = "mu3lab-become-home"
AGENT_UNIT = "mu3lab-agent.service"
PREVIOUS = "state.joined-previous"  # this machine's own state while home's is in use
# Only while standing in runs: the copy's database as it came, and the names changed in Tailscale. With them an
# undone or interrupted takeover gives back the copy and the names, so it can be tried again. The names stay
# written down until they are really back.
COPY_DATABASE = "standing-in.copy"
RENAMED = "standing-in.names.json"
# What the agent needs, carried into the state that replaces it.
KEEP = ("agent.json", "agent.token", RECORD, RENAMED)
BACKUPS_ON = ("machines", "backups-on")  # records: where Kopia is while it isn't on home (plan 16.6)
SIGN_IN_WAIT = 180  # seconds sign-in gets to publish the vault's sign-in: it has only just started
AGENT_STOP_DELAY = 15  # seconds: the answer to home goes out before the agent stops
OLD_FIELDS = frozenset(
    [
        "node_id",
        "tailnet_ip",
        "dns_name",
        "ssh_user",
        "lan_ip",
        "lan_mac",
        "lan_iface",
        "lan_cidr",
        "facts_json",
        "agent_version",
    ]
)
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_DNS = re.compile(r"[A-Za-z0-9.-]{1,253}")

Log = Callable[[str], None]


class BecomeHomeError(RuntimeError):
    """A step stopped; the message is safe to show."""


# ---------------------------------------------------------------- the record


def read_record(paths: RuntimePaths) -> dict[str, Any]:
    try:
        value = json.loads((paths.state / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _active(unit: str) -> bool:
    try:
        argv = ["systemctl", "--user", "is-active", "--quiet", unit]
        return subprocess.run(argv, capture_output=True, timeout=10, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def starting(paths: RuntimePaths) -> bool:
    """Whether this machine is becoming home right now, or still undoing that.

    The program itself is asked, not only its record: one that was killed left its record "running".
    """
    from ctl.machines import stand_in

    if _active(stand_in.UNIT):
        return True
    record = read_record(paths)
    undone = record.get("action") == "abort" and record.get("state") == "done"
    return record.get("action") in {"start", "abort"} and not undone and _active(UNIT)


def write_record(paths: RuntimePaths, **changes: Any) -> None:
    """Merge into ``state/become-home.json``: ``action``, ``state`` (running, done, failed), ``step``, ``detail``, ``error``."""
    record = read_record(paths) | changes | {"updated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    write_atomic(paths.state / RECORD, json.dumps(record, indent=2).encode())


def launch_argv(action: str, paths: RuntimePaths, input_file: Path | None = None) -> list[str]:
    """How the agent starts one of the three programs: its own user unit, which outlives the agent's request."""
    if action not in {"prepare", "start", "abort"}:
        raise ValueError(action)
    return [
        "systemd-run",
        "--user",
        "--collect",
        f"--unit={UNIT}",
        f"--working-directory={ROOT}",
        f"--setenv=MU3LAB_RUNTIME_ROOT={paths.root}",
        str(ROOT / ".venv" / "bin" / "python"),
        "-m",
        "ctl.machines.become_home",
        action,
        *(["--input", str(input_file)] if input_file else []),
    ]


# ---------------------------------------------------------------- what touches the machine


def _systemctl(*argv: str, log: Log) -> bool:
    return power._systemctl(*argv, log=log)


def _prepare_units(paths: RuntimePaths, log: Log) -> None:
    """Write the dashboard, worker and wake-page units for this checkout, and load them, without starting any."""
    from ctl.install import services

    if error := services.write_service_units(ROOT, log):
        raise BecomeHomeError(f"This machine couldn't be set up to run the dashboard: {error}")
    _systemctl("daemon-reload", log=log)


def _build_dashboard(paths: RuntimePaths, log: Log) -> None:
    from ctl.install import services

    if services._build_check(ROOT)["state"] == "ready":
        log("The dashboard is already built.")
        return
    result = services.fix_dashboard_build({}, {"log_fn": lambda _name: log, "root": ROOT})
    if not result.get("ok"):
        raise BecomeHomeError(f"The dashboard couldn't be built here: {result.get('error', '')}")


def _install_vault_tool(paths: RuntimePaths, log: Log) -> None:
    """The Bitwarden CLI this version pins: an older one can't open accounts a newer Vaultwarden makes."""
    from ctl.host import toolchain

    code, output = toolchain.ensure_bw(ROOT)
    if code:
        raise BecomeHomeError(f"The Bitwarden tool couldn't be installed here: {output[-300:]}")


def _download_images(paths: RuntimePaths, log: Log) -> None:
    """Download the core apps' images, so starting them later waits for nothing."""
    from ctl.catalog.registry import load
    from ctl.engine import core_setup, image_fetch

    wanted: list[str] = []
    for service in core_move.core_services(load().services):
        wanted += core_setup._images(service, ROOT)
    try:
        image_fetch.fetch_images(list(dict.fromkeys(wanted)), paths.runtime / "image-cache", log)
    except image_fetch.FetchError as exc:
        log(f"The fast download isn't available ({exc}). The images are fetched when the apps start.")


def _connect(paths: RuntimePaths, machines: list[registry.Machine], own_id: str, log: Log) -> None:
    """SSH settings, pinned keys and a Docker context for every other machine, and none for this one."""
    from ctl.machines import join

    folder = join.ssh_dir(paths)
    own = f"{registry.CONTEXT_PREFIX}{own_id}"
    join._drop_block(folder / "config", own)
    for machine in machines:
        if machine.is_home:
            continue
        try:
            join.connect(machine, log, paths)
        except join.SetupFailed as exc:
            raise BecomeHomeError(str(exc)) from exc


def _core_here(paths: RuntimePaths) -> list[Service]:
    """The core apps this machine has: one that didn't come along (Kopia, on a move for a while) has no project here."""
    from ctl.catalog.registry import load
    from ctl.manifest.catalog import COMPOSE_FILE

    return [
        service
        for service in core_move.core_services(load().services)
        if service.manifest.tier == "foundation" or (paths.projects / service.id / COMPOSE_FILE).is_file()
    ]


def _render_core(paths: RuntimePaths, log: Log) -> None:
    """Write each core app's project for this machine, from the settings that came with the state."""
    from ctl.catalog.registry import load
    from ctl.engine.project import Facts, render
    from ctl.engine.service_state import tailnet_dns_name

    catalog = load().catalog
    facts = Facts(tailnet_dns_name(), paths, catalog)
    for service in _core_here(paths):
        log(f"Setting up {service.name}.")
        render(catalog.get(service.id), facts, copy_files=False)


def _publish_routes(paths: RuntimePaths, log: Log) -> None:
    """Caddy's routes and every private address (Tailscale Serve), as an install does."""
    from ctl.catalog.registry import load
    from ctl.engine import routes
    from ctl.host import actions

    catalog = load()
    ok, detail = routes.reconcile_core(catalog, ROOT, log)
    if not ok:
        raise BecomeHomeError(f"The private addresses couldn't be opened: {detail}")
    # reconcile_core opens only generated routes; sign-in, the vault and the dashboard have hand-written ones.
    for service in catalog.services:
        if service.manifest.route is None or service.manifest.route.generated:
            continue
        for route in service.route_targets:
            served = actions.tailscale_serve(route.private_https_port, route.proxy_port, log)
            if command := served.get("terminal_command"):
                raise BecomeHomeError(f"Tailscale needs one administrator command on this machine: {command}")
            if not served.get("ok"):
                raise BecomeHomeError(f"{service.name}'s private address couldn't be opened.")
    _relay_here(paths, log)


def _relay_here(paths: RuntimePaths, log: Log) -> None:
    """Containers here reach sign-in at this machine from now on, not at the old home."""
    from ctl.engine.service_state import tailnet_ip
    from ctl.sharing import tailnet_relay

    relayed = tailnet_relay.apply(tailnet_ip(), log, paths)
    if not relayed["ok"]:
        raise BecomeHomeError(f"The apps can't reach sign-in on this machine: {relayed['error']}")


def _release_link(paths: RuntimePaths, log: Log) -> None:
    from ctl.machines import link

    try:
        link.release(log)
    except link.LinkError as exc:
        raise BecomeHomeError(str(exc)) from exc


def _start_apps(paths: RuntimePaths, log: Log) -> None:
    """Sign-in first, then the vault, backups and the rest of the core, each waiting for its health check."""
    from ctl.lifecycle import app_control

    # Caddy came up with its routes; sign-in is what the others need next.
    ordered = sorted(_core_here(paths), key=lambda s: "identity_provider" not in s.manifest.capabilities)
    for service in ordered:
        if "private_proxy" in service.manifest.capabilities:
            continue
        log(f"Starting {service.name}.")
        healthy, detail = app_control.start(service, ROOT, log)
        if not healthy:
            raise BecomeHomeError(f"{service.name} didn't start: {detail}")


def _start_services(paths: RuntimePaths, log: Log) -> None:
    _systemctl("daemon-reload", log=log)
    if not _systemctl("enable", *power.DASHBOARD_UNITS, log=log) or not _systemctl(
        "start", *power.DASHBOARD_UNITS, log=log
    ):
        raise BecomeHomeError("The dashboard couldn't be started on this machine.")
    if not power._wait_until(lambda: power._answers(power.DASHBOARD_HEALTH), 180):
        raise BecomeHomeError("The dashboard started but isn't answering.")


def _refresh_links(paths: RuntimePaths, log: Log) -> None:
    from ctl.host import resource_locks
    from ctl.machines import link, upkeep
    from ctl.sharing.tailnet_relay import RelayError

    try:
        upkeep.send_links(log, paths)
    except (link.LinkError, RelayError, resource_locks.Busy) as exc:
        raise BecomeHomeError(f"The apps on the other machines couldn't be linked: {exc}") from exc


def _verify(paths: RuntimePaths, log: Log) -> None:
    """The dashboard answers, and each core app here passes its health check and its sign-in check."""
    from ctl.backup import backup_service
    from ctl.engine.service_state import tailnet_dns_name
    from ctl.install import tailscale
    from ctl.lifecycle.health import wait_healthy
    from ctl.lifecycle.signin_check import SignInError, verify_sign_in

    if not power._answers(power.DASHBOARD_HEALTH):
        raise BecomeHomeError("The dashboard isn't answering.")
    host = tailnet_dns_name()
    for service in _core_here(paths):
        healthy, detail = wait_healthy(service, timeout=120)
        if not healthy:
            raise BecomeHomeError(f"{service.name} isn't answering: {detail}")
        # The checks above ask this machine itself, so they pass even when nobody else can reach the app.
        port = service.private_https_port
        if port and tailscale._serve_port_check(str(port))["status"] != "ok":
            raise BecomeHomeError(f"{service.name}'s private address isn't open.")
        # Nobody needs the backups' page to use Mu3Lab, and Authentik can take minutes to guard it after a start:
        # that never undoes a new home. Mu3Lab checks every app's sign-in again regularly.
        backups = service.id == backup_service.service_id()
        try:
            verify_sign_in(service.id, host, log, patience=0 if backups else SIGN_IN_WAIT)
        except SignInError as exc:
            if backups:
                log(f"Signing in to {service.name} isn't ready yet: {exc}")
                continue
            raise BecomeHomeError(f"Signing in to {service.name} doesn't work yet: {exc}") from exc


def _stop_agent_later(paths: RuntimePaths, log: Log) -> None:
    """Home runs no agent: stop it in a moment (so this answer gets out), and drop the old home's key from here."""
    from ctl.machines.agent import Agent

    Agent(paths).remove_key()
    subprocess.run(
        ["systemd-run", "--user", "--collect", f"--on-active={AGENT_STOP_DELAY}", *stop_agent_argv()],
        capture_output=True,
        timeout=30,
        check=False,
    )
    log("The agent on this machine stops in a moment: the home machine runs none.")


def stop_agent_argv() -> list[str]:
    return ["systemctl", "--user", "disable", "--now", AGENT_UNIT]


def _alert(machine_id: str, name: str, paths: RuntimePaths) -> None:
    from ctl.alerts import checks

    checks.home_moved(machine_id, name, paths)


def _stop_here(paths: RuntimePaths, log: Log) -> None:
    """Abort: stop the dashboard, the worker and the core apps this machine started, and clear its Tailscale Serve."""
    core_move.stop_core(log, paths)
    (paths.state / core_move.STOPPED).unlink(missing_ok=True)
    subprocess.run(["tailscale", "serve", "reset"], capture_output=True, timeout=60, check=False)
    from ctl.machines import link

    try:
        link.resume(log)
    except link.LinkError as exc:
        log(f"{exc} Home sends it again when it starts.")
    _relay_back(paths, log)


def _relay_back(paths: RuntimePaths, log: Log) -> None:
    """Abort: this machine's relay forwards to the old home again, from the settings that home sent it."""
    from ctl.sharing import tailnet_relay

    try:
        own = json.loads((paths.state / "agent.json").read_text(encoding="utf-8"))["machine_id"]
        tailnet_relay.restore(str(own), log, paths)
    except (OSError, ValueError, KeyError, tailnet_relay.RelayError) as exc:
        log(f"The relay for apps' sign-in wasn't put back ({exc}). Home sends it again when it starts.")


def _undo_address(change: AddressChange, log: Log, credential: RuntimePaths | None = None) -> None:
    from ctl.machines import home_address
    from ctl.sharing import tailscale_share

    home_address.undo_address(
        change, log, rename=lambda device, name: tailscale_share.rename_device(device, name, credential)
    )


def _stand_in_address(paths: RuntimePaths, old: dict[str, Any], log: Log) -> dict[str, str]:
    """Rename the silent home aside and take its name (Tailscale renames a machine that is off), or keep this one's.

    What is renamed is written down first (``RENAMED``), so a takeover that stops later can give the names back.
    """
    from ctl.engine.service_state import tailnet_dns_name, tailnet_node_id
    from ctl.machines import home_address
    from ctl.sharing import tailscale_share

    fields = old["fields"]
    old_machine = replace(
        registry.get(old["id"], paths),
        node_id=str(fields.get("node_id") or ""),
        dns_name=str(fields.get("dns_name") or ""),
    )
    own_name = tailnet_dns_name()
    if home_address.label_of(own_name) == home_address.label_of(old_machine.dns_name):
        # An earlier try took the name and couldn't give it back.
        label = home_address.seen_labels(home_address._status()).get(old_machine.node_id, "")
        aside = f"{label}.{own_name.partition('.')[2]}" if label else ""
        return {"choice": "keep", "old_dns_name": aside, "new_dns_name": own_name}
    own_id = str(json.loads((paths.state / "agent.json").read_text(encoding="utf-8")).get("machine_id") or "")
    me = replace(registry.get(own_id, paths), node_id=tailnet_node_id(), dns_name=own_name)
    if not tailscale_share.can_rename_devices() or not old_machine.node_id:
        log("Mu3Lab may not rename machines in Tailscale, so it serves at this machine's own address.")
        return {"choice": "target", "old_dns_name": old_machine.dns_name, "new_dns_name": own_name}

    def remember(change: AddressChange) -> None:
        if not (paths.state / RENAMED).exists():  # an earlier try's names, still to give back, are the true ones
            write_atomic(paths.state / RENAMED, json.dumps(asdict(change)).encode())

    try:
        change = home_address.move_address(
            old_machine, me, "keep", log, keep_name_for_old=home_address.label_of(own_name), about_to=remember
        )
    except home_address.AddressError as exc:
        log(f"The address couldn't be moved ({exc}); serving at this machine's own address.")
        if exc.change:  # some names changed before it stopped
            try:
                home_address.undo_address(exc.change, log)
            except home_address.AddressError as undo:
                log(f"The machines' names weren't all put back in Tailscale: {undo}")
        # The name Tailscale shows here now: it is what everything else on this machine is set up for.
        now = tailnet_dns_name() or own_name
        return {"choice": "target", "old_dns_name": old_machine.dns_name, "new_dns_name": now}
    return {"choice": "keep", "old_dns_name": change.old_dns_name, "new_dns_name": change.new_dns_name}


def _write_kit(paths: RuntimePaths, own_id: str, stand_in_id: str, log: Log) -> None:
    """This home's way back to being an ordinary machine of the machine that stands in for it (standby.write_kit)."""
    from ctl.machines import standby

    try:
        standby.write_kit(paths, registry.get(own_id, paths), registry.get(stand_in_id, paths))
    except Exception as exc:  # whatever it was, this machine serves already and its agent is stopping
        log(f"Standing in back for this machine needs a fresh copy first: {exc}")


def _load_dumps(paths: RuntimePaths, log: Log) -> None:
    """Each core app's databases from the dumps that came with the copy, before the app starts."""
    from ctl.backup import database_dumps
    from ctl.catalog.registry import load
    from ctl.lifecycle.uninstall import data_directories
    from ctl.machines import own_version

    for service in core_move.core_services(load().services):
        folders = {folder.name: folder for folder in data_directories(service, ROOT, paths=paths) if folder.is_dir()}
        if not folders:
            continue
        try:
            wanted = database_dumps.prepare(service, ROOT, folders, log, paths)
            database_dumps.load(service, ROOT, wanted, log, paths)
        except database_dumps.DumpFailed as exc:
            raise BecomeHomeError(str(exc)) from exc
    own_version.keep_base(paths, paths.state / COPY_DATABASE, log)


@dataclass
class Effects:
    """Everything that reaches outside the state folder, so the order of the steps can be tested with fakes."""

    prepare_units: Callable[[RuntimePaths, Log], None] = _prepare_units
    build_dashboard: Callable[[RuntimePaths, Log], None] = _build_dashboard
    install_vault_tool: Callable[[RuntimePaths, Log], None] = _install_vault_tool
    download_images: Callable[[RuntimePaths, Log], None] = _download_images
    connect: Callable[[RuntimePaths, list[registry.Machine], str, Log], None] = _connect
    render_core: Callable[[RuntimePaths, Log], None] = _render_core
    publish_routes: Callable[[RuntimePaths, Log], None] = _publish_routes
    start_apps: Callable[[RuntimePaths, Log], None] = _start_apps
    start_services: Callable[[RuntimePaths, Log], None] = _start_services
    refresh_links: Callable[[RuntimePaths, Log], None] = _refresh_links
    verify: Callable[[RuntimePaths, Log], None] = _verify
    stop_agent_later: Callable[[RuntimePaths, Log], None] = _stop_agent_later
    alert: Callable[[str, str, RuntimePaths], None] = _alert
    stop_here: Callable[[RuntimePaths, Log], None] = _stop_here
    stand_in_address: Callable[[RuntimePaths, dict[str, Any], Log], dict[str, str]] = _stand_in_address
    undo_address: Callable[[AddressChange, Log], None] = _undo_address
    release_link: Callable[[RuntimePaths, Log], None] = _release_link
    load_dumps: Callable[[RuntimePaths, Log], None] = _load_dumps
    write_kit: Callable[[RuntimePaths, str, str, Log], None] = _write_kit


# ---------------------------------------------------------------- the steps of start


@dataclass
class Run:
    paths: RuntimePaths
    data: dict[str, Any]
    log: Log
    fx: Effects
    own_id: str = ""  # this machine's id in the state it now runs on
    state: ControlState | None = field(default=None, repr=False)


def _valid_address(address: Any) -> bool:
    """The address choice: which one, and the private names the two machines have from now on."""
    return isinstance(address, dict) and (
        address.get("choice", "keep") in {"keep", "target"}
        and all(_DNS.fullmatch(str(address.get(key) or "x")) for key in ("old_dns_name", "new_dns_name"))
    )


def _valid_backup(backup: Any) -> bool:
    """Where the backups go: nothing said (they came along), start new ones, or a copy at a folder here."""
    if not isinstance(backup, dict) or backup.get("choice", "") not in {"", "copy", "new"}:
        return False
    if backup.get("choice") != "copy":
        return True
    path = Path(str(backup.get("path") or ""))
    return path.is_absolute() and ".." not in path.parts and isinstance(backup.get("drive_name", ""), str)


def check_input(data: Any) -> dict[str, Any]:
    """What home sent, checked: it ends up in the database, the secret store and Docker settings."""
    try:
        old = data["old_home"]
        fields = old["fields"]
        stayed = data["stayed"]
        ok = (
            _ID.fullmatch(str(old["id"]))
            and isinstance(fields, dict)
            and set(fields) <= OLD_FIELDS
            and ipaddress.ip_address(str(fields["tailnet_ip"]))
            and isinstance(old["agent_token"], str)
            and isinstance(old["ssh_host_key"], str)
            and isinstance(stayed, list)
            and all(isinstance(app, str) for app in stayed)
            and _valid_address(data.get("address", {}))
            and _valid_backup(data.get("backup", {}))
            and isinstance(data.get("generation", 0), int)
            and not isinstance(data.get("generation", 0), bool)
            and all(
                isinstance(data.get(key, False), bool) for key in ("usual", "old_stands_in", "stand_in", "automatic")
            )
        )
    except (KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        raise BecomeHomeError("Home sent a request this machine can't read.")
    return data


def swap_state(run: Run) -> None:
    """Home's ``state.incoming/`` becomes ``state/``; this machine's own is kept as ``state.joined-previous/``.

    The agent's files go into the copy first, so the agent keeps answering home until the end, and so does what an
    undo needs: from the moment the folders change places, a power cut leaves a state the agent can put right.
    """
    root, state = run.paths.root, run.paths.state
    incoming, previous = root / core_move.INCOMING, root / PREVIOUS
    if not incoming.is_dir():
        raise BecomeHomeError("Home's settings haven't arrived on this machine.")
    if _is_homes(state):
        raise BecomeHomeError("Mu3Lab's settings are in use on this machine already.")
    # Left from when this machine was home before: its agent's old settings. The ones in use now are newer.
    core_move.discard(previous, run.log)
    if run.data.get("stand_in"):
        _restore_copy(incoming)
        _copy_database(incoming)
    for name in KEEP:
        with contextlib.suppress(FileNotFoundError):
            write_atomic(incoming / name, (state / name).read_bytes())
    os.rename(state, previous)
    os.rename(incoming, state)
    state.chmod(0o700)
    run.log("Mu3Lab's settings are in place.")


def _is_homes(state: Path) -> bool:
    """Whether a state folder is a home's: its database names a home. An ordinary machine's can exist, but is empty.

    Read-only, and never through ``ControlState``, which would create one.
    """
    if not (state / "mu3lab.db").is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(f"file:{state / 'mu3lab.db'}?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT 1 FROM machines WHERE role = 'home'").fetchone() is not None
    except sqlite3.Error:
        return (state / "secrets.key").is_file()  # unreadable: only a home has kept secrets


def _copy_database(folder: Path) -> None:
    """Keep the copy's database as it came, as ``COPY_DATABASE`` beside it: whole, or not there."""
    unfinished = folder / f"{COPY_DATABASE}.tmp"
    unfinished.unlink(missing_ok=True)
    with (
        contextlib.closing(sqlite3.connect(folder / "mu3lab.db")) as old,
        contextlib.closing(sqlite3.connect(unfinished)) as new,
    ):
        old.backup(new)
    unfinished.chmod(0o600)
    with unfinished.open("rb") as handle:
        os.fsync(handle.fileno())
    _drop_journal(folder)  # an earlier one's, which SQLite would apply to this one
    os.replace(unfinished, folder / COPY_DATABASE)


def _drop_journal(folder: Path) -> None:
    """What SQLite leaves beside ``COPY_DATABASE`` when it is only read."""
    for ending in ("-wal", "-shm"):
        (folder / f"{COPY_DATABASE}{ending}").unlink(missing_ok=True)


def _restore_copy(folder: Path) -> None:
    """Home's copy as it came, after a takeover that was undone used it. Safe to run again: the database goes last."""
    if (folder / COPY_DATABASE).is_file():
        for name in (*KEEP, home_guard.FILE, "mu3lab.db-wal", "mu3lab.db-shm"):
            (folder / name).unlink(missing_ok=True)
        os.replace(folder / COPY_DATABASE, folder / "mu3lab.db")


def switch_roles(run: Run) -> None:
    """In the copied database: this machine is home, the old home an ordinary machine, and the apps that stayed are its."""
    paths, old = run.paths, run.data["old_home"]
    try:
        own = json.loads((paths.state / "agent.json").read_text(encoding="utf-8"))["machine_id"]
    except (OSError, ValueError, KeyError) as exc:
        raise BecomeHomeError("This machine doesn't know its own name in Mu3Lab.") from exc
    run.own_id = str(own)
    state = ControlState(paths.state / "mu3lab.db")
    run.state = state
    _drop_jobs(paths.state / "mu3lab.db")
    now = registry.now()
    try:
        state.swap_home_machine(old["id"], run.own_id, dict(old["fields"]), now=now)
    except ValueError as exc:
        raise BecomeHomeError(str(exc)) from exc
    address = run.data.get("address") or {}
    if address.get("old_dns_name"):
        state.set_machine(old["id"], dns_name=str(address["old_dns_name"]))
    if address.get("new_dns_name"):
        state.set_machine(run.own_id, dns_name=str(address["new_dns_name"]))
    vault = SecretStore(paths)
    scope = f"machine:{old['id']}"
    vault.put(scope, "agent_token", old["agent_token"])
    vault.put(scope, "ssh_host_key", old["ssh_host_key"])
    if old.get("link_token"):
        vault.put(scope, "link_token", old["link_token"])
    for name in ("agent_token", "ssh_host_key"):
        vault.delete(f"machine:{run.own_id}", name)  # home needs neither for itself
    placed = state.placements()
    for app_id in run.data["stayed"]:
        if app_id not in placed:
            state.place_app(app_id, old["id"], None)
    # Home follows the power (plan 16.6): the generation, the usual home and who stands in for whom.
    generation = int(run.data.get("generation") or 0)
    standing_in = bool(run.data.get("stand_in"))
    if generation:
        state.set_home_epoch(run.own_id, "stand_in" if standing_in else "move", generation)
        home_guard.write(paths.state, generation)
    if run.data.get("usual"):
        state.set_preferred_home(run.own_id)
    stands_in = bool(run.data.get("old_stands_in"))
    if not standing_in:
        # Standing in keeps its mark: home goes back from it, and it stands in again afterwards.
        state.set_machine(run.own_id, can_stand_in=0, standby_copy_at=None, standby_copy_fingerprint=None)
    if stands_in:
        state.set_machine(old["id"], can_stand_in=1)
    if standing_in:
        # The old home is silent: it is off until it comes back, steps down (home_guard) and answers. Its own
        # version is combined with this one then; until then this is when the two last held the same.
        state.set_machine_state(old["id"], "offline", now=now)
        state.set_machine(
            old["id"], standby_copy_at=str(run.data.get("matched_at") or "") or None, standby_copy_fingerprint=None
        )
    elif stands_in:
        # The old home keeps its core, but standing in starts from dumps, which are older: send it a copy soon.
        from ctl.machines import standby

        standby.copy_lost(registry.get(old["id"], paths), paths)
    else:
        # The old home keeps its own state as ``state.previous-home``: the machine's Old copies card lists it.
        registry.note_previous_home(old["id"], paths)
    from ctl.backup import backup_service

    if backup_service.installed(paths):
        records.delete(*BACKUPS_ON, paths)
    elif not records.get(*BACKUPS_ON, paths).get("machine"):
        # Kopia stayed with its repository on the old home: backups wait until that machine is home again.
        records.put(*BACKUPS_ON, {"machine": old["id"]}, paths)
    run.log("This machine is now the home machine.")


def _drop_jobs(database: Path) -> None:
    """Jobs that came with the copied database are the old home's: this machine's worker must not run them again."""
    from ctl.tasks.jobs import JobStore

    store = JobStore(database)
    for job in store.active_jobs():
        detail = "Stopped: another machine became the home while this ran."
        store.transition(str(job["id"]), "cancelled", actor="machine-upkeep", detail=detail)
    with store._connect() as conn:
        conn.execute("DELETE FROM job_processes")


def swap_boards(run: Run) -> None:
    from ctl.home import home_board

    home_board.swap_home(run.data["old_home"]["id"], run.own_id, run.paths)


def apply_backup(run: Run) -> None:
    """Point the backups at the copy the person chose, or at a fresh place for new ones.

    A copy sits in the folder home sent; its marker file (copied with it) names the choice, as
    ``backup_location`` writes it. New backups need nothing more: with no choice saved, the backups
    are in this machine's usual folder, and the backup service creates the repository there when it
    first starts, with the password that came in Mu3Lab's secrets. The old backups stay at the old home.
    """
    from ctl.backup import backup_location

    backup = run.data.get("backup") or {}
    if backup.get("choice") == "new":
        backup_location._clear_pointer(run.paths)
        run.log("Backups start fresh on this machine.")
    elif backup.get("choice") == "copy":
        folder = Path(backup["path"])
        try:
            marker = (folder / backup_location.MARKER).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise BecomeHomeError("The copied backups aren't on this machine's drive.") from exc
        if not marker:
            raise BecomeHomeError("The copied backups aren't on this machine's drive.")
        backup_location._write_pointer(folder, str(backup.get("drive_name") or folder.parent.name), marker, run.paths)
        run.log("The backups are kept on the copy.")


def connect_machines(run: Run) -> None:
    run.fx.connect(run.paths, registry.all_machines(run.paths), run.own_id, run.log)


def stand_in_address(run: Run) -> None:
    """Standing in (plan 16.7): take the home's name when Mu3Lab may rename machines, else serve at this one's own."""
    from ctl.machines import home_address

    if run.data.get("stand_in"):
        run.data["address"] = run.fx.stand_in_address(run.paths, run.data["old_home"], run.log)
        if run.data.get("automatic") and run.data["address"]["choice"] != "keep":
            # Nobody asked and nobody would find it at another address.
            raise BecomeHomeError("Mu3Lab's address couldn't be moved to this machine, so it didn't take over.")
        # The stand-in page opens this one: what it was told before the renames may not have come true.
        write_record(run.paths, address=home_address.dashboard_url(run.data["address"]["new_dns_name"]))


def release_link(run: Run) -> None:
    run.fx.release_link(run.paths, run.log)


def load_dumps(run: Run) -> None:
    """Standing in: the copy holds the core's databases as dumps (the live folders never travel); load them."""
    if run.data.get("stand_in"):
        run.fx.load_dumps(run.paths, run.log)


def render_core(run: Run) -> None:
    run.fx.render_core(run.paths, run.log)


def publish_routes(run: Run) -> None:
    run.fx.publish_routes(run.paths, run.log)


def start_apps(run: Run) -> None:
    run.fx.start_apps(run.paths, run.log)


def start_services(run: Run) -> None:
    run.fx.start_services(run.paths, run.log)


def refresh_links(run: Run) -> None:
    try:
        run.fx.refresh_links(run.paths, run.log)
    except BecomeHomeError as exc:
        if not run.data.get("stand_in"):
            raise
        run.log(f"Not every machine could be linked; the silent home is linked once it is back: {exc}")


def verify(run: Run) -> None:
    run.fx.verify(run.paths, run.log)


def finish(run: Run) -> None:
    for name in (COPY_DATABASE, RENAMED):
        (run.paths.state / name).unlink(missing_ok=True)
    _drop_journal(run.paths.state)
    name = registry.get(run.own_id, run.paths).name
    if run.data.get("stand_in"):
        from ctl.alerts import checks
        from ctl.machines import own_version

        own_version.in_use(run.paths)
        checks.standing_in(run.own_id, name, registry.get(run.data["old_home"]["id"], run.paths).name, run.paths)
    else:
        run.fx.alert(run.own_id, name, run.paths)
    run.fx.stop_agent_later(run.paths, run.log)
    if run.data.get("old_stands_in"):
        # After the old home's key is dropped: the kit lets it in again, as the machine that stands in now.
        run.fx.write_kit(run.paths, run.own_id, run.data["old_home"]["id"], run.log)


# (id, words shown to people, function): the order is the plan's steps 0 to 7.
START_STEPS: tuple[tuple[str, str, Callable[[Run], None]], ...] = (
    ("swap_state", "Putting Mu3Lab's settings in place", swap_state),
    ("stand_in_address", "Taking over Mu3Lab's address", stand_in_address),
    ("switch_roles", "Making this machine the home machine", switch_roles),
    ("swap_boards", "Keeping everyone's Home boards", swap_boards),
    ("apply_backup", "Choosing where the backups go", apply_backup),
    ("connect_machines", "Connecting to the other machines", connect_machines),
    ("render_core", "Setting up sign-in, the vault and backups", render_core),
    ("release_link", "Making room for sign-in and the vault", release_link),
    ("load_dumps", "Loading the copy of sign-in and the vault", load_dumps),
    ("publish_routes", "Opening the private addresses", publish_routes),
    ("start_apps", "Starting sign-in, the vault and backups", start_apps),
    ("start_services", "Starting the dashboard", start_services),
    ("refresh_links", "Linking the apps on the other machines", refresh_links),
    ("verify", "Checking that everything answers", verify),
    ("finish", "Finishing", finish),
)


def _run_steps(
    action: str, steps: Any, run: Run, fail: str = "Something went wrong on this machine. Its log has the details."
) -> None:
    for step_id, label, function in steps:
        write_record(run.paths, action=action, state="running", step=step_id, detail=label, error="")
        run.log(label)
        try:
            function(run)
        except BecomeHomeError as exc:
            write_record(run.paths, state="failed", error=str(exc))
            raise
        except Exception as exc:
            run.log(f"{label} failed: {type(exc).__name__}: {exc}")
            write_record(run.paths, state="failed", error=fail)
            raise
    write_record(run.paths, state="done", step="done", detail="This machine is the home machine now.", error="")


def prepare(paths: RuntimePaths, log: Log, fx: Effects | None = None) -> None:
    """Get this machine ready while Mu3Lab still runs at home: the units (not started), the dashboard, the Bitwarden tool and the images."""
    fx = fx or Effects()
    steps = (
        ("units", "Setting up the dashboard's services", lambda run: run.fx.prepare_units(run.paths, run.log)),
        ("dashboard", "Building the dashboard", lambda run: run.fx.build_dashboard(run.paths, run.log)),
        ("vault_tool", "Installing the Bitwarden tool", lambda run: run.fx.install_vault_tool(run.paths, run.log)),
        ("images", "Downloading the apps", lambda run: run.fx.download_images(run.paths, run.log)),
    )
    _run_steps("prepare", steps, Run(paths, {}, log, fx))


def start(paths: RuntimePaths, data: dict[str, Any], log: Log, fx: Effects | None = None) -> None:
    _run_steps("start", START_STEPS, Run(paths, check_input(data), log, fx or Effects()))


def abort(paths: RuntimePaths, log: Log, fx: Effects | None = None) -> None:
    """Put this machine back as it was before ``start``: stop what it started and give back its own state.

    Safe to run twice, and when ``start`` never got as far as swapping the state.
    """
    fx = fx or Effects()
    run = Run(paths, {}, log, fx)
    stopped = read_record(paths)
    cause = str(stopped.get("error") or stopped.get("cause") or "")  # why: the stand-in page still shows it
    words = "Putting this machine back."
    write_record(paths, action="abort", state="running", step="abort", detail=words, error="", cause=cause)
    names_back(paths, log, fx.undo_address)  # while home's credential is still here
    fx.stop_here(paths, log)
    previous, aside = paths.root / PREVIOUS, paths.root / core_move.INCOMING
    if previous.is_dir() and _is_homes(paths.state):
        # Standing in: home's copy goes back to waiting, so this can be tried again.
        again = (paths.state / COPY_DATABASE).is_file() and not aside.exists()
        if not again:
            aside = paths.root / f"state.failed-home-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
        os.rename(paths.state, aside)
        os.rename(previous, paths.state)
        aside.chmod(0o700)
        with contextlib.suppress(FileNotFoundError):
            os.replace(aside / RENAMED, paths.state / RENAMED)  # not given back yet: the agent keeps trying
        if again:
            _restore_copy(aside)
        log(f"Home's settings were moved aside to {aside.name}.")
    words = "This machine is as it was."
    write_record(paths, action="abort", state="done", step="done", detail=words, error="", cause=cause)
    run.log("This machine is as it was.")


def names_back(paths: RuntimePaths, log: Log, undo: Callable[[AddressChange, Log], None] | None = None) -> None:
    """Give the names an undone takeover changed back, and forget them only once that worked.

    Without ``undo`` the credential is the copy's: this machine is ordinary again and has none of its own.
    """
    from ctl.machines.agent import _PathsWithState
    from ctl.machines.home_address import AddressError, Device, Rename

    file = paths.state / RENAMED
    copy = _PathsWithState(paths.root, paths.root / core_move.INCOMING)
    try:
        saved = json.loads(file.read_text(encoding="utf-8"))
        done = tuple(Rename(Device(**item["device"]), item["new"]) for item in saved["done"])
        original = tuple((str(device), str(label)) for device, label in saved["original"])
        change = AddressChange(**saved | {"done": done, "original": original})
        undo(change, log) if undo else _undo_address(change, log, copy)
    except FileNotFoundError:
        return
    except (OSError, RuntimeError, AddressError) as exc:
        log(f"The machines' names aren't all back in Tailscale yet: {exc}")
        return
    except (ValueError, KeyError, TypeError) as exc:
        log(f"The names to put back couldn't be read: {exc}")
    file.unlink(missing_ok=True)


def interrupted(paths: RuntimePaths) -> bool:
    """Whether standing in was cut off here (a power cut, a kill) and nothing is undoing it."""
    return (paths.state / COPY_DATABASE).is_file() and not starting(paths)


def mend_folders(paths: RuntimePaths) -> None:
    """Finish what a power cut left of swapping the folders: this machine's own state in place, the copy as it came."""
    previous, copy = paths.root / PREVIOUS, paths.root / core_move.INCOMING
    if previous.is_dir() and not paths.state.exists():
        os.rename(previous, paths.state)
    if (copy / COPY_DATABASE).is_file() and not starting(paths):
        if (copy / RENAMED).is_file() and not (paths.state / RENAMED).exists():
            os.replace(copy / RENAMED, paths.state / RENAMED)
        _restore_copy(copy)


# ---------------------------------------------------------------- the command line


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("prepare", "start", "abort"))
    parser.add_argument("--input", type=Path, help="a JSON file from home (start); it is deleted once read")
    args = parser.parse_args(argv)
    paths = RuntimePaths()

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    try:
        if args.action == "start":
            if args.input is None:
                parser.error("start needs --input")
            try:
                data = json.loads(args.input.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            finally:
                args.input.unlink(missing_ok=True)  # it holds tokens
            start(paths, data, log)
        elif args.action == "prepare":
            prepare(paths, log)
        else:
            abort(paths, log)
    except BecomeHomeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
