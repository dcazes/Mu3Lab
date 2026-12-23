"""Combine two copies of Mu3Lab's own database that changed apart (docs/multi-machine-plan.md, 16.16).

Only what people chose is combined: boards, look, settings, connections, permissions, and which apps are
installed where. What a machine saw or did (status, history, jobs, sizes) stays each machine's own. Row by row,
as in ``vault_merge.three_way``: one side's change is taken, and of two changes the newer.

An app is one thing: all its rows, and its own secrets, come from the same side. One that was removed on the other
side is only reported: letting go of an app is more than its rows (``uninstall.drop_lost_app``). Its place is translated, because an app without a
place runs on home, and the two copies have different homes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ctl.machines.standby import NOISY_SCOPES
from ctl.machines.vault_merge import three_way

Row = dict[str, Any]
Key = tuple[Any, ...]
Rows = dict[Key, Row]

# What names a row, and when it changed ("" when the table doesn't say: then this side's stays).
TABLES: dict[str, tuple[tuple[str, ...], str]] = {
    "records": (("scope", "name"), "updated_at"),
    "secrets": (("scope", "name"), "updated_at"),
    "system_config": (("key",), "updated_at"),
    "category_switches": (("server_id", "category_id"), "updated_at"),
    "tool_permissions": (("server_id", "tool_name"), "updated_at"),
    "calendar_connections": (("owner_uid",), "updated_at"),
    "provider_connections": (("provider_id",), "updated_at"),
    "person_checklist": (("person_uid", "item"), ""),
    "push_subscriptions": (("endpoint",), ""),
    "access_holds": (("subject", "kind"), ""),
    "alert_reads": (("person", "key"), ""),
}
APP_TABLES = {
    "service_installations": "service_id",
    "service_initializations": "service_id",
    "service_identity_state": "service_id",
    "app_owner": "service_id",
    "mcp_servers": "service_id",
}
_WIDGET_CACHE = "home-widget-saved"
# Secrets that belong to one machine or to a core app's own database, which isn't copied whole.
_OWN_SECRETS = ("machine-join", "backups", "platform")


@dataclass
class Merged:
    changed: int = 0
    apps: list[str] = field(default_factory=list)  # apps that came or changed
    removed: list[str] = field(default_factory=list)  # apps removed on the other side: still here
    kept: set[str] = field(default_factory=set)  # apps on both sides that are not the same one: ours stays
    added: set[str] = field(default_factory=set)  # apps only the other side had
    told: list[str] = field(default_factory=list)


def _app_of(row: Row) -> str:
    """The app (or its chat connector) a secret belongs to; "" when it is nobody's."""
    kind, _, app = str(row["scope"]).partition(":")
    return str(row["name"]).partition("--")[0] if kind == "connector" else app


def _wanted(table: str, row: Row, core: frozenset[str]) -> bool:
    if table == "records":
        return row["scope"] not in NOISY_SCOPES and row["scope"] != _WIDGET_CACHE
    if table == "secrets":
        scope = str(row["scope"])
        mine = scope.startswith("machine:") or scope in _OWN_SECRETS or _app_of(row) in core
        return row["expires_at"] is None and not mine
    return True


def _rows(db: sqlite3.Connection, table: str, key: tuple[str, ...]) -> Rows:
    return {tuple(row[part] for part in key): dict(row) for row in db.execute(f'SELECT * FROM "{table}"')}


def _open(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _home(db: sqlite3.Connection) -> str:
    return str(db.execute("SELECT id FROM machines WHERE role = 'home'").fetchone()[0])


def _apps(db: sqlite3.Connection, core: frozenset[str]) -> dict[str, Row]:
    """Each installed app: what a person would call its state, the machine it runs on, and when that changed."""
    home = _home(db)
    places = {
        str(row["app_id"]): str(row["machine_id"]) for row in db.execute("SELECT app_id, machine_id FROM app_machines")
    }
    return {
        str(row["service_id"]): {
            "state": row["state"],
            "version": row["manifest_version"],
            "images": row["image_digests_json"],
            "revision": row["config_revision"],
            "machine": places.get(str(row["service_id"]), home),
            "updated_at": row["updated_at"],
        }
        for row in db.execute("SELECT * FROM service_installations")
        if row["service_id"] not in core
    }


def _same(app: Row | None) -> Row | None:
    return None if app is None else {key: value for key, value in app.items() if key != "updated_at"}


def _write(db: sqlite3.Connection, table: str, key: tuple[str, ...], name: Key, row: Row | None) -> None:
    where = " AND ".join(f'"{part}" = ?' for part in key)
    db.execute(f'DELETE FROM "{table}" WHERE {where}', name)
    if row is not None:
        columns = ", ".join(f'"{column}"' for column in row)
        db.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({", ".join("?" for _ in row)})', tuple(row.values()))


def merge(
    ours: Path,
    theirs: Path,
    base: Path | None,
    core: Iterable[str],
    *,
    other_name: str = "the other computer",
    names: Mapping[str, str] = MappingProxyType({}),
) -> Merged:
    """Combine ``theirs`` into ``ours`` (Mu3Lab's live database) in one transaction.

    ``core`` names the apps that always run on home: they are combined by their own rules, never as apps.
    """
    found, never = Merged(), frozenset(core)
    with closing(sqlite3.connect(ours, timeout=30, isolation_level=None)) as db, closing(_open(theirs)) as other:
        db.row_factory = sqlite3.Row
        before = _open(base) if base else None
        try:
            # Read before anything is written: every side must be from the same release.
            versions = {
                str(side.execute("SELECT max(version) FROM schema_version").fetchone()[0]) for side in (db, other)
            }
            if len(versions) > 1:
                raise ValueError("The two computers' settings are from different releases of Mu3Lab.")
            db.execute("PRAGMA foreign_keys = OFF")
            db.execute("BEGIN IMMEDIATE")
            try:
                _merge_apps(db, other, before, never, found, other_name, names)
                _tables(db, other, before, never, found)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        finally:
            if before is not None:
                before.close()
    return found


def _tables(
    db: sqlite3.Connection,
    other: sqlite3.Connection,
    before: sqlite3.Connection | None,
    never: frozenset[str],
    found: Merged,
) -> None:
    for table, (key, stamp) in TABLES.items():
        ours, theirs = _rows(db, table, key), _rows(other, table, key)
        start = _rows(before, table, key) if before is not None else None
        changes = three_way(start, ours, theirs, itemgetter(stamp) if stamp else None)
        if table == "secrets":
            changes = {name: row for name, row in changes.items() if _app_of(row or ours[name]) not in found.kept}
            changes |= {
                name: row for name, row in theirs.items() if _app_of(row) in found.added and ours.get(name) != row
            }
        for name, row in changes.items():
            if _wanted(table, row or ours[name], never):
                _write(db, table, key, name, row)
                found.changed += 1


def _merge_apps(
    db: sqlite3.Connection,
    other: sqlite3.Connection,
    before: sqlite3.Connection | None,
    never: frozenset[str],
    found: Merged,
    other_name: str,
    names: Mapping[str, str],
) -> None:
    ours, theirs = _apps(db, never), _apps(other, never)
    start = {app: _same(value) for app, value in _apps(before, never).items()} if before is not None else None
    newer = {app: str(value["updated_at"]) for app, value in theirs.items()}
    mine = {app: str(value["updated_at"]) for app, value in ours.items()}
    home, there_home = _home(db), _home(other)
    machines = {str(row["id"]) for row in db.execute("SELECT id FROM machines")}
    for app in sorted(ours.keys() | theirs.keys()):
        now, there = _same(ours.get(app)), _same(theirs.get(app))
        if now is not None and there is not None and now["machine"] != there["machine"]:
            moved = start is not None and app in start
            if not moved:
                # Installed on both: two separate sets of data, and only one can be the app from now on.
                found.told.append(
                    f"{names.get(app, app)} was installed on both computers. The one here stays; "
                    f"the data on {other_name} was left there."
                )
                found.kept.add(app)
                continue
        before_it = start.get(app) if start is not None else None
        if now == there or (start is not None and there == before_it):
            continue
        ours_unchanged = start is not None and now == before_it
        if there is None:
            # Only the machine an app runs on can really have removed it.
            if ours_unchanged and now is not None and now["machine"] == there_home:
                found.removed.append(app)
            continue
        if now is not None and not ours_unchanged and newer[app] <= mine[app]:
            continue
        if now is None and before_it is not None and there["machine"] == home:
            continue  # removed here, with its data
        place = str(there["machine"])
        if place not in machines:
            found.kept.add(app)
            found.told.append(f"{names.get(app, app)} runs on a computer this one doesn't know, so it was left out.")
            continue
        for table, column in APP_TABLES.items():
            db.execute(f'DELETE FROM "{table}" WHERE "{column}" = ?', (app,))
            for row in other.execute(f'SELECT * FROM "{table}" WHERE "{column}" = ?', (app,)):
                columns = ", ".join(f'"{name}"' for name in row.keys())  # noqa: SIM118 - a Row iterates its values
                marks = ", ".join("?" for _ in row)
                db.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', tuple(row))
        db.execute("DELETE FROM app_machines WHERE app_id = ?", (app,))
        if place != home:
            db.execute(
                "INSERT INTO app_machines (app_id, machine_id, since) VALUES (?, ?, ?)", (app, place, newer[app])
            )
        found.apps.append(app)
        if now is None:
            found.added.add(app)
