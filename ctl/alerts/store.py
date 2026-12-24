"""Alerts in the database: raised once, closed when the problem clears, read per person."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from ctl.host.runtime import RuntimePaths
from ctl.store import db, records

Category = Literal["backups", "storage", "apps", "updates", "network", "machines", "personal"]
Severity = Literal["problem", "info"]
CATEGORIES: dict[str, tuple[str, bool]] = {
    # kind: (what the switch says, administrators only)
    "backups": ("Backups that failed or fell behind", True),
    "storage": ("A drive running out of space, or old data about to be deleted", True),
    "apps": ("An app that stopped by itself", True),
    "updates": ("Updates ready to install", True),
    "network": ("The server's private network sign-in running out", True),
    "machines": ("Computers joining Mu3Lab and apps moving between them", True),
    "personal": ("Things about you, such as an import finishing", False),
}
ADMINS = "admins"
# A closed alert stays in the list this long, so people see what happened while they were away.
SHOWN_AFTER_CLEARING = timedelta(days=7)
KEPT_AFTER_CLEARING = timedelta(days=30)
# An alert that clears and comes back within this time does not buzz phones again.
REPUSH_AFTER = timedelta(hours=6)
SETTINGS = "alert-settings"


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _text(moment: datetime) -> str:
    return moment.isoformat()


def person_audience(subject: str) -> str:
    return f"person:{subject}"


@dataclass(frozen=True)
class Alert:
    key: str
    category: Category
    severity: Severity
    title: str
    body: str
    link: str = ""
    audience: str = ADMINS


def _fields(alert: Alert) -> tuple[str, ...]:
    return (alert.key, alert.category, alert.severity, alert.title, alert.body, alert.link, alert.audience)


def raise_alert(alert: Alert, paths: RuntimePaths | None = None, *, now: datetime | None = None) -> bool:
    """Open ``alert`` (or keep it open with its newest wording). True when phones should hear of it."""
    paths = paths or RuntimePaths()
    moment = now or _now()
    stamp = _text(moment)
    with db.connect(db.database(paths)) as connection:
        row = connection.execute(
            "SELECT resolved_at, pushed_at, title FROM alerts WHERE key=?", (alert.key,)
        ).fetchone()
        if row is None:
            connection.execute(
                "INSERT INTO alerts (key, category, severity, title, body, link, audience, raised_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*_fields(alert), stamp, stamp),
            )
            return True
        reopened = row["resolved_at"] is not None
        connection.execute(
            "UPDATE alerts SET category=?, severity=?, title=?, body=?, link=?, audience=?, updated_at=?, "
            "resolved_at=NULL, raised_at=CASE WHEN resolved_at IS NULL THEN raised_at ELSE ? END WHERE key=?",
            (*_fields(alert)[1:], stamp, stamp, alert.key),
        )
    if not reopened:
        return False
    pushed = row["pushed_at"]
    return not pushed or moment - datetime.fromisoformat(pushed) >= REPUSH_AFTER


def resolve(keys: Iterable[str], paths: RuntimePaths | None = None, *, now: datetime | None = None) -> None:
    """Close these alerts; a closed alert stays listed for a while as cleared."""
    stamp = _text(now or _now())
    with db.connect(db.database(paths or RuntimePaths())) as connection:
        connection.executemany(
            "UPDATE alerts SET resolved_at=? WHERE key=? AND resolved_at IS NULL", [(stamp, key) for key in keys]
        )


def open_keys(prefix: str, paths: RuntimePaths | None = None) -> set[str]:
    """The keys of open alerts that start with ``prefix`` (one check's alerts)."""
    path = db.database(paths or RuntimePaths())
    if not path.is_file():
        return set()
    with db.connect(path, readonly=True) as connection:
        rows = connection.execute(
            "SELECT key FROM alerts WHERE resolved_at IS NULL AND substr(key, 1, ?) = ?", (len(prefix), prefix)
        ).fetchall()
    return {str(row["key"]) for row in rows}


def settle(prefix: str, wanted: list[Alert], paths: RuntimePaths | None = None) -> list[Alert]:
    """Make one check's open alerts exactly ``wanted``; returns the ones phones should hear of."""
    paths = paths or RuntimePaths()
    fresh = [alert for alert in wanted if raise_alert(alert, paths)]
    resolve(open_keys(prefix, paths) - {alert.key for alert in wanted}, paths)
    return fresh


def mark_pushed(key: str, paths: RuntimePaths | None = None) -> None:
    with db.connect(db.database(paths or RuntimePaths())) as connection:
        connection.execute("UPDATE alerts SET pushed_at=? WHERE key=?", (_text(_now()), key))


def audiences(subject: str, is_admin: bool) -> tuple[str, ...]:
    return (ADMINS, person_audience(subject)) if is_admin else (person_audience(subject),)


def visible(
    subject: str, is_admin: bool, paths: RuntimePaths | None = None, *, now: datetime | None = None
) -> list[dict[str, Any]]:
    """This person's alerts: open ones first, newest first, then recently cleared ones."""
    path = db.database(paths or RuntimePaths())
    if not path.is_file():
        return []
    since = _text((now or _now()) - SHOWN_AFTER_CLEARING)
    targets = audiences(subject, is_admin)
    marks = ",".join("?" * len(targets))
    with db.connect(path, readonly=True) as connection:
        rows = connection.execute(
            f"SELECT a.*, r.raised_at AS read_raised FROM alerts a "
            f"LEFT JOIN alert_reads r ON r.key = a.key AND r.person = ? "
            f"WHERE a.audience IN ({marks}) AND (a.resolved_at IS NULL OR a.resolved_at >= ?) "
            f"ORDER BY a.resolved_at IS NOT NULL, a.raised_at DESC",
            (subject, *targets, since),
        ).fetchall()
    return [
        {
            "key": row["key"],
            "category": row["category"],
            "severity": row["severity"],
            "title": row["title"],
            "body": row["body"],
            "link": row["link"],
            "raised_at": row["raised_at"],
            "resolved_at": row["resolved_at"] or "",
            "read": row["read_raised"] == row["raised_at"],
        }
        for row in rows
    ]


def mark_read(subject: str, is_admin: bool, keys: list[str] | None, paths: RuntimePaths | None = None) -> None:
    """Mark these of the person's alerts read (all of them when ``keys`` is None)."""
    paths = paths or RuntimePaths()
    shown = visible(subject, is_admin, paths)
    chosen = [item for item in shown if keys is None or item["key"] in keys]
    with db.connect(db.database(paths)) as connection:
        connection.executemany(
            "INSERT INTO alert_reads (person, key, raised_at) VALUES (?, ?, ?) "
            "ON CONFLICT(person, key) DO UPDATE SET raised_at=excluded.raised_at",
            [(subject, item["key"], item["raised_at"]) for item in chosen],
        )


def prune(paths: RuntimePaths | None = None, *, now: datetime | None = None) -> int:
    """Forget alerts closed long ago, and read marks for alerts that no longer exist."""
    path = db.database(paths or RuntimePaths())
    if not path.is_file():
        return 0
    before = _text((now or _now()) - KEPT_AFTER_CLEARING)
    with db.connect(path) as connection:
        removed = connection.execute(
            "DELETE FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at < ?", (before,)
        ).rowcount
        connection.execute("DELETE FROM alert_reads WHERE key NOT IN (SELECT key FROM alerts)")
    return int(removed)


# ------------------------------------------------------------------ each person's choices


def muted(subject: str, paths: RuntimePaths | None = None) -> set[str]:
    saved = records.get(SETTINGS, subject, paths or RuntimePaths())
    return {str(kind) for kind in saved.get("muted", []) if kind in CATEGORIES}


def set_muted(subject: str, kinds: Iterable[str], paths: RuntimePaths | None = None) -> set[str]:
    chosen = sorted({kind for kind in kinds if kind in CATEGORIES})
    records.put(SETTINGS, subject, {"muted": chosen}, paths or RuntimePaths())
    return set(chosen)


# How full a drive gets before it is amber and raises an alert; red is always 95%. Household-wide.
DRIVE_WARNINGS = (75, 85, 90)
DRIVE_WARNING = 85
HOUSEHOLD = "household"


def drive_warning(paths: RuntimePaths | None = None) -> int:
    level = records.get(SETTINGS, HOUSEHOLD, paths or RuntimePaths()).get("drive_warning")
    return level if level in DRIVE_WARNINGS else DRIVE_WARNING


def set_drive_warning(level: int, paths: RuntimePaths | None = None) -> None:
    if level not in DRIVE_WARNINGS:
        raise ValueError(f"choose one of {DRIVE_WARNINGS}")
    records.put(SETTINGS, HOUSEHOLD, {"drive_warning": level}, paths or RuntimePaths())


# ------------------------------------------------------------------ phones and computers


def subscribe(
    subject: str, endpoint: str, p256dh: str, auth: str, device: str, paths: RuntimePaths | None = None
) -> None:
    """Remember a browser's push address for this person (a browser moving to someone else follows them)."""
    with db.connect(db.database(paths or RuntimePaths())) as connection:
        connection.execute(
            "INSERT INTO push_subscriptions (endpoint, person, p256dh, auth, device, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET person=excluded.person, "
            "p256dh=excluded.p256dh, auth=excluded.auth, device=excluded.device, failures=0",
            (endpoint, subject, p256dh, auth, device, _text(_now())),
        )


def unsubscribe(endpoint: str, subject: str | None = None, paths: RuntimePaths | None = None) -> bool:
    """Forget a push address (only this person's, when ``subject`` is given)."""
    with db.connect(db.database(paths or RuntimePaths())) as connection:
        if subject is None:
            cursor = connection.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
        else:
            cursor = connection.execute(
                "DELETE FROM push_subscriptions WHERE endpoint=? AND person=?", (endpoint, subject)
            )
    return cursor.rowcount > 0


def devices(subjects: Iterable[str], paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    wanted = sorted(set(subjects))
    path = db.database(paths or RuntimePaths())
    if not wanted or not path.is_file():
        return []
    marks = ",".join("?" * len(wanted))
    with db.connect(path, readonly=True) as connection:
        rows = connection.execute(
            f"SELECT * FROM push_subscriptions WHERE person IN ({marks}) ORDER BY created_at", wanted
        ).fetchall()
    return [dict(row) for row in rows]


def record_delivery(endpoint: str, ok: bool, paths: RuntimePaths | None = None) -> None:
    with db.connect(db.database(paths or RuntimePaths())) as connection:
        if ok:
            connection.execute(
                "UPDATE push_subscriptions SET last_sent_at=?, failures=0 WHERE endpoint=?", (_text(_now()), endpoint)
            )
        else:
            connection.execute("UPDATE push_subscriptions SET failures=failures+1 WHERE endpoint=?", (endpoint,))
