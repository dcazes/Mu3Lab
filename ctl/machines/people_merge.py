"""Combine two copies of sign-in's people that changed apart (docs/multi-machine-plan.md, 16.16).

``QUERY`` reads everyone with their groups and second-factor devices as one JSON document; ``merge`` compares
two such documents, and the one both started from when it is known, person by person and field by field; ``sql``
writes the outcome as one transaction. Only people are combined: apps, their sign-in settings and the flows are
Mu3Lab's own, and it writes them again itself.

What only one side changed is taken from that side. Where both changed the same thing the newer password wins,
and an account switched off on either side stays off: a removed person must never come back by themselves.
Every such decision is told in a sentence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ctl.machines.vault_merge import three_way

Row = dict[str, Any]
Document = dict[str, Any]

USERS, GROUPS, MEMBERS = "authentik_core_user", "authentik_core_group", "authentik_core_user_groups"
STATIC = "authentik_stages_authenticator_static_staticdevice"
STATIC_CODES = "authentik_stages_authenticator_static_statictoken"
# Second-factor devices: each table and what names one of its rows on both sides.
DEVICES = {
    "authentik_stages_authenticator_totp_totpdevice": "key",
    "authentik_stages_authenticator_webauthn_webauthndevice": "credential_id",
    STATIC: "created",
}
_PEOPLE = "type IN ('internal', 'external')"  # never the accounts that apps and Authentik itself use


def _rows(table: str, where: str = "true") -> str:
    return f"(SELECT coalesce(json_agg(row_to_json(t)), '[]'::json) FROM {table} t WHERE {where})"


def _query() -> str:
    mine = f"user_id IN (SELECT id FROM {USERS} WHERE {_PEOPLE})"
    parts = {
        "users": _rows(USERS, _PEOPLE),
        "groups": _rows(GROUPS),
        "members": _rows(MEMBERS, mine),
        "codes": _rows(STATIC_CODES, f"device_id IN (SELECT id FROM {STATIC} WHERE {mine})"),
        **{table: _rows(table, mine) for table in DEVICES},
    }
    return "SELECT json_build_object(" + ", ".join(f"'{name}', {value}" for name, value in parts.items()) + ")"


QUERY = _query()

# What a person is, as far as anyone can change it. The rest of the row is when they signed in last and such.
FIELDS = ("username", "name", "first_name", "last_name", "email", "path", "type", "attributes")


@dataclass
class Merged:
    """What has to change in ``ours``."""

    add_groups: list[Row] = field(default_factory=list)
    add_users: list[Row] = field(default_factory=list)
    change_users: dict[int, Row] = field(default_factory=dict)  # by the id they have in ours
    join: list[tuple[int, str]] = field(default_factory=list)  # (user id, group id in ours)
    leave: list[tuple[int, str]] = field(default_factory=list)
    add_devices: list[tuple[str, int, Row, list[str]]] = field(default_factory=list)  # table, user, row, codes
    drop_devices: list[tuple[str, int]] = field(default_factory=list)
    told: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return any((self.add_groups, self.add_users, self.change_users, self.join, self.leave)) or bool(
            self.add_devices or self.drop_devices
        )


def _people(document: Document) -> dict[str, Row]:
    return {str(user["uuid"]): user for user in document["users"]}


def _groups_of(document: Document, user: Row | None) -> set[str]:
    """The names of a person's groups."""
    if user is None:
        return set()
    names = {str(group["group_uuid"]): str(group["name"]) for group in document["groups"]}
    return {names[str(m["group_id"])] for m in document["members"] if m["user_id"] == user["id"]}


def _devices_of(document: Document, user: Row | None) -> dict[tuple[str, str], Row]:
    if user is None:
        return {}
    return {
        (table, str(row[key])): row
        for table, key in DEVICES.items()
        for row in document[table]
        if row["user_id"] == user["id"]
    }


def _codes(document: Document, table: str, device: Row) -> list[str]:
    return (
        [str(code["token"]) for code in document["codes"] if code["device_id"] == device["id"]]
        if table == STATIC
        else []
    )


def merge(base: Document | None, ours: Document, theirs: Document) -> Merged:
    """What ``ours`` needs to hold both sides' changes to people."""
    found = Merged()
    before = _people(base) if base else {}
    mine, others = _people(ours), _people(theirs)
    group_ids = {str(group["name"]): str(group["group_uuid"]) for group in ours["groups"]}
    names = {str(user["username"]).lower() for user in mine.values()}
    taken = {int(user["id"]) for user in mine.values()}
    for group in theirs["groups"]:
        known = {str(g["name"]) for g in base["groups"]} if base else set()
        if str(group["name"]) not in group_ids and str(group["name"]) not in known:
            found.add_groups.append(group)
            group_ids[str(group["name"])] = str(group["group_uuid"])

    for uuid, other in others.items():
        me = mine.get(uuid)
        if me is None:
            if uuid in before:
                continue  # removed on this side: stays removed
            if str(other["username"]).lower() in names:
                found.told.append(
                    f"{other['username']} was added on both computers. The account here was kept, with its password."
                )
                continue
            # Everything Mu3Lab keeps for a person is under a name made from this number: keep it when it is free.
            number = int(other["id"]) if int(other["id"]) not in taken else max(taken | {int(other["id"])}) + 1
            taken.add(number)
            found.add_users.append({**other, "id": number})
            _groups(found, number, set(), _groups_of(theirs, other), group_ids)
            for (table, _key), device in _devices_of(theirs, other).items():
                found.add_devices.append((table, number, device, _codes(theirs, table, device)))
            continue
        _person(found, base, before.get(uuid), ours, me, theirs, other, group_ids)

    for uuid, me in mine.items():
        if uuid in before and uuid not in others and me["is_active"]:
            # Removed there. Switched off rather than deleted, which is Authentik's own work.
            found.change_users[int(me["id"])] = {"is_active": False}
            _groups(found, int(me["id"]), _groups_of(ours, me), set(), group_ids)
            found.told.append(
                f"{me['username']} was removed on the other computer, so the account is switched off here."
            )
    return found


def _person(
    found: Merged,
    base: Document | None,
    before: Row | None,
    ours: Document,
    me: Row,
    theirs: Document,
    other: Row,
    group_ids: dict[str, str],
) -> None:
    number, name = int(me["id"]), str(me["username"])

    changes: Row = {}
    for column in FIELDS:
        if me.get(column) == other.get(column):
            continue
        if before is not None and other.get(column) == before.get(column):
            continue
        one_sided = before is not None and me.get(column) == before.get(column)
        if one_sided or str(other.get("last_updated") or "") > str(me.get("last_updated") or ""):
            changes[column] = other.get(column)
        if not one_sided and before is not None:
            found.told.append(f"{name}'s {column.replace('_', ' ')} was changed on both computers. The newer was kept.")
    if me["password"] != other["password"]:
        theirs_only = before is not None and me["password"] == before["password"]
        ours_only = before is not None and other["password"] == before["password"]
        later = str(other["password_change_date"]) > str(me["password_change_date"])
        if theirs_only or (later and not ours_only):
            changes |= {"password": other["password"], "password_change_date": other["password_change_date"]}
        if not theirs_only and not ours_only:
            found.told.append(f"{name}'s password was different on the two computers. The newer one was kept.")
    if me["is_active"] != other["is_active"]:
        if before is not None and me["is_active"] == before["is_active"]:
            changes["is_active"] = other["is_active"]
        elif before is None and me["is_active"]:
            changes["is_active"] = False
            found.told.append(f"{name} was switched off on one computer, so the account stays off.")
    if changes:
        found.change_users[number] = changes

    now, there = _groups_of(ours, me), _groups_of(theirs, other)
    if before is not None and base is not None:
        start = _groups_of(base, before)
        _groups(found, number, now, (now | (there - start)) - (start - there), group_ids)
    elif now != there:
        found.told.append(f"{name}'s groups were different on the two computers. The ones here were kept.")

    my_devices, their_devices = _devices_of(ours, me), _devices_of(theirs, other)
    old = _devices_of(base, before) if base is not None and before is not None else None
    known = None if old is None else dict.fromkeys(old, True)  # which devices, not when each was last used
    for key in three_way(known, dict.fromkeys(my_devices, True), dict.fromkeys(their_devices, True)):
        table = key[0]
        if key in their_devices:
            device = their_devices[key]
            found.add_devices.append((table, number, device, _codes(theirs, table, device)))
        else:
            found.drop_devices.append((table, int(my_devices[key]["id"])))


def _groups(found: Merged, number: int, now: set[str], wanted: set[str], group_ids: dict[str, str]) -> None:
    found.join.extend((number, group_ids[name]) for name in sorted(wanted - now) if name in group_ids)
    found.leave.extend((number, group_ids[name]) for name in sorted(now - wanted) if name in group_ids)


# ---------------------------------------------------------------- as SQL


def _text(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _json(value: Any) -> str:
    return _text(json.dumps(value))


def _insert(table: str, row: Row, sequence: bool = True) -> str:
    """One row from its JSON, with a new number from the table's own sequence unless it keeps its own."""
    number = f" || jsonb_build_object('id', nextval(pg_get_serial_sequence('{table}', 'id')))" if sequence else ""
    return (
        f"INSERT INTO {table} SELECT r.* FROM (SELECT ({_json(row)}::jsonb{number})::json AS j OFFSET 0) s, "
        f"LATERAL json_populate_record(NULL::{table}, s.j) r;"
    )


def sql(merged: Merged) -> str:
    """The changes as one transaction for ``psql`` with ``ON_ERROR_STOP``."""
    lines = ["BEGIN;"]
    lines += [_insert(GROUPS, group, sequence=False) for group in merged.add_groups]
    lines += [_insert(USERS, user, sequence=False) for user in merged.add_users]
    if merged.add_users:
        lines.append(f"SELECT setval(pg_get_serial_sequence('{USERS}', 'id'), (SELECT max(id) FROM {USERS}));")
    for number, changes in merged.change_users.items():
        columns = ", ".join(changes)
        lines.append(
            f"UPDATE {USERS} SET ({columns}) = (SELECT {columns} FROM json_populate_record(NULL::{USERS}, "
            f"{_json(changes)}::json)), last_updated = now() WHERE id = {int(number)};"
        )
    for number, group in merged.leave:
        lines.append(f"DELETE FROM {MEMBERS} WHERE user_id = {int(number)} AND group_id = {_text(group)}::uuid;")
    for number, group in merged.join:
        lines.append(
            f"INSERT INTO {MEMBERS} (user_id, group_id) SELECT {int(number)}, {_text(group)}::uuid WHERE NOT EXISTS "
            f"(SELECT 1 FROM {MEMBERS} WHERE user_id = {int(number)} AND group_id = {_text(group)}::uuid);"
        )
    for table, number in merged.drop_devices:
        if table == STATIC:
            lines.append(f"DELETE FROM {STATIC_CODES} WHERE device_id = {int(number)};")
        lines.append(f"DELETE FROM {table} WHERE id = {int(number)};")
    for table, number, device, codes in merged.add_devices:
        lines.append(_insert(table, {**device, "user_id": number}))
        for code in codes:
            lines.append(
                f"INSERT INTO {STATIC_CODES} (token, device_id) "
                f"VALUES ({_text(code)}, currval(pg_get_serial_sequence('{table}', 'id')));"
            )
    return "\n".join([*lines, "COMMIT;"]) + "\n"
