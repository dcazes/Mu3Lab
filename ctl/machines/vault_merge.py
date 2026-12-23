"""Combine two copies of the vault that changed apart (docs/multi-machine-plan.md, 16.16).

This file is also a program: ``ctl.machines.sync`` runs its text in the networkless helper container, as
root over the vault's folder, so it uses only Python's own library and imports nothing of Mu3Lab.

``ours`` is the vault being served and changed; ``theirs`` is the other machine's; ``base`` is the vault both
started from, when it is known. Item by item: what only one side changed is taken from that side, a deletion
included; what both changed is taken from the newer; without a base nothing counts as deleted. Everything
happens in one transaction, so it is all in or not at all.

A vault item can only be read with its person's own key. So two things are never guessed: a master password
changed on both sides, and one person with two different accounts. They are returned as ``ask``, and nothing
is changed until each has an answer.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from operator import itemgetter
from typing import Any

Row = dict[str, Any]
Key = tuple[Any, ...]
Rows = dict[Key, Row]

# Each table that holds something people made: what names a row, when it last changed ("" when it doesn't
# say), and the column that says whose it is. Parents come before what points at them.
TABLES: dict[str, tuple[tuple[str, ...], str, str]] = {
    "users": (("uuid",), "updated_at", "uuid"),
    "organizations": (("uuid",), "", ""),
    "users_organizations": (("uuid",), "", "user_uuid"),
    "collections": (("uuid",), "", ""),
    "users_collections": (("user_uuid", "collection_uuid"), "", "user_uuid"),
    "org_policies": (("uuid",), "revision_date", ""),
    "groups": (("uuid",), "revision_date", ""),
    "groups_users": (("groups_uuid", "users_organizations_uuid"), "", ""),
    "collections_groups": (("collections_uuid", "groups_uuid"), "", ""),
    "folders": (("uuid",), "updated_at", "user_uuid"),
    "ciphers": (("uuid",), "updated_at", "user_uuid"),
    "attachments": (("id",), "", ""),
    "folders_ciphers": (("cipher_uuid", "folder_uuid"), "", ""),
    "ciphers_collections": (("cipher_uuid", "collection_uuid"), "", ""),
    "favorites": (("user_uuid", "cipher_uuid"), "", "user_uuid"),
    "archives": (("user_uuid", "cipher_uuid"), "archived_at", "user_uuid"),
    "twofactor": (("uuid",), "", "user_uuid"),
    "emergency_access": (("uuid",), "updated_at", ""),
    "sends": (("uuid",), "revision_date", "user_uuid"),
    "sso_users": (("user_uuid",), "", "user_uuid"),
    "devices": (("uuid", "user_uuid"), "updated_at", "user_uuid"),
}
# A signed-in phone or browser is only ever added: losing one would sign it out.
ONLY_ADDED = frozenset({"devices"})
# What a master password changes. The private key changes only when the account's encryption key does, and then
# every item is encrypted anew.
PASSWORD = (
    "password_hash",
    "salt",
    "password_iterations",
    "akey",
    "client_kdf_type",
    "client_kdf_iter",
    "client_kdf_memory",
    "client_kdf_parallelism",
)
ACCOUNT_KEY = "private_key"
BOTH_PASSWORDS, TWO_ACCOUNTS = "password", "accounts"  # why someone has to choose


def three_way(base: dict | None, ours: dict, theirs: dict, stamp: Callable[[Any], Any] | None = None) -> dict:
    """What has to change in ``ours`` to hold both sides' changes: {key: the new value, or None to delete it}."""
    changes: dict = {}
    for key in ours.keys() | theirs.keys():
        mine, other = ours.get(key), theirs.get(key)
        if mine == other:
            continue
        if base is not None:
            before = base.get(key)
            if other == before:
                continue
            if mine == before:
                changes[key] = other
                continue
        if other is None:
            continue
        if mine is None or (stamp is not None and (stamp(other) or "") > (stamp(mine) or "")):
            changes[key] = other
    return changes


def _tables(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(db: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]


def _read(db: sqlite3.Connection, table: str, columns: list[str], key: tuple[str, ...]) -> Rows:
    names = ", ".join(f'"{column}"' for column in columns)
    rows = (dict(zip(columns, row, strict=True)) for row in db.execute(f'SELECT {names} FROM "{table}"'))
    return {tuple(row[part] for part in key): row for row in rows}


def _part(row: Row | None, columns: tuple[str, ...]) -> tuple:
    return tuple((row or {}).get(column) for column in columns)


class Vaults:
    """The rows of every table on each side, in the columns all of them have."""

    def __init__(self, ours: sqlite3.Connection, theirs: sqlite3.Connection, base: sqlite3.Connection | None) -> None:
        sides = [side for side in (ours, theirs, base) if side is not None]
        self.columns: dict[str, list[str]] = {}
        self.ours: dict[str, Rows] = {}
        self.theirs: dict[str, Rows] = {}
        self.base: dict[str, Rows] | None = {} if base is not None else None
        for table, (key, _stamp, _owner) in TABLES.items():
            if not all(table in _tables(side) for side in sides):
                continue
            shared = [c for c in _columns(ours, table) if all(c in _columns(side, table) for side in sides)]
            self.columns[table] = shared
            self.ours[table] = _read(ours, table, shared, key)
            self.theirs[table] = _read(theirs, table, shared, key)
            if base is not None and self.base is not None:
                self.base[table] = _read(base, table, shared, key)

    def owned_changed(self, side: dict[str, Rows], user: str) -> bool:
        """Whether a person's own items on ``side`` differ from the ones both started from."""
        if self.base is None:
            return True
        for table in ("folders", "ciphers", "sends"):
            if table not in side:
                continue
            now = {key: row for key, row in side[table].items() if row.get("user_uuid") == user}
            before = {key: row for key, row in self.base[table].items() if row.get("user_uuid") == user}
            if now != before:
                return True
        return False


def choose(vaults: Vaults, answers: dict[str, str]) -> tuple[list[dict[str, str]], dict[str, str], dict[str, str]]:
    """(people someone must choose for, whose whole vault comes from one side, whose password comes from one side).

    The last two are {account id: "ours" or "theirs"}.
    """
    ask: list[dict[str, str]] = []
    whole: dict[str, str] = {}
    password: dict[str, str] = {}
    mine_by_email = {str(row["email"]).lower(): row for row in vaults.ours["users"].values()}
    for (uuid,), other in sorted(vaults.theirs["users"].items()):
        email = str(other["email"]).lower()
        answer = answers.get(email, "")
        mine = vaults.ours["users"].get((uuid,))
        if mine is None:
            twin = mine_by_email.get(email)
            if twin is None:
                continue
            if answer:
                whole[uuid] = whole[str(twin["uuid"])] = answer
            else:
                ask.append({"email": email, "reason": TWO_ACCOUNTS})
            continue
        columns = (*PASSWORD, ACCOUNT_KEY)
        if _part(mine, columns) == _part(other, columns):
            continue
        rekeyed = mine.get(ACCOUNT_KEY) != other.get(ACCOUNT_KEY)
        winner = answer
        if not winner and vaults.base is not None:
            before = _part(vaults.base["users"].get((uuid,)), columns)
            if _part(mine, columns) == before:
                winner = "theirs"
            elif _part(other, columns) == before:
                winner = "ours"
            # A new key leaves the other side's new items unreadable: choosing for someone would lose them.
            if winner and rekeyed:
                loser = vaults.ours if winner == "theirs" else vaults.theirs
                if vaults.owned_changed(loser, uuid):
                    winner = ""
        if not winner:
            ask.append({"email": email, "reason": BOTH_PASSWORDS})
        elif rekeyed:
            whole[uuid] = winner
        else:
            password[uuid] = winner
    return ask, whole, password


def _changes(vaults: Vaults, whole: dict[str, str], password: dict[str, str]) -> dict[str, dict[Key, Row | None]]:
    found: dict[str, dict[Key, Row | None]] = {}
    for table, (_key, stamp, owner) in TABLES.items():
        if table not in vaults.columns:
            continue
        ours, theirs = vaults.ours[table], vaults.theirs[table]
        base = vaults.base[table] if vaults.base is not None and table not in ONLY_ADDED else None
        changes = three_way(base, ours, theirs, itemgetter(stamp) if stamp in vaults.columns[table] else None)
        if owner and whole:
            for key in ours.keys() | theirs.keys():
                side = whole.get(str((ours.get(key) or theirs.get(key) or {}).get(owner)))
                if side == "ours":
                    changes.pop(key, None)
                elif side == "theirs" and ours.get(key) != theirs.get(key):
                    changes[key] = theirs.get(key)
        if table == "users":
            for uuid, side in password.items():
                chosen = (theirs if side == "theirs" else ours)[(uuid,)]
                row = dict(changes.get((uuid,)) or ours[(uuid,)])
                row.update({c: chosen[c] for c in (*PASSWORD, "security_stamp") if c in chosen})
                if row != ours[(uuid,)]:
                    changes[(uuid,)] = row
        found[table] = changes
    return found


def _write(db: sqlite3.Connection, table: str, key: tuple[str, ...], changes: dict[Key, Row | None]) -> None:
    where = " AND ".join(f'"{part}" = ?' for part in key)
    for name, row in changes.items():
        if row is None:
            db.execute(f'DELETE FROM "{table}" WHERE {where}', name)
    for name, row in changes.items():
        if row is None:
            continue
        columns = list(row)
        if db.execute(f'SELECT 1 FROM "{table}" WHERE {where}', name).fetchone():
            assignments = ", ".join(f'"{column}" = ?' for column in columns)
            db.execute(f'UPDATE "{table}" SET {assignments} WHERE {where}', (*row.values(), *name))
        else:
            # Replaces only a row that means the same (one person's one membership) under another id.
            verb = "INSERT" if table == "users" else "INSERT OR REPLACE"
            names, marks = ", ".join(f'"{column}"' for column in columns), ", ".join("?" for _ in columns)
            db.execute(f'{verb} INTO "{table}" ({names}) VALUES ({marks})', tuple(row.values()))


def _tidy(db: sqlite3.Connection) -> None:
    """Drop links to what the other side deleted, and keep each item in one folder per person."""
    for _ in range(len(TABLES)):
        loose = {(table, rowid) for table, rowid, _parent, _index in db.execute("PRAGMA foreign_key_check")}
        if not loose:
            break
        for table, rowid in loose:
            db.execute(f'DELETE FROM "{table}" WHERE rowid = ?', (rowid,))
    if "folders_ciphers" in _tables(db):
        db.execute(
            "DELETE FROM folders_ciphers WHERE rowid NOT IN (SELECT max(link.rowid) FROM folders_ciphers link "
            "JOIN folders ON folders.uuid = link.folder_uuid GROUP BY link.cipher_uuid, folders.user_uuid)"
        )


def merge(ours: str, theirs: str, base: str = "", answers: dict[str, str] | None = None, *, dry: bool = False) -> dict:
    """Combine ``theirs`` into ``ours``; returns ``{"ask": [...]}`` when someone must choose, else what changed."""
    db = sqlite3.connect(ours, timeout=30, isolation_level=None)
    # Immutable: they are finished copies in a read-only folder, where SQLite can't make its journal files.
    other = sqlite3.connect(f"file:{theirs}?immutable=1", uri=True)
    before = sqlite3.connect(f"file:{base}?immutable=1", uri=True) if base else None
    try:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        vaults = Vaults(db, other, before)
        ask, whole, password = choose(vaults, answers or {})
        if ask:
            db.execute("ROLLBACK")
            return {"ask": ask}
        changes = _changes(vaults, whole, password)
        items = changes.get("ciphers", {})
        found = {
            "ask": [],
            "added": sum(row is not None and key not in vaults.ours["ciphers"] for key, row in items.items()),
            "updated": sum(row is not None and key in vaults.ours["ciphers"] for key, row in items.items()),
            "deleted": sum(row is None for row in items.values()),
        }
        if dry or not any(changes.values()):
            db.execute("ROLLBACK")
            return found
        for table, rows in changes.items():
            _write(db, table, TABLES[table][0], rows)
        _tidy(db)
        # Phones and browsers ask only "did my account change since?": without this they would keep what they had.
        db.execute("UPDATE users SET updated_at = ?", (datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"),))
        db.execute("COMMIT")
        return found
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        for connection in (db, other, before):
            if connection is not None:
                connection.close()


if __name__ == "__main__":
    request = json.loads(sys.argv[1])
    print(json.dumps(merge(**request)))
