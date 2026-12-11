"""Each person's checklist, merged by item so devices cannot erase other ticks."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from ctl.host.runtime import RuntimePaths
from ctl.store import db, records

ITEMS = frozenset({"devices", "extension", "chat", "hidden"})
DEVICES = "checklist-devices"


def read(uid: str, paths: RuntimePaths = RuntimePaths()) -> dict[str, bool]:
    if not db.database(paths).is_file():
        return {}
    with db.connect(db.database(paths)) as connection:
        return {
            row[0]: True for row in connection.execute("SELECT item FROM person_checklist WHERE person_uid=?", (uid,))
        }


def update(uid: str, items: Mapping[str, bool], paths: RuntimePaths = RuntimePaths()) -> dict[str, bool]:
    if not uid or set(items) - ITEMS:
        raise ValueError("A verified person and known checklist items are required.")
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with db.connect(db.database(paths)) as connection:
        for item, complete in items.items():
            if complete:
                connection.execute(
                    "INSERT INTO person_checklist VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (uid, item, now)
                )
            else:
                connection.execute("DELETE FROM person_checklist WHERE person_uid=? AND item=?", (uid, item))
    return read(uid, paths)


def seen_on(uid: str, device: str, paths: RuntimePaths = RuntimePaths()) -> dict[str, bool]:
    """Note a browser this person opened Mu3Lab in; a second one ticks "Use Mu3Lab on your phone or laptop"."""
    known = [str(item) for item in records.get(DEVICES, uid, paths).get("devices", [])]
    if device not in known:
        known = [*known, device][-5:]
        records.put(DEVICES, uid, {"devices": known}, paths)
    if len(known) >= 2:
        return update(uid, {"devices": True}, paths)
    return read(uid, paths)
