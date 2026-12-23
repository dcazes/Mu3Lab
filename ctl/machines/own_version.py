"""A machine's own version of the core, kept while another machine is home (docs/multi-machine-plan.md, 16.16).

Two machines that are rarely on together each serve Mu3Lab from what they have, and are combined when they next
meet (``ctl.machines.sync``). A machine that steps down keeps the whole core it served as if it were a standby
copy of the newer home: its state becomes ``state.incoming/`` with the other machine as its home, and its
databases are dumped where standing in looks for them. So it can take over again exactly as from a copy.

``own-version/`` in that state is what the other machine reads to combine the two: Mu3Lab's database, the vault
and sign-in's people as this machine left them, what both started from (``base/``) when this machine knows it,
and ``about.json``. A home that took over from a copy keeps that start as ``split-base/`` in its own state.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.backup import database_dumps
from ctl.catalog.registry import ROOT, Service, load
from ctl.drives import transfer
from ctl.host.runtime import RuntimePaths
from ctl.machines import core_move, passphrase, people_merge
from ctl.store.control_state import ControlState
from ctl.store.secret_file import write_atomic

Log = Callable[[str], None]
FOLDER, BASE = "own-version", "split-base"
DATABASE, VAULT, PEOPLE, ABOUT = "mu3lab.db", "vault.sqlite3", "people.json", "about.json"
PAIR = "pair.json"  # in a base: the two machines that started from it
VAULT_DUMP = f"{database_dumps.FOLDER}/sqlite/db.sqlite3"  # in the vault's data folder


def service_for(capability: str) -> Service:
    """The core app that provides ``capability`` (the vault, sign-in)."""
    from ctl.catalog.platform_apps import by_capability

    wanted = by_capability(capability).id
    return next(service for service in load().services if service.id == wanted)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_dumps(paths: RuntimePaths, log: Log, *, root: Path = ROOT) -> None:
    """A fresh dump of the vault and of sign-in, in their own folders."""
    for capability in ("password_store", "identity_provider"):
        log(database_dumps.write(service_for(capability), root, log, paths))


def key_mark(state: Path) -> str:
    """Tells whether two machines' secrets have the same key, without telling the key."""
    return hashlib.sha256(b"mu3lab-own-version:" + (state / "secrets.key").read_bytes()).hexdigest()


def read_people(paths: RuntimePaths, *, root: Path = ROOT) -> dict[str, Any]:
    output = database_dumps.run_sql(
        service_for("identity_provider"), root, people_merge.QUERY, lambda _line: None, paths
    )
    try:
        document = json.JSONDecoder().raw_decode(output[output.index("{") :])[0]
    except ValueError as exc:
        raise database_dumps.DumpFailed("Sign-in's people couldn't be read.") from exc
    return document


def snapshot(folder: Path, paths: RuntimePaths, log: Log, *, database: Path | None = None, root: Path = ROOT) -> None:
    """Save the three things that are combined into ``folder``: private, and whole or not there.

    The vault is read from its latest dump (``write_dumps``), Mu3Lab's own from ``database`` or its live one.
    """
    partial = folder.with_name(f"{folder.name}.partial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(mode=0o700)
    with (
        closing(sqlite3.connect(f"file:{database or paths.state / DATABASE}?mode=ro", uri=True)) as live,
        closing(sqlite3.connect(partial / DATABASE)) as saved,
    ):
        live.backup(saved)
        # A finished copy is opened from read-only folders, where a write-ahead log can't be.
        saved.execute("PRAGMA journal_mode = DELETE")
    # The dump belongs to the vault's own user, so it is copied out as root and handed over.
    copy = f"cp /in/{shlex.quote(VAULT_DUMP)} /out/{VAULT} && chown {os.getuid()}:{os.getgid()} /out/{VAULT}"
    vault = paths.data / service_for("password_store").id
    transfer.mover([copy], [(vault, "/in", True), (partial, "/out", False)], log, shell=True)
    write_atomic(partial / PEOPLE, json.dumps(read_people(paths, root=root)).encode())
    for name in (DATABASE, VAULT):
        (partial / name).chmod(0o600)
    shutil.rmtree(folder, ignore_errors=True)
    partial.rename(folder)


def about(state: Path) -> dict[str, Any]:
    """``about.json`` of the version waiting in a state folder; empty when there is none."""
    try:
        value = json.loads((state / FOLDER / ABOUT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def waiting(paths: RuntimePaths) -> str:
    """The id of this ordinary machine's own version, when it has one that isn't combined yet; else ""."""
    return str(about(paths.root / core_move.INCOMING).get("id") or "")


# ---------------------------------------------------------------- stepping down


def save(paths: RuntimePaths, log: Log) -> None:
    """While this machine still has its state and its core is stopped: write ``own-version/`` into the state."""
    write_dumps(paths, log)
    state = ControlState(paths.state / DATABASE)
    folder = paths.state / FOLDER
    snapshot(folder, paths, log)
    if (paths.state / BASE).is_dir():
        shutil.copytree(paths.state / BASE, folder / "base")
    moment = _now()
    others = [row for row in state.machines() if row["role"] != "home"]
    told = {
        "id": moment,
        "key": key_mark(paths.state),
        "matched_at": max((str(row.get("standby_copy_at") or "") for row in others), default=""),
    }
    write_atomic(folder / ABOUT, json.dumps(told).encode())


def takeover_hash(paths: RuntimePaths) -> str:
    """The hash that lets this machine stand in, from the passphrase saved in its own state; "" without one."""
    from ctl.machines import standby

    secret = standby.saved_passphrase(paths)
    return passphrase.hash_text(secret) if secret else ""


def become_copy(paths: RuntimePaths, state: Path, home_address: str, generation: int) -> None:
    """Turn the state this machine served from into a standby copy of the newer home, at ``home_address``.

    Its database names that machine as home and this one as a machine that stands in, as home's own copy would.
    """
    from ctl.home import home_board
    from ctl.machines import registry
    from ctl.machines.agent import _PathsWithState

    here = _PathsWithState(paths.root, state)
    database = ControlState(state / DATABASE)
    me = str(database.home_machine()["id"])
    other = next((str(row["id"]) for row in database.machines() if row.get("tailnet_ip") == home_address), "")
    if not other or other == me:
        raise RuntimeError("The newer home isn't one of the machines this one knows.")
    placed = set(database.placements())
    with database._connect() as conn:
        apps = [str(row["service_id"]) for row in conn.execute("SELECT service_id FROM service_installations")]
    core = {service.id for service in core_move.core_services(load().services)}
    database.swap_home_machine(me, other, {}, now=registry.now())
    for app in apps:
        if app not in placed and app not in core:
            database.place_app(app, me, None)  # it ran on home, which was this machine
    database.set_machine(me, can_stand_in=1)
    _names_now(database)
    database.set_home_epoch(other, "stand_in", generation)
    home_board.swap_home(me, other, here)
    # What only a running home has, and what a copy never holds (``core_move.VOLATILE``).
    for pattern in core_move.VOLATILE:
        for path in state.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif not path.name.endswith(("-wal", "-shm")):
                path.unlink(missing_ok=True)
    for name in core_move.databases(state):
        with closing(sqlite3.connect(state / name)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _names_now(database: ControlState) -> None:
    """The names changed hands when the other machine took over: taking over again starts from who has which now."""
    from ctl.machines import home_address

    labels = home_address.seen_labels(home_address._status())
    rows = database.machines()
    domain = next((str(row["dns_name"]).partition(".")[2] for row in rows if "." in str(row.get("dns_name") or "")), "")
    for row in rows:
        label = labels.get(str(row.get("node_id") or ""))
        if label and domain:
            database.set_machine(str(row["id"]), dns_name=f"{label}.{domain}")


# ---------------------------------------------------------------- taking over


def keep_base(paths: RuntimePaths, database: Path, log: Log) -> None:
    """This machine just took over: remember what it started from, so a later sync knows what each side changed.

    From its own version it already has that, or never knew it. Taking over never fails for this: without it,
    combining keeps everything and can't tell what was deleted.
    """
    if (paths.state / FOLDER).is_dir():
        return
    try:
        snapshot(paths.state / BASE, paths, log, database=database)
        with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as copy:
            home = str(copy.execute("SELECT id FROM machines WHERE role = 'home'").fetchone()[0])
        me = str(json.loads((paths.state / "agent.json").read_text(encoding="utf-8"))["machine_id"])
        write_atomic(paths.state / BASE / PAIR, json.dumps(sorted((home, me))).encode())
    except (OSError, sqlite3.Error, RuntimeError, LookupError, ValueError, StopIteration) as exc:
        shutil.rmtree(paths.state / BASE, ignore_errors=True)
        log(f"What this machine started from couldn't be remembered: {exc}")


def is_base_of(folder: Path, first: str, second: str) -> bool:
    """Whether ``folder`` is what exactly these two machines started from: any other start would invent deletions."""
    try:
        return json.loads((folder / PAIR).read_text(encoding="utf-8")) == sorted((first, second))
    except (OSError, ValueError):
        return False


def forget_base(paths: RuntimePaths, home_id: str, machine_id: str) -> None:
    """The machine has a new copy: what the two started from before it says nothing any more."""
    if is_base_of(paths.state / BASE, home_id, machine_id):
        shutil.rmtree(paths.state / BASE, ignore_errors=True)


def in_use(paths: RuntimePaths) -> None:
    """This machine serves from its own version now: it isn't waiting to be combined any more."""
    shutil.rmtree(paths.state / FOLDER, ignore_errors=True)
