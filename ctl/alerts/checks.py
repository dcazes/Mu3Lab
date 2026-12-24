"""What needs a person right now: each check names the alerts that should be open, and ``store.settle``
opens new ones and closes the ones that cleared.

``server`` runs with the worker's upkeep (after events, and hourly); ``apps`` runs after each full
status refresh (every five minutes, sooner while someone watches). Nothing here contacts an app:
the facts come from Mu3Lab's own records, the drives, and ``tailscale status``.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ctl import self_update
from ctl.alerts import push, store
from ctl.alerts.store import Alert
from ctl.backup import backup_service
from ctl.catalog.registry import load
from ctl.drives import libraries, storage
from ctl.engine.service_state import tailscale_status
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_releases
from ctl.status import snapshots
from ctl.status.display import projection
from ctl.store import records
from ctl.store.control_state import ControlState

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
GB = 1000**3
# Under 10% free, or 20 GB on a small drive (as Home's warning): time to make room.
LOW_BYTES = 20 * GB
# An app that stopped by itself is reported once it has stayed down this long (not for a blip).
DOWN_FOR = timedelta(minutes=10)
# The server's Tailscale sign-in ending: every device loses Mu3Lab that day.
KEY_WARNING = timedelta(days=14)
TAILSCALE_MACHINES = "https://login.tailscale.com/admin/machines"
DOWN_SINCE = ("alerts", "apps-down")
RELEASE_CHECKED = ("alerts", "release-checked")
RELEASE_EVERY = timedelta(days=1)

BACKUP_TITLES = {
    "backup-overdue": "Backups are behind",
    "backup-missing": "Nothing is backed up yet",
    "backup-failed": "A backup did not finish",
    "backup-service-stopped": "Backups have stopped",
    "backup-drive-missing": "The backup drive is missing",
}


def _now() -> datetime:
    return datetime.now(UTC)


def _size(count: float) -> str:
    return f"{count / GB:.0f} GB" if count >= 10 * GB else f"{count / GB:.1f} GB"


def _version(tag: str) -> str:
    """A release tag as people say it: "n8n@2.49.9" is 2.49.9."""
    return tag.rpartition("@")[2] or tag


def backups(paths: RuntimePaths) -> list[Alert]:
    """Backups that failed, fell behind, or cannot run. ("Backups are off" is a choice, not an alert.)"""
    return [
        Alert(
            f"backups:{item['key']}",
            "backups",
            "problem",
            BACKUP_TITLES.get(item["key"], "Backups need attention"),
            item["message"],
            "/settings/backups",
        )
        for item in backup_service.attention(paths)
        if item["key"] in BACKUP_TITLES
    ]


def backup_copy(paths: RuntimePaths) -> list[Alert]:
    """The copy of the backups on another machine fell more than a week behind them."""
    from ctl.backup import second_copy

    machine = second_copy.behind(paths)
    if not machine:
        return []
    detail = str(second_copy.settings(paths).get("detail") or "")
    return [
        Alert(
            "backup-copy:behind",
            "backups",
            "problem",
            f"The copy of your backups on {machine} is behind",
            "It is more than a week older than your newest backups, so losing this computer would lose that week. "
            + (f"The last try said: {detail}" if detail else f"Check that {machine} is on."),
            "/settings/backups",
        )
    ]


def machine_backups(paths: RuntimePaths) -> list[Alert]:
    """A machine whose apps' backups fell behind the schedule: one alert naming the machine and its apps.

    The same lateness as Mu3Lab's own backup, judged per source; a machine that is asleep is not
    blamed until the allowed time has passed (it is woken for each scheduled run).
    """
    from ctl.machines import registry

    control = ControlState.runtime(paths)
    if control is None:
        return []
    names = {service.id: service.name for service in load().services}
    found = []
    for machine in registry.all_machines(paths):
        placed = [app for app, machine_id in control.placements().items() if machine_id == machine.id and app in names]
        late = backup_service.late_sources(placed, paths)
        if machine.is_home or not late:
            continue
        found.append(
            Alert(
                f"machine:backup-late:{machine.id}",
                "machines",
                "problem",
                f"{machine.name}'s backups are behind",
                f"The backup of {', '.join(sorted(names[app] for app in late))} is older than it should be. "
                f"Check that {machine.name} is on and that backups are running.",
                f"/settings/machine/{machine.id}",
            )
        )
    return found


def space(paths: RuntimePaths) -> list[Alert]:
    """Drives Mu3Lab can use that are almost full."""
    found = []
    warn_at = store.drive_warning(paths)
    for drive in storage.drives(paths):
        total, free = int(drive.get("size_bytes") or 0), int(drive.get("free_bytes") or 0)
        if drive.get("state") != "ok" or drive.get("new") or total <= 0:
            continue
        if free < max(total * (100 - warn_at) / 100, LOW_BYTES):
            found.append(
                Alert(
                    f"storage:{drive['id']}",
                    "storage",
                    "problem",
                    f"{drive['name']} is almost full",
                    f"{_size(free)} left of {_size(total)}. Installs, updates and backups fail once it is full: "
                    "free up space or move a big library to another drive.",
                    "/settings/storage",
                )
            )
    for library in libraries.catalog(paths):
        if libraries.missing(library, paths):
            found.append(
                Alert(
                    f"storage:library:{library.id}",
                    "storage",
                    "problem",
                    f"{library.title} is on a drive that isn't connected",
                    "Its apps can't start until the drive is back (so nothing is written to the wrong drive). "
                    "Connect the drive, then start them from Apps.",
                    "/settings/storage",
                )
            )
    return found


def removed_data(paths: RuntimePaths) -> list[Alert]:
    """Data an app Mu3Lab no longer offers left behind: told well before it is deleted, so someone can keep it."""
    from ctl.drives import disk_cleanup

    found = []
    for folder, item in records.get(*disk_cleanup.REMOVED, paths).items():
        if item["kept"]:
            continue
        if item["backed_up"]:
            title = f"Old data in {folder} will be deleted on {disk_cleanup.deleted_on(item):%-d %B}"
            body = (
                "Mu3Lab no longer offers the app it belongs to. "
                f"The last backup of it is from {datetime.fromisoformat(item['backed_up']):%-d %B %Y}. "
                "To keep it on this computer, choose Keep under Memory and disk."
            )
        else:
            title = f"An app that is gone left data in {folder}"
            body = (
                "Mu3Lab no longer offers the app it belongs to. No backup holds it, so Mu3Lab won't delete it by "
                "itself. Choose Keep or Delete under Memory and disk."
            )
        found.append(Alert(f"cleanup:{folder}", "storage", "info", title, body, "/settings/system"))
    return found


def updates(paths: RuntimePaths, root: Path = ROOT) -> list[Alert]:
    """New releases of installed apps, as Mu3Lab last saw them (nothing is fetched here)."""
    found = []
    control = ControlState.runtime(paths)
    for service in load().services:
        installation = control.app_installation(service.id) if control else None
        if not installation or installation.get("state") == "not_installed" or not app_releases.updatable(service):
            continue
        if control and service.id in control.lost_apps():  # its machine is gone: nothing to update
            continue
        release = app_releases.status(service, root, paths)
        if not release["update_available"] or release["files_only"]:
            continue
        found.append(
            Alert(
                f"updates:{service.id}",
                "updates",
                "info",
                f"{service.name} {_version(release['approved_version'])} is ready",
                f"An update for {service.name} is ready to install from its page in Apps.",
                f"/apps/{service.id}",
            )
        )
    return found


def release(root: Path = ROOT) -> list[Alert]:
    """A newer Mu3Lab release (this asks GitHub for its tags, so ``server`` runs it once a day)."""
    if not self_update.status(root).get("available"):
        return []
    return [
        Alert(
            "release:mu3lab",
            "updates",
            "info",
            "A Mu3Lab update is ready",
            "Install it from the menu under your name: Update.",
            "/",
        )
    ]


def network(run: Callable[..., object] | None = None) -> list[Alert]:
    """The server's Tailscale key running out, which cuts every device off from Mu3Lab."""
    status = tailscale_status(run=run) if run else tailscale_status()
    expiry = str(status.get("key_expiry") or "")
    if not expiry:
        return []
    try:
        ends = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    except ValueError:
        return []
    left = ends - _now()
    if left > KEY_WARNING:
        return []
    when = ends.strftime("%-d %B %Y")
    return [
        Alert(
            "network:tailscale-key",
            "network",
            "problem",
            "The server's Tailscale sign-in is ending"
            if left.total_seconds() > 0
            else "The server's Tailscale sign-in has ended",
            f"It ends on {when}; then no device can reach Mu3Lab until someone signs the server in again. In "
            "Tailscale's admin console, open Machines, this server's ⋯ menu, and choose Disable key expiry.",
            TAILSCALE_MACHINES,
        )
    ]


def server(paths: RuntimePaths | None = None) -> None:
    """Every upkeep check, each on its own so one failing never hides the others."""
    paths = paths or RuntimePaths()
    checks: list[tuple[str, Callable[[], list[Alert]]]] = [
        ("backups:", lambda: backups(paths)),
        ("machine:backup-late:", lambda: machine_backups(paths)),
        ("backup-copy:", lambda: backup_copy(paths)),
        ("storage:", lambda: space(paths)),
        ("cleanup:", lambda: removed_data(paths)),
        ("updates:", lambda: updates(paths)),
        ("network:", network),
    ]
    checked = str(records.get(*RELEASE_CHECKED, paths).get("at") or "")
    if not checked or _now() - datetime.fromisoformat(checked) >= RELEASE_EVERY:
        records.put(*RELEASE_CHECKED, {"at": _now().isoformat(timespec="seconds")}, paths)
        checks.append(("release:", release))
    for prefix, check in checks:
        try:
            push.deliver(store.settle(prefix, check(), paths), paths)
        except Exception as exc:  # a check that cannot read its facts now keeps its alerts as they are
            log.warning(f"Mu3Lab could not check {prefix.rstrip(':')} for alerts: {type(exc).__name__}: {exc}")
    store.prune(paths)


def apps(paths: RuntimePaths | None = None, *, now: datetime | None = None) -> None:
    """Apps that stopped by themselves and stayed down: not stopped by someone, not being changed."""
    paths = paths or RuntimePaths()
    now = now or _now()
    control = ControlState.runtime(paths)
    names = {service.id: service.name for service in load().services}
    down_since = records.get(*DOWN_SINCE, paths)
    still: dict[str, str] = {}
    wanted = []
    for app_id, item in snapshots.read(paths).items():
        installation = control.app_installation(app_id) if control else None
        if not installation or installation.get("state") == "not_installed":
            continue
        if projection(item)["display_state"] != "needs_attention":
            continue
        since = down_since.get(app_id) or now.isoformat(timespec="seconds")
        still[app_id] = since
        if now - datetime.fromisoformat(since) < DOWN_FOR:
            continue
        name = names.get(app_id, app_id)
        reason = str(item.get("detail") or "").strip()
        wanted.append(
            Alert(
                f"apps:{app_id}",
                "apps",
                "problem",
                f"{name} has stopped working",
                (f"{reason}. " if reason else "") + "Open its page in Apps to see what happened and restart it.",
                f"/apps/{app_id}",
            )
        )
    if still != down_since:
        records.put(*DOWN_SINCE, still, paths)
    push.deliver(store.settle("apps:", wanted, paths), paths)


def tell(subject: str, key: str, title: str, body: str, link: str = "", paths: RuntimePaths | None = None) -> None:
    """Something one person should hear about once, such as their import finishing."""
    paths = paths or RuntimePaths()
    alert = Alert(f"personal:{subject}:{key}", "personal", "info", title, body, link, store.person_audience(subject))
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    # A one-off message: listed as done straight away, so it never waits to be "cleared".
    store.resolve([alert.key], paths)


def app_moved(
    app_id: str, app_name: str, machine_name: str, port_changes: tuple[str, ...], paths: RuntimePaths | None = None
) -> None:
    """Tell the administrators once that an app now runs on another machine, and what that changes at home."""
    paths = paths or RuntimePaths()
    body = f"{app_name} now runs on {machine_name}."
    if port_changes:
        body += " Devices on the home network use a new address: " + "; ".join(port_changes) + "."
    alert = Alert(f"machines:moved:{app_id}", "machines", "info", f"{app_name} moved", body, f"/apps/{app_id}")
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    store.resolve([alert.key], paths)  # a one-off message: listed as done straight away


def machine_joined(machine_id: str, name: str, paths: RuntimePaths | None = None) -> None:
    """Tell the administrators once that a computer finished joining."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machines:joined:{machine_id}",
        "machines",
        "info",
        f"{name} joined Mu3Lab",
        f"{name} is connected. Finish in the dashboard: Settings, then Machines.",
        "/settings/machines",
    )
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    store.resolve([alert.key], paths)  # a one-off message: listed as done straight away


def turn_off_cancelled(home_name: str, paths: RuntimePaths | None = None) -> None:
    """A turn-off waited for home to move first, and the move didn't happen: nothing was turned off (plan 16.11)."""
    paths = paths or RuntimePaths()
    alert = Alert(
        "machines:turn-off-cancelled",
        "machines",
        "problem",
        "Turn off was cancelled",
        f"Mu3Lab's home couldn't move first, so nothing was turned off. {home_name} is still the home machine.",
        "/settings/machines",
    )
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    store.resolve([alert.key], paths)


def standing_in(machine_id: str, name: str, home_name: str, paths: RuntimePaths | None = None) -> None:
    """Tell the administrators once that another machine serves Mu3Lab while the home machine is off (plan 16.7)."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machines:stand-in:{machine_id}",
        "machines",
        "info",
        f"{name} is serving Mu3Lab while {home_name} is off",
        f"Sign-in, the vault and the dashboard run on {name} from what it last had. When both "
        f"are on again, the changes on each are combined.",
        "/settings/machines",
    )
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    store.resolve([alert.key], paths)


def synced(machine_id: str, name: str, home_name: str, result: dict, paths: RuntimePaths | None = None) -> None:
    """Two machines that served Mu3Lab apart met: say what was decided, or ask what only a person can (plan 16.16)."""
    paths = paths or RuntimePaths()
    asking, state = f"machines:sync-question:{machine_id}", result["state"]
    told = " ".join(result.get("told") or [])
    if state == "needs_answer":
        people = ", ".join(person["email"] for person in result["people"])
        body = f"The vault changed on both in a way only you can settle, for {people}. Until then {name} keeps its own."
        alert = Alert(
            asking, "machines", "problem", f"Choose which vault password to keep: {home_name} or {name}", body
        )
    elif state == "failed":
        body = f"Nothing was lost: {name} keeps its own version, and it is tried again. {result.get('error', '')}"
        alert = Alert(
            f"machines:sync:{machine_id}", "machines", "problem", f"{name}'s changes aren't combined yet", body
        )
    else:
        body = told or f"What changed on {name} while it served Mu3Lab by itself is on {home_name} too now."
        alert = Alert(
            f"machines:synced:{machine_id}", "machines", "info", f"{home_name} and {name} are in step again", body
        )
    alert = dataclasses.replace(alert, link="/settings/machines")
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    if state == "done":
        store.resolve([asking, f"machines:sync:{machine_id}", alert.key], paths)


def came_back_diverged(
    machine_id: str, name: str, home_name: str, folder: str, paths: RuntimePaths | None = None
) -> None:
    """The usual home came back after another stood in: its own later changes were kept aside, not merged."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machines:diverged:{machine_id}:{folder}",
        "machines",
        "info",
        f"{name} came back after {home_name} stood in",
        f"Changes {name} had that weren't in {home_name}'s copy were kept aside on {name} in {folder}, not merged.",
        "/settings/machines",
    )
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)


def home_moved(machine_id: str, name: str, paths: RuntimePaths | None = None) -> None:
    """Tell the administrators once that Mu3Lab's home is now another machine."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machines:home-moved:{machine_id}",
        "machines",
        "info",
        f"Mu3Lab's home is now {name}",
        f"Mu3Lab now runs from {name}. The old home machine is an ordinary machine now.",
        "/settings/machines",
    )
    fresh = [alert] if store.raise_alert(alert, paths) else []
    push.deliver(fresh, paths)
    store.resolve([alert.key], paths)  # a one-off message: listed as done straight away


def wake_requested(
    machine_id: str, machine: str, uid: str, person: str, app_id: str, app: str, paths: RuntimePaths | None = None
) -> None:
    """Tell the administrators that a person wants a sleeping computer on. It stays until the computer wakes."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machine:wake-request:{machine_id}:{uid}",
        "machines",
        "info",
        f"{person} wants {machine} on",
        f"{person} wants {machine} on to use {app}." if app else f"{person} asked for {machine} to be woken.",
        f"/asleep/{machine_id}" + (f"?app={app_id}" if app_id else ""),
    )
    push.deliver([alert] if store.raise_alert(alert, paths) else [], paths)


MACHINE_TROUBLE = {
    # kind: (title, what it means), both said about "{machine}"
    "offline": ("{machine} isn't answering", "It isn't asleep, so it may be switched off, unplugged or stuck."),
    "wake-failed": (
        "{machine} didn't wake",
        "It may be switched off at the wall, or Wake-on-LAN is off in its BIOS settings.",
    ),
    "sleep-refused": (
        "{machine} keeps refusing to sleep",
        "It turned down the request to sleep three times today, so Mu3Lab leaves it on until tomorrow.",
    ),
    "version": (
        "{machine} needs updating",
        "It runs a different Mu3Lab than the home machine, so apps can't be sent to it until it is updated.",
    ),
}


def machine_trouble(kind: str, machine_id: str, machine: str, paths: RuntimePaths | None = None) -> None:
    """Tell the administrators a computer needs a look (``MACHINE_TROUBLE``); it stays until ``machine_fine``."""
    title, body = MACHINE_TROUBLE[kind]
    alert = Alert(
        f"machine:{kind}:{machine_id}",
        "machines",
        "problem",
        title.format(machine=machine),
        body,
        f"/settings/machine/{machine_id}",
    )
    push.deliver([alert] if store.raise_alert(alert, paths) else [], paths)


def machine_fine(kind: str, machine_id: str, paths: RuntimePaths | None = None) -> None:
    """Close the alert ``machine_trouble`` opened."""
    store.resolve([f"machine:{kind}:{machine_id}"], paths)


def machine_gone(machine_id: str, paths: RuntimePaths | None = None) -> None:
    """Close every alert about a computer that was removed or forgotten."""
    keys = [f"machine:{kind}:{machine_id}" for kind in (*MACHINE_TROUBLE, "backup-late")]
    store.resolve(keys, paths)


def machine_awake(
    machine_id: str, machine: str, uid: str, app_id: str, app: str, paths: RuntimePaths | None = None
) -> None:
    """Tell a person their computer is awake, and close the administrators' "wants it on" alert for them."""
    paths = paths or RuntimePaths()
    alert = Alert(
        f"machine:awake:{machine_id}:{uid}",
        "personal",
        "info",
        f"{machine} is awake",
        f"{app} is ready." if app else f"{machine} is ready to use.",
        f"/apps/{app_id}" if app_id else "/",
        store.person_audience(uid),
    )
    push.deliver([alert] if store.raise_alert(alert, paths) else [], paths)
    store.resolve([alert.key, f"machine:wake-request:{machine_id}:{uid}"], paths)  # a one-off message: done at once
