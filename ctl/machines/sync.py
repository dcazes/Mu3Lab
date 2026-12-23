"""Combine another machine's own version of the core with this home's (docs/multi-machine-plan.md, 16.16).

Two machines that are rarely on together each serve Mu3Lab for a while, so each has changes the other lacks.
When they meet, one is home and the other waits with its own version (``own_version``). Before anything is
copied to that machine (a standby copy, or Move home), ``combine`` brings its changes into this home: the vault
item by item (``vault_merge``), people (``people_merge``) and Mu3Lab's settings and apps (``settings_merge``).
The copy that follows then makes both the same.

Nothing is lost to it. Both versions are saved first, in ``state.before-sync-<time>``. Each part is one
transaction, and combining again after a failure changes nothing that was combined already. When only a person
can decide (``vault_merge.choose``), nothing is changed, nothing is copied, and the question is recorded for
the dashboard; the other machine keeps its version, and can still take over from it.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl import power
from ctl.backup import database_dumps
from ctl.catalog.registry import ROOT, load
from ctl.drives import transfer
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_control
from ctl.machines import agent_client, core_move, own_version, people_merge, registry, settings_merge, vault_merge
from ctl.machines.registry import Machine
from ctl.machines.standby import StandbyError
from ctl.store import records
from ctl.store.control_state import ControlState

Log = Callable[[str], None]
SAVED = "state.before-sync-"
KEEP_SAVED = 2
ANSWERS = ("ours", "theirs")
VAULT_FILES = ("attachments", "sends")  # files the vault keeps beside its database
_MERGE = Path(vault_merge.__file__)


class SyncError(StandbyError):
    """The two versions couldn't be combined; the message is safe to show."""


@dataclass
class Effects:
    """What reaches the other machine, the vault and sign-in, so the order can be tested with fakes."""

    version: Callable[[Machine, RuntimePaths], str]
    ready: Callable[[Machine, RuntimePaths, Log], None]
    fetch: Callable[[Machine, Path, RuntimePaths, Log], None]
    save_ours: Callable[[Path, RuntimePaths, Log], None]
    vault: Callable[[Path, bool, dict[str, str], bool, RuntimePaths, Log], dict[str, Any]]
    vault_files: Callable[[Machine, RuntimePaths, Log], None]
    read_people: Callable[[RuntimePaths], dict[str, Any]]
    people: Callable[[str, RuntimePaths, Log], None]
    apps: Callable[[Machine, list[str], list[str], RuntimePaths, Log], None]
    passphrase: Callable[[Machine, RuntimePaths], None]


def _version(machine: Machine, paths: RuntimePaths) -> str:
    return str(agent_client.AgentClient(machine, paths).health().get("own_version") or "")


def _ready(machine: Machine, paths: RuntimePaths, log: Log) -> None:
    core_move.open_root(paths, (registry.home(paths), machine), log)


def _mine(folder: Path) -> str:
    return f"chown -R {os.getuid()}:{os.getgid()} /parent/{shlex.quote(folder.name)}"


def _fetch(machine: Machine, folder: Path, paths: RuntimePaths, log: Log) -> None:
    source = paths.root / core_move.INCOMING / own_version.FOLDER
    transfer.copy(transfer.Endpoint(machine, source), transfer.Endpoint(None, folder), log, final=True)
    transfer.mover([_mine(folder)], [(folder.parent, "/parent", False)], log, shell=True)


def _save_ours(folder: Path, paths: RuntimePaths, log: Log) -> None:
    own_version.write_dumps(paths, log)
    own_version.snapshot(folder, paths, log)


def _vault(
    theirs: Path, has_base: bool, answers: dict[str, str], dry: bool, paths: RuntimePaths, log: Log
) -> dict[str, Any]:
    """Run ``vault_merge`` over the live vault; ``theirs`` holds the other's (and the common start in ``base/``)."""
    service = own_version.service_for("password_store")
    request = {
        "ours": "/folder/db.sqlite3",
        "theirs": f"/other/{own_version.VAULT}",
        "base": f"/other/base/{own_version.VAULT}" if has_base else "",
        "answers": answers,
        "dry": dry,
    }

    def run() -> dict[str, Any]:
        script = _MERGE.read_text(encoding="utf-8")
        # The program's own text would fill the log.
        return database_dumps.helper_answer(
            paths.data / service.id, script, json.dumps(request), log=lambda _line: None, other=theirs
        )

    if dry:
        return run()
    # Stopped for these seconds: the vault must not answer a phone from the middle of it.
    app_control.stop(service, ROOT, log)
    healthy, why = False, ""
    try:
        found = run()
    finally:
        healthy, why = app_control.start(service, ROOT, log)
    if not healthy:
        raise SyncError(f"{service.name} didn't start again: {why}")
    return found


def _vault_files(machine: Machine, paths: RuntimePaths, log: Log) -> None:
    """Bring the other vault's attached files; one that is here already stays."""
    vault = paths.data / own_version.service_for("password_store").id
    for name in VAULT_FILES:
        if not transfer.size(vault / name, log, context=machine.context):
            continue
        folder = paths.root / f"state.sync-{name}"
        core_move.discard(folder, log)
        transfer.copy(transfer.Endpoint(machine, vault / name), transfer.Endpoint(None, folder), log, final=True)
        copy = f"mkdir -p /vault/{name} && cp -an /in/. /vault/{name}/"
        transfer.mover([copy], [(folder, "/in", True), (vault, "/vault", False)], log, shell=True, timeout=3600)
        core_move.discard(folder, log)


def _people(sql: str, paths: RuntimePaths, log: Log) -> None:
    database_dumps.run_sql(own_version.service_for("identity_provider"), ROOT, sql, log, paths)


def _apps(machine: Machine, came: list[str], removed: list[str], paths: RuntimePaths, log: Log) -> None:
    """Let go of the apps removed on the other machine, and serve the ones it set up: they stay where they run."""
    from ctl.engine import routes
    from ctl.lifecycle.uninstall import drop_lost_app

    catalog = load()
    for app in removed:
        drop_lost_app(catalog.get(app), catalog, ROOT, log, paths)
    for app in came:
        # Home keeps every app's project folder, and marks the one on the app's machine as sent from here.
        folder, partial = paths.projects / app, paths.projects / f"{app}.partial"
        core_move.discard(partial, log)
        transfer.copy(transfer.Endpoint(machine, folder), transfer.Endpoint(None, partial), log, final=True)
        transfer.mover([_mine(partial)], [(paths.projects, "/parent", False)], log, shell=True)
        shutil.rmtree(folder, ignore_errors=True)
        partial.rename(folder)
        agent_client.sync_folder(machine, app, paths)
    ok, detail = routes.reconcile_core(catalog, ROOT, log)
    if not ok:
        raise SyncError(f"The apps' private addresses couldn't be opened: {detail}")
    # The dashboard sets up every app's sign-in when it starts: do that for the apps that came.
    log("Setting up sign-in for the apps that came from the other computer.")
    power._systemctl("restart", *(unit for unit in power.DASHBOARD_UNITS if unit != power.WORKER_UNIT), log=log)


def _passphrase(machine: Machine, paths: RuntimePaths) -> None:
    """The takeover passphrase may have come from either side: the machine checks the one that was kept."""
    if secret := own_version.takeover_hash(paths):
        agent_client.AgentClient(machine, paths).set_stand_in(secret)


def _live() -> Effects:
    return Effects(
        _version, _ready, _fetch, _save_ours, _vault, _vault_files, own_version.read_people, _people, _apps, _passphrase
    )


# ---------------------------------------------------------------- what the dashboard shows


def _record(machine_id: str) -> tuple[str, str]:
    return "machines", f"sync:{machine_id}"


def status(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any]:
    """The last sync with a machine: ``state`` (done, needs_answer, failed), ``at``, ``people`` and ``told``."""
    return records.get(*_record(machine_id), paths)


def unanswered(machine: Machine, paths: RuntimePaths) -> bool:
    """Whether a copy to the machine would only ask again what nobody answered yet, since it last came on."""
    saved = status(machine.id, paths)
    return (
        saved.get("state") == "needs_answer"
        and not saved.get("answers")
        and str(machine.state_since or "") <= str(saved.get("at") or "")
    )


def answer(machine_id: str, answers: dict[str, str], paths: RuntimePaths = RuntimePaths()) -> None:
    """Keep an administrator's choice for each person asked about; ValueError when one is missing or unknown."""
    saved = status(machine_id, paths)
    asked = {str(item["email"]) for item in saved.get("people") or []}
    if saved.get("state") != "needs_answer" or set(answers) != asked or not set(answers.values()) <= set(ANSWERS):
        raise ValueError("That doesn't answer what was asked.")
    records.put(*_record(machine_id), saved | {"answers": answers}, paths)


def _tell(machine: Machine, paths: RuntimePaths, **values: Any) -> None:
    from ctl.alerts import checks

    saved = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **values}
    records.put(*_record(machine.id), saved, paths)
    checks.synced(machine.id, machine.name, registry.home(paths).name, saved, paths)


# ---------------------------------------------------------------- combining


def combine(machine: Machine, paths: RuntimePaths, log: Log, fx: Effects | None = None) -> bool:
    """Bring the changes of ``machine``'s own version into this home; False when it has none waiting.

    Raises SyncError when it couldn't, or when a person has to choose first: then nothing may be copied to it.
    """
    fx = fx or _live()
    version = fx.version(machine, paths)
    if not version:
        return False
    before = status(machine.id, paths)
    same = before.get("version") == version
    if same and before.get("state") == "done":
        return False  # combined already; only the copy after it didn't finish
    answers = dict(before.get("answers") or {}) if same else {}
    if same and before.get("state") == "needs_answer" and not answers:
        raise SyncError(str(_NeedsAnswer(before["people"])))
    try:
        return _combine(machine, version, answers, paths, log, fx)
    except _NeedsAnswer as exc:
        _tell(machine, paths, version=version, state="needs_answer", people=exc.people, told=[])
        raise SyncError(str(exc)) from exc
    except (
        SyncError,
        database_dumps.DumpFailed,
        transfer.TransferError,
        app_control.StopFailed,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
    ) as exc:
        words = str(exc) if isinstance(exc, SyncError | database_dumps.DumpFailed | transfer.TransferError) else ""
        reason = words or f"{type(exc).__name__}: {exc}"
        _tell(machine, paths, version=version, state="failed", people=[], told=[], error=reason, answers=answers)
        raise SyncError(f"The changes on {machine.name} couldn't be combined with this computer's: {reason}") from exc


class _NeedsAnswer(Exception):
    def __init__(self, people: list[dict[str, str]]) -> None:
        self.people = people
        names = ", ".join(person["email"] for person in people)
        super().__init__(
            f"The vault changed on both computers in a way only you can settle, for {names}. "
            "Choose under Settings > Machines > Home and standby; nothing was changed."
        )


def _combine(
    machine: Machine, version: str, answers: dict[str, str], paths: RuntimePaths, log: Log, fx: Effects
) -> bool:
    home = registry.home(paths)
    log(f"{machine.name} served Mu3Lab by itself for a while. Combining its changes with {home.name}'s.")
    fx.ready(machine, paths, log)
    # One folder for each version: a second try must not replace what this home was before the first.
    saved = paths.root / f"{SAVED}{re.sub(r'[^0-9]', '', version)[:14]}"
    saved.mkdir(mode=0o700, exist_ok=True)
    theirs, ours = saved / "theirs", saved / "ours"
    fx.fetch(machine, theirs, paths, log)
    about = json.loads((theirs / own_version.ABOUT).read_text(encoding="utf-8"))
    if about.get("key") != own_version.key_mark(paths.state):
        raise SyncError(f"{machine.name} keeps its secrets with another key, so they can't be read here.")
    # Which side knows what both started from: the one that took over from a copy.
    start, common = paths.state / own_version.BASE, theirs / "base"
    if not own_version.is_base_of(common, home.id, machine.id) and start.is_dir():
        shutil.rmtree(common, ignore_errors=True)
        shutil.copytree(start, common)
    base = common if own_version.is_base_of(common, home.id, machine.id) else None

    # The question comes first, so that nothing is changed when there is one.
    if ask := fx.vault(theirs, base is not None, answers, True, paths, log)["ask"]:
        raise _NeedsAnswer(ask)
    if not ours.is_dir():
        log("Saving both versions as they are.")
        fx.save_ours(ours, paths, log)

    log("Combining the vaults.")
    fx.vault_files(machine, paths, log)
    vault = fx.vault(theirs, base is not None, answers, False, paths, log)
    if vault["ask"]:  # it changed since the question a moment ago
        raise _NeedsAnswer(vault["ask"])

    log("Combining people and their sign-in.")
    # Read now rather than from what was saved: on a second try some of it may be combined already.
    people = people_merge.merge(_document(base), fx.read_people(paths), _document(theirs) or {})
    if people:
        fx.people(people_merge.sql(people), paths, log)

    log("Combining boards, settings and apps.")
    catalog = load()
    core = [service.id for service in core_move.core_services(catalog.services)]
    with tempfile.TemporaryDirectory(dir=saved) as scratch:  # the saved versions stay as they were
        copies = {}
        for name, folder in (("theirs", theirs), ("base", base)):
            if folder is not None:
                copies[name] = Path(shutil.copy(folder / own_version.DATABASE, Path(scratch) / f"{name}.db"))
                _same_home(copies[name], home.id)
        settings = settings_merge.merge(
            paths.state / own_version.DATABASE,
            copies["theirs"],
            copies.get("base"),
            core,
            other_name=machine.name,
            names={service.id: service.name for service in catalog.services},
        )
    # Also those a sync that was cut off left without their folder here.
    state = ControlState(paths.state / own_version.DATABASE)
    placed = {app for app, where in state.placements().items() if where == machine.id}
    came = sorted(app for app in placed if app in settings.apps or not (paths.projects / app).is_dir())
    if came or settings.removed:
        fx.apps(machine, came, settings.removed, paths, log)
    fx.passphrase(machine, paths)

    counts = {key: int(vault[key]) for key in ("added", "updated", "deleted")}
    told = [*people.told, *settings.told]
    _tell(machine, paths, version=version, state="done", people=[], told=told, vault=counts)
    shutil.rmtree(start, ignore_errors=True)  # the two hold the same from here
    _prune(paths, log)
    log(f"{machine.name}'s changes are in. Both versions are kept in {saved.name}.")
    return True


def _document(folder: Path | None) -> dict[str, Any] | None:
    if folder is None:
        return None
    value = json.loads((folder / own_version.PEOPLE).read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None


def _same_home(database: Path, home_id: str) -> None:
    """Boards are kept by machine, and home's follow the home: put a copy's under the same names as this home's."""
    from ctl.home import home_board

    with closing(sqlite3.connect(database)) as db, db:
        theirs = str(db.execute("SELECT id FROM machines WHERE role = 'home'").fetchone()[0])
        if theirs == home_id:
            return
        rows = db.execute("SELECT name, value_json FROM records WHERE scope = ?", (home_board.SCOPE,)).fetchall()
        for name, value in rows:
            swapped = home_board.swap_machine_boards(json.loads(value), theirs, home_id)
            db.execute(
                "UPDATE records SET value_json = ? WHERE scope = ? AND name = ?",
                (json.dumps(swapped), home_board.SCOPE, name),
            )


def _prune(paths: RuntimePaths, log: Log) -> None:
    for folder in sorted(paths.root.glob(f"{SAVED}*"))[:-KEEP_SAVED]:
        core_move.discard(folder, log)
