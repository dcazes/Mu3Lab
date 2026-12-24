"""Household accounts through Authentik's REST API; people choose their own passwords."""

from __future__ import annotations

import copy
import re
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from ctl.host.runtime import RuntimePaths
from ctl.household import access
from ctl.integrations.authentik import Authentik, AuthentikError
from ctl.status import signals
from ctl.store.secret_file import locked

ADMIN_GROUP = "mu3lab-operators"
MEMBER_GROUP = "mu3lab-household"
SUPERUSER_GROUP = "authentik Admins"
ROLES = {"admin": ADMIN_GROUP, "member": MEMBER_GROUP}
INVITE_HOURS = 24
_EMAIL = re.compile(r"^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+$")


class PeopleError(ValueError):
    """An actionable account-management refusal."""


def valid_email(email: str) -> bool:
    return bool(_EMAIL.fullmatch(email)) and len(email) <= 254


def _group_names(user: dict[str, Any]) -> set[str]:
    return {str(group["name"]) for group in (user.get("groups_obj") or []) if isinstance(group, dict)}


def _role(user: dict[str, Any]) -> str:
    names = _group_names(user)
    if names & {ADMIN_GROUP, SUPERUSER_GROUP}:
        return "admin"
    return "member" if MEMBER_GROUP in names else ""


def _view(user: dict[str, Any], held: dict[str, Any] | None = None) -> dict[str, Any]:
    """One person as the dashboard shows them; Mu3Lab's pending changes take precedence."""
    role = _role(user)
    if held and held["kind"] == "demoted" and role == "admin":
        role = "member"
    view = {
        "username": user["username"],
        "uid": user["uid"],
        "name": user["name"],
        "email": user["email"],
        "role": role,
        "active": bool(user["is_active"]) and not (held and held["kind"] == "deactivated"),
        "last_login": user.get("last_login") or "",
    }
    progress = access.summary(held)
    if progress:
        view["access"] = progress
    return view


def _effective_admin(user: dict[str, Any], held: dict[str, dict[str, Any]]) -> bool:
    return bool(user["is_active"]) and _role(user) == "admin" and str(user["uid"]) not in held


def _people(users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (user for user in users if _role(user) and not user["username"].startswith("ak-")),
        key=lambda user: (user["name"], user["username"]),
    )


# One pass of the worker's upkeep asks who the household is from many places within seconds: each
# chat app's assistants, each shared connector's rights, the alerts. With ``reuse_readings`` on (the
# worker turns it on) one reading of Authentik answers them all for a minute, and a change made
# through Mu3Lab (``signals.household_changed``) is read again at once. The dashboard's own process
# leaves it off, so the People page and every sign-in decision there always read Authentik live.
READING_FRESH = 60
_reading_lock = threading.Lock()
_reading: dict[str, Any] = {"on": False, "at": 0.0, "users": None}


def reuse_readings(on: bool = True) -> None:
    """Let this process reuse one reading of Authentik's users for ``READING_FRESH`` seconds."""
    with _reading_lock:
        _reading.update(on=on, at=0.0, users=None)


def _household_users() -> list[dict[str, Any]]:
    """Every Authentik user with their groups, reused as ``reuse_readings`` allows."""
    with _reading_lock:
        if not _reading["on"]:
            return Authentik.runtime().users()
        now = time.time()
        fetched, cached = _reading["at"], _reading["users"]
        if cached is not None and now - fetched < READING_FRESH and signals.household_changed_at() < fetched:
            return copy.deepcopy(cached)
        users = Authentik.runtime().users()
        _reading.update(at=now, users=users)
        return copy.deepcopy(users)


def _set_role(client: Authentik, user: dict[str, Any], role: str) -> dict[str, Any]:
    # Add first so an API error cannot remove the person's last membership.
    client.add_to_group(ROLES[role], user["pk"])
    removed = {ADMIN_GROUP, MEMBER_GROUP} - {ROLES[role]}
    if role != "admin":
        removed.add(SUPERUSER_GROUP)
    for group in sorted(removed):
        client.remove_from_group(group, user["pk"])
    return client.user(user["username"]) or user


def _invite(client: Authentik, user: dict[str, Any], origin: str) -> dict[str, Any]:
    link = urlsplit(client.recovery_link(user["pk"], INVITE_HOURS))
    # The recovery API is called on loopback; invite recipients need the private HTTPS origin.
    return {
        "invite": {
            "url": origin.rstrip("/") + link.path + ("?" + link.query if link.query else ""),
            "valid_hours": INVITE_HOURS,
        }
    }


def list_people() -> list[dict[str, Any]]:
    try:
        held = access.holds()
        return [_view(user, held.get(str(user["uid"]))) for user in _people(_household_users())]
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc


# Background upkeep (app accounts, vault logins) reuses one reading of the household for a while.
UPKEEP_FRESH = 300  # while someone uses Mu3Lab: a person who just accepted an invitation is using it
UPKEEP_FRESH_IDLE = 3600  # otherwise: catches changes made in Authentik's own screens
_upkeep_lock = threading.Lock()
_upkeep: dict[str, Any] = {"at": 0.0, "people": None}


def people_for_upkeep() -> list[dict[str, Any]]:
    """The household, for the worker's upkeep: read from Authentik again once a change made through
    Mu3Lab is recorded, else every 5 minutes while someone uses Mu3Lab and hourly while nobody does."""
    with _upkeep_lock:
        now = time.time()
        fetched, cached = _upkeep["at"], _upkeep["people"]
        fresh = now - fetched < signals.every(UPKEEP_FRESH, UPKEEP_FRESH_IDLE)
        if cached is not None and fresh and signals.household_changed_at() < fetched:
            return list(cached)
        people = list_people()
        _upkeep.update(at=now, people=people)
        return list(people)


def add_person(name: str, email: str, role: str, authentik_origin: str) -> dict[str, Any]:
    name, email = name.strip()[:150], email.strip().lower()
    if not valid_email(email):
        raise PeopleError("Enter a valid email address.")
    if role not in ROLES:
        raise PeopleError("Choose member or admin.")
    try:
        with locked(RuntimePaths().runtime / "people.lock"):
            client = Authentik.runtime()
            users = client.users()
            if any(str(user.get("email", "")).lower() == email for user in users):
                raise PeopleError("Someone with that email already has an account.")
            base = re.sub(r"[^a-z0-9._-]", "", email.split("@")[0])[:140] or "member"
            username, suffix = base, 1
            usernames = {user["username"] for user in users}
            while username in usernames:
                suffix += 1
                username = f"{base}{suffix}"
            user = client.create_user(username, name or username, email)
            user = _set_role(client, user, role)
            return {"person": _view(user), **_invite(client, user, authentik_origin)}
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc
    finally:
        # Recorded once Authentik has the change: the worker then reads the household again and
        # matches app accounts and vault logins to it (``people_for_upkeep``).
        signals.household_changed()


def change(username: str, action: str, authentik_origin: str, role: str = "", actor: str = "") -> dict[str, Any]:
    """Apply one account change.

    Deactivation and demotion are recorded as an access hold first, so Mu3Lab
    denies the old access at once; each revocation (Authentik included) then
    runs as a retried task. A failed Authentik call leaves its task pending
    instead of failing the change.
    """
    if action not in {"role", "invite", "deactivate", "reactivate"} or not username or len(username) > 150:
        raise PeopleError("Unsupported change.")
    if action == "role" and role not in ROLES:
        raise PeopleError("Choose member or admin.")
    try:
        with locked(RuntimePaths().runtime / "people.lock"):
            client = Authentik.runtime()
            users = _people(client.users())
            user = next((person for person in users if person["username"] == username), None)
            if user is None:
                raise PeopleError("That person is not part of this Mu3Lab.")
            held = access.holds()
            uid = str(user["uid"])
            removing_admin = action == "deactivate" or (action == "role" and role != "admin")
            if (
                removing_admin
                and _effective_admin(user, held)
                and not any(other["pk"] != user["pk"] and _effective_admin(other, held) for other in users)
            ):
                raise PeopleError("Mu3Lab needs at least one administrator.")
            if removing_admin and username == "akadmin":
                # The automated-install API token belongs to this account. Disabling
                # it or dropping its privileges would also disable account management.
                raise PeopleError(
                    "The installation administrator must stay active to keep Mu3Lab's sign-in management working."
                )
            if action == "invite":
                return _invite(client, user, authentik_origin)
            if action == "deactivate":
                access.record(uid, username, "deactivated", actor)
                return {"person": _view(user, access.holds().get(uid))}
            if action == "reactivate":
                previous = held.get(uid) or {}
                unfinished_demotion = any(
                    task["target"] == "authentik_role" and task["state"] == "pending"
                    for task in previous.get("tasks", [])
                )
                access.release(uid, ("deactivated",))
                if unfinished_demotion:
                    # Reactivation must not hand back an administrator role whose removal never finished.
                    access.record(uid, username, "demoted", actor)
                user = client.update_user(user["pk"], is_active=True)
                return {"person": _view(user, access.holds().get(uid))}
            if role == "admin":
                access.release(uid, ("demoted",))
                user = _set_role(client, user, role)
                return {"person": _view(user, access.holds().get(uid))}
            if _role(user) == "admin":
                access.record(uid, username, "demoted", actor)
            try:
                user = _set_role(client, user, role)
            except AuthentikError:
                if uid not in access.holds():
                    raise
                # The hold denies administration now; the retried task finishes the group change.
            return {"person": _view(user, access.holds().get(uid))}
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc
    finally:
        signals.household_changed()  # once Authentik has the change, as in ``add_person``


def delete_person(username: str) -> None:
    """Delete someone's sign-in for good: only someone already removed, never the installation
    administrator. Their data in the apps is deleted beforehand (ctl/household/departures.py)."""
    try:
        with locked(RuntimePaths().runtime / "people.lock"):
            client = Authentik.runtime()
            user = next((item for item in _people(client.users()) if item["username"] == username), None)
            if user is None:
                return
            if username == "akadmin":
                raise PeopleError("The installation administrator can't be deleted.")
            removed = (access.holds().get(str(user["uid"])) or {}).get("kind") == "deactivated"
            if user["is_active"] and not removed:
                raise PeopleError("Remove them from the household first.")
            client.delete_user(user["pk"])
            access.release(str(user["uid"]), ("deactivated", "demoted"))
            from ctl.calendars import local_calendar

            local_calendar.forget(str(user["uid"]))
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc
    finally:
        signals.household_changed()


def operator_subjects() -> set[str]:
    """Only current active Authentik operators may receive shared connector credentials."""
    try:
        held = access.holds()
        return {
            str(user["uid"])
            for user in _household_users()
            if user.get("is_active") and _role(user) == "admin" and str(user["uid"]) not in held
        }
    except AuthentikError:
        raise PeopleError("Current operator membership could not be verified.") from None


def chat_people() -> dict[str, dict[str, Any]]:
    """Every active person by Authentik ID: their email and whether they may use shared app connectors."""
    try:
        held = access.holds()
        return {
            str(user["uid"]): {
                "email": str(user.get("email") or "").strip().lower(),
                "operator": _role(user) == "admin" and str(user["uid"]) not in held,
            }
            for user in _household_users()
            if user.get("is_active") and _role(user)
        }
    except AuthentikError:
        raise PeopleError("Current household membership could not be verified.") from None


def owner_identity() -> dict[str, str] | None:
    """The one Mu3Lab operator on a new install, for core apps that create the owner's account."""
    try:
        operators = [
            user
            for user in _household_users()
            if user.get("is_active")
            and _role(user) == "admin"
            and user.get("email")
            and not user["username"].startswith("ak-")
        ]
    except AuthentikError:
        return None
    if len(operators) != 1:
        return None
    user = operators[0]
    return {
        "owner_uid": str(user["uid"]),
        "email": str(user["email"]).strip().lower(),
        "username": str(user.get("username") or ""),
        "display_name": str(user.get("name") or user.get("username") or ""),
    }
