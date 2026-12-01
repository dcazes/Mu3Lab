"""Sharing files with people outside the household, over Tailscale and Nextcloud links.

An outside person reaches this server, and nothing else on the tailnet, through a Tailscale
share of this one machine (``ctl.sharing.tailscale_share``): an administrator adds them here, makes the
share link in Tailscale's page, and Mu3Lab finds it, sees when they accept it, and withdraws it
when their time is up. They need no Mu3Lab or Nextcloud account.

Anyone in the household can then send them files: Mu3Lab makes a Nextcloud public link as the
person whose file it is (``ctl.sharing.nextcloud_shares``). The link opens only over the tailnet, so only
people this machine is shared with can use it, and it ends on the outside person's end date.

Mu3Lab keeps two lists in its database: the outside people (``PEOPLE``) and the links it made
(``LINKS``). Administrators see the outside people and how many links each has, but not other
people's file names ("admins manage, not snoop").
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.household import guests
from ctl.household.people import PeopleError
from ctl.sharing import nextcloud_shares, tailscale_share
from ctl.sharing.nextcloud_shares import SharingError
from ctl.store import records

SCOPE = "sharing"
PEOPLE = "outside-people"
LINKS = "links"
# 0 means no end date.
DAYS = (1, 7, 30, 0)
DEFAULT_DAYS = 7
MAX_NAME = 80
MAX_ITEMS = 20
_lock = threading.RLock()


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _ends(days: int, start: datetime | None = None) -> str:
    return _stamp((start or _now()) + timedelta(days=days)) if days else ""


def _link_date(expires_at: str) -> str:
    """The day a Nextcloud link ends, for an end time: the day after, so it lasts the whole day."""
    if not expires_at:
        return ""
    return (datetime.fromisoformat(expires_at).date() + timedelta(days=1)).isoformat()


def _people(paths: RuntimePaths) -> dict[str, dict[str, Any]]:
    return {str(key): dict(value) for key, value in records.get(SCOPE, PEOPLE, paths).items()}


def _links(paths: RuntimePaths) -> dict[str, dict[str, Any]]:
    return {str(key): dict(value) for key, value in records.get(SCOPE, LINKS, paths).items()}


def _save_people(value: dict[str, dict[str, Any]], paths: RuntimePaths) -> None:
    records.put(SCOPE, PEOPLE, value, paths)


def _save_links(value: dict[str, dict[str, Any]], paths: RuntimePaths) -> None:
    records.put(SCOPE, LINKS, value, paths)


def expired(person: dict[str, Any], now: datetime | None = None) -> bool:
    try:
        ends = datetime.fromisoformat(str(person.get("expires_at") or ""))
    except ValueError:
        return False
    return ends <= (now or _now())


def state(person: dict[str, Any]) -> str:
    """``needs_invite``: no Tailscale share link yet; ``waiting``: not accepted; ``connected``."""
    invite = person.get("invite") or {}
    if not invite.get("url"):
        return "needs_invite"
    return "connected" if invite.get("accepted_by") else "waiting"


# --------------------------------------------------------------------------- outside people


def _view(person: dict[str, Any], links: dict[str, dict[str, Any]], viewer_uid: str, admin: bool) -> dict[str, Any]:
    invite = person.get("invite") or {}
    theirs = [link for link in links.values() if link.get("person_id") == person["id"]]
    view = {
        "id": person["id"],
        "name": person["name"],
        "state": state(person),
        "accepted_by": str(invite.get("accepted_by") or ""),
        # Sent with every message until they accept, so anyone in the household can send it.
        "invite_url": str(invite.get("url") or "") if state(person) == "waiting" else "",
        "days": int(person.get("days") or 0),
        "expires_at": str(person.get("expires_at") or ""),
        "created": str(person.get("created") or ""),
        "links_from_you": sum(1 for link in theirs if link.get("owner_uid") == viewer_uid),
        # The apps they may sign in to (ctl.household.guests); empty for links only.
        "apps": list(person.get("apps") or []),
    }
    if admin:
        view["links_total"] = len(theirs)
        view["email"] = str(person.get("email") or "")
    return view


def refresh_invites(paths: RuntimePaths | None = None) -> None:
    """Note who accepted their share link, and forget links withdrawn in Tailscale's own page.

    One call to Tailscale, made when someone opens the Sharing page, never on a timer.
    """
    paths = paths or RuntimePaths()
    if not tailscale_share.connected(paths):
        return
    with _lock:
        people = _people(paths)
        shares = {pid: p["invite"] for pid, p in people.items() if (p.get("invite") or {}).get("id")}
        if not shares:
            return
        changed = False
        for pid, share in tailscale_share.refresh(shares).items():
            if share != shares[pid]:
                if share is None:
                    people[pid].pop("invite", None)
                else:
                    people[pid]["invite"] = share
                changed = True
        if changed:
            _save_people(people, paths)


def list_people(viewer_uid: str, admin: bool, paths: RuntimePaths | None = None, *, refresh: bool = True) -> list[dict]:
    paths = paths or RuntimePaths()
    if refresh:
        try:
            refresh_invites(paths)
        except tailscale_share.TailscaleError:
            pass  # the list still shows each invite as last seen
    links = _links(paths)
    found = [_view(person, links, viewer_uid, admin) for person in _people(paths).values() if not expired(person)]
    return sorted(found, key=lambda item: item["name"].casefold())


def _person(person_id: str, paths: RuntimePaths) -> dict[str, Any]:
    person = _people(paths).get(person_id)
    if not person or expired(person):
        raise SharingError("That person is not on the list any more.", 404)
    return person


def add_person(name: str, days: int, actor: str, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Add someone from outside the household; their Tailscale share link is found next."""
    paths = paths or RuntimePaths()
    name = " ".join(str(name or "").split())[:MAX_NAME]
    if not name:
        raise SharingError("Give them a name, so the household knows who they are.", 422)
    if days not in DAYS:
        raise SharingError("Choose 1, 7 or 30 days, or no end date.", 422)
    if not tailscale_share.connected(paths):
        raise SharingError("Connect Tailscale first, in Settings, People, Sharing outside the household.", 409)
    now = _now()
    person: dict[str, Any] = {
        "id": uuid.uuid4().hex[:16],
        "name": name,
        "days": days,
        "expires_at": _ends(days, now),
        "created": _stamp(now),
        "added_by": actor,
    }
    with _lock:
        people = _people(paths)
        people[person["id"]] = person
        _save_people(people, paths)
    return person


def find_invite(person_id: str, paths: RuntimePaths | None = None) -> dict[str, Any] | None:
    """The Tailscale share link made for this person since they were added; None until it exists."""
    paths = paths or RuntimePaths()
    with _lock:
        people = _people(paths)
        person = people.get(person_id)
        if not person or expired(person):
            raise SharingError("That person is not on the list any more.", 404)
        if (person.get("invite") or {}).get("url"):
            return person["invite"]
        taken = {str(p["invite"]["id"]) for p in people.values() if (p.get("invite") or {}).get("id")}
        since = str(person.get("invite_after") or person.get("created") or "")
        found = tailscale_share.newest_unclaimed(taken, after=since)
        if found:
            person["invite"] = found
            _save_people(people, paths)
        return found


def new_invite(person_id: str, paths: RuntimePaths | None = None) -> None:
    """Withdraw this person's share link so a fresh one can be made (one lost or never accepted)."""
    paths = paths or RuntimePaths()
    with _lock:
        people = _people(paths)
        person = people.get(person_id)
        if not person or expired(person):
            raise SharingError("That person is not on the list any more.", 404)
        invite = person.get("invite") or {}
        if invite.get("id"):
            tailscale_share.withdraw(str(invite["id"]))
        person.pop("invite", None)
        person["invite_after"] = _stamp(_now())
        _save_people(people, paths)


def set_days(person_id: str, days: int, paths: RuntimePaths | None = None) -> dict[str, Any]:
    """A new end date, counted from today; every link sent to them moves with it."""
    paths = paths or RuntimePaths()
    if days not in DAYS:
        raise SharingError("Choose 1, 7 or 30 days, or no end date.", 422)
    with _lock:
        people = _people(paths)
        person = people.get(person_id)
        if not person or expired(person):
            raise SharingError("That person is not on the list any more.", 404)
        person["days"], person["expires_at"] = days, _ends(days)
        _save_people(people, paths)
    problems = _move_links(person_id, _link_date(person["expires_at"]), paths)
    if problems:
        raise SharingError(" ".join(problems), 503)
    return person


def _move_links(person_id: str, expires: str, paths: RuntimePaths) -> list[str]:
    links = _links(paths)
    problems = []
    sessions: dict[str, nextcloud_shares.Session] = {}
    for link in links.values():
        if link.get("person_id") != person_id:
            continue
        try:
            session = sessions.get(link["owner_uid"]) or nextcloud_shares.Session(
                link["owner_uid"], link["owner_username"], paths
            )
            sessions[link["owner_uid"]] = session
            session.set_expiry(str(link["id"]), expires)
            link["expires"] = expires
        except SharingError as exc:
            problems.append(f"{link.get('name')}: {exc}")
    with _lock:
        saved = _links(paths)
        for key, link in links.items():
            if key in saved:
                saved[key]["expires"] = link["expires"]
        _save_links(saved, paths)
    return problems


def set_apps(
    person_id: str, email: str, apps: list[str], paths: RuntimePaths | None = None
) -> tuple[dict, dict | None]:
    """Let an outside person sign in to these apps (none: links only); returns their record and, the
    first time, the invite link that lets them choose a password."""
    paths = paths or RuntimePaths()
    with _lock:
        person = _person(person_id, paths)
    try:
        kept, invite = guests.give(person, person["name"], email or str(person.get("email") or ""), apps)
    except PeopleError as exc:
        raise SharingError(str(exc), 422) from exc
    with _lock:
        people = _people(paths)
        people[person_id] = {**people.get(person_id, person), **kept}
        _save_people(people, paths)
        return people[person_id], invite


def app_invite(person_id: str, paths: RuntimePaths | None = None) -> dict[str, Any]:
    paths = paths or RuntimePaths()
    with _lock:
        person = _person(person_id, paths)
    try:
        return guests.new_invite(person)
    except PeopleError as exc:
        raise SharingError(str(exc), 409) from exc


def remove_person(person_id: str, paths: RuntimePaths | None = None) -> None:
    """End someone's access now: their app sign-in, their Tailscale share, then every link sent to them."""
    paths = paths or RuntimePaths()
    with _lock:
        person = _people(paths).get(person_id)
    if not person:
        return
    # First: an app they could sign in to lets them go at once.
    guests.end(person)
    invite = person.get("invite") or {}
    if invite.get("id"):
        # First, and on its own: once withdrawn, no link opens for them even if one is left.
        tailscale_share.withdraw(str(invite["id"]))
    problems = _stop_links(lambda link: link.get("person_id") == person_id, paths)
    with _lock:
        people = _people(paths)
        if problems:
            # Their reach is gone; the links left are retried with the next pass.
            people[person_id] = {**people.get(person_id, person), "invite": {}, "expires_at": _stamp(_now())}
        else:
            people.pop(person_id, None)
        _save_people(people, paths)
    if problems:
        raise SharingError("Their Tailscale share is withdrawn, but some links wait: " + " ".join(problems))


def _stop_links(chosen: Callable[[dict[str, Any]], bool], paths: RuntimePaths) -> list[str]:
    links = _links(paths)
    gone, problems = [], []
    sessions: dict[str, nextcloud_shares.Session] = {}
    for key, link in links.items():
        if not chosen(link):
            continue
        try:
            session = sessions.get(link["owner_uid"]) or nextcloud_shares.Session(
                link["owner_uid"], link["owner_username"], paths
            )
            sessions[link["owner_uid"]] = session
            session.delete_link(str(link["id"]))
            gone.append(key)
        except SharingError as exc:
            problems.append(f"{link.get('name')}: {exc}")
    if gone:
        with _lock:
            saved = _links(paths)
            for key in gone:
                saved.pop(key, None)
            _save_links(saved, paths)
    return problems


# --------------------------------------------------------------------------- links


def _link_view(link: dict[str, Any], people: dict[str, dict[str, Any]]) -> dict[str, Any]:
    person = people.get(str(link.get("person_id")), {})
    return {
        "id": str(link["id"]),
        "person_id": str(link.get("person_id") or ""),
        "person_name": str(person.get("name") or "Someone removed"),
        "name": str(link.get("name") or ""),
        "path": str(link.get("path") or ""),
        "kind": str(link.get("kind") or "file"),
        "mode": str(link.get("mode") or "download"),
        "url": str(link.get("url") or ""),
        "created": str(link.get("created") or ""),
        "expires": str(link.get("expires") or ""),
    }


def my_links(owner_uid: str, username: str, paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """The links this person sent, newest first; ones stopped in Nextcloud itself are forgotten."""
    paths = paths or RuntimePaths()
    links = {key: link for key, link in _links(paths).items() if link.get("owner_uid") == owner_uid}
    if links and nextcloud_shares.connected(owner_uid, paths):
        try:
            live = nextcloud_shares.Session(owner_uid, username, paths).link_ids()
        except SharingError:
            live = None
        if live is not None and any(str(link["id"]) not in live for link in links.values()):
            with _lock:
                saved = _links(paths)
                for key, link in links.items():
                    if str(link["id"]) not in live:
                        saved.pop(key, None)
                _save_links(saved, paths)
            links = {key: link for key, link in links.items() if str(link["id"]) in live}
    people = _people(paths)
    found = [_link_view(link, people) for link in links.values()]
    return sorted(found, key=lambda item: item["created"], reverse=True)


def share(
    owner_uid: str,
    username: str,
    owner_name: str,
    person_id: str,
    items: list[dict[str, str]],
    mode: str,
    paths: RuntimePaths | None = None,
) -> list[dict[str, Any]]:
    """One Nextcloud link per chosen file or folder, made as their owner, ending with the person."""
    paths = paths or RuntimePaths()
    if not items:
        raise SharingError("Choose at least one file or folder.", 422)
    if len(items) > MAX_ITEMS:
        raise SharingError(f"Choose up to {MAX_ITEMS} at once, or put them in one folder and share that.", 422)
    person = _person(person_id, paths)
    if mode == "collect" and any(item.get("kind") != "folder" for item in items):
        raise SharingError("Only a folder can collect files from them.", 422)
    session = nextcloud_shares.Session(owner_uid, username, paths)
    expires = _link_date(str(person.get("expires_at") or ""))
    made = []
    for item in items:
        path = nextcloud_shares.clean_path(str(item.get("path") or ""))
        link = session.create_link(path, mode, expires, f"Mu3Lab: {person['name']}")
        made.append(
            {
                "id": link["id"],
                "owner_uid": owner_uid,
                "owner_username": session.username,
                "person_id": person_id,
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "kind": "folder" if item.get("kind") == "folder" else "file",
                "mode": mode,
                "url": link["url"],
                "created": _stamp(_now()),
                "expires": link["expires"] or expires,
            }
        )
    with _lock:
        saved = _links(paths)
        saved.update({f"{link['owner_uid']}:{link['id']}": link for link in made})
        _save_links(saved, paths)
    people = _people(paths)
    return [_link_view(link, people) for link in made]


def stop_link(owner_uid: str, link_id: str, paths: RuntimePaths | None = None) -> None:
    paths = paths or RuntimePaths()
    key = f"{owner_uid}:{link_id}"
    if key not in _links(paths):
        raise SharingError("That link is not one you sent.", 404)
    problems = _stop_links(lambda link: f"{link.get('owner_uid')}:{link.get('id')}" == key, paths)
    if problems:
        raise SharingError(" ".join(problems))


# --------------------------------------------------------------------------- upkeep


def revoke_owner(subject: str, _username: str = "") -> None:
    """Access revocation target: a removed household member's links stop, and their sharing key goes."""
    paths = RuntimePaths()
    problems = _stop_links(lambda link: link.get("owner_uid") == subject, paths)
    if problems:
        raise SharingError(" ".join(problems))
    nextcloud_shares.forget(subject, paths)


def expire(log: Callable[[str], None], paths: RuntimePaths | None = None) -> int:
    """End everyone whose time is up: their Tailscale share, then their links. Returns how many.

    Reads Mu3Lab's own list; it calls Tailscale and Nextcloud only for someone whose time is up.
    """
    paths = paths or RuntimePaths()
    due = [person for person in _people(paths).values() if expired(person)]
    ended = 0
    for person in due:
        try:
            remove_person(person["id"], paths)
        except (SharingError, PeopleError, tailscale_share.TailscaleError) as exc:
            log(f"{person['name']}'s sharing time is up, but ending it waits: {exc}")
            continue
        log(f"{person['name']}'s sharing time is up: their Tailscale share and links are stopped.")
        ended += 1
    return ended


# --------------------------------------------------------------------------- Tailscale setup


def nextcloud_ports() -> list[str]:
    """What an outside person must reach for files: Nextcloud's HTTPS address."""
    from ctl.catalog.platform_apps import by_capability

    route = by_capability("files_calendar").manifest.route
    return [f"tcp:{route.https_port}"] if route else []


def needed_ports(paths: RuntimePaths | None = None) -> list[str]:
    """What outside people must reach: Nextcloud, plus sign-in and each app any of them was given."""
    given = {app for person in _people(paths or RuntimePaths()).values() for app in person.get("apps") or []}
    found = set(nextcloud_ports()) | set(guests.ports(sorted(given)))
    return sorted(found, key=lambda item: (int(item.split(":")[1]), item))


def tailscale_status(paths: RuntimePaths | None = None) -> dict[str, Any]:
    """Whether Tailscale is connected for sharing, and whether shared users reach only Nextcloud."""
    paths = paths or RuntimePaths()
    status: dict[str, Any] = {
        "connected": tailscale_share.connected(paths),
        "machine_page": tailscale_share.machine_page(),
        "scopes": list(tailscale_share.SCOPE_LABELS),
        "clients_page": tailscale_share.CLIENTS_PAGE,
        "ports": needed_ports(paths),
    }
    if status["connected"]:
        try:
            status["policy"] = tailscale_share.policy_check(status["ports"])
        except tailscale_share.TailscaleError as exc:
            status["error"] = str(exc)
    return status
