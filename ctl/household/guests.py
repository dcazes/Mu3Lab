"""Guests: people outside the household who may sign in to the apps an administrator gave them.

A guest is an outside person (``ctl.sharing.outside_sharing``) with an Authentik account in
``mu3lab-guests`` and one group per app they were given (``mu3lab-app-<id>``). Only apps that opt
in (``guests:`` in their app.yaml: apps where a new sign-in sees nothing private) admit their
group, next to the household's (``ctl.household.authentik_blueprints``). Guests are in neither
household group, so the dashboard, chat, the calendar and the password vault refuse them, and
Mu3Lab's people lists leave them out.

They reach this server through the same Tailscale share as for files; the access rule an
administrator pastes then also needs the given apps' ports (``ports``). Their account ends with
their sharing time, or when an administrator removes them.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from ctl.catalog.platform_apps import by_capability
from ctl.engine.service_state import tailnet_dns_name
from ctl.host.runtime import RuntimePaths
from ctl.household.authentik_blueprints import GUEST_GROUP, app_group
from ctl.household.identity import installed, launch_path
from ctl.household.people import INVITE_HOURS, PeopleError, valid_email
from ctl.integrations.authentik import Authentik, AuthentikError
from ctl.manifest.catalog import App, cached
from ctl.store.secret_file import locked


def _origin(host: str, port: int | None) -> str:
    return f"https://{host}" if port in (None, 443) else f"https://{host}:{port}"


def offered(app: App) -> bool:
    return app.manifest.guests is not None and app.manifest.route is not None


def available(paths: RuntimePaths | None = None) -> list[dict[str, Any]]:
    """Installed apps an administrator can give a guest: what a guest sees there and its address."""
    paths = paths or RuntimePaths()
    host = tailnet_dns_name()
    found = []
    for app in cached().apps:
        if not offered(app) or not installed(app, paths):
            continue
        manifest = app.manifest
        assert manifest.route is not None and manifest.guests is not None
        url = _origin(host, manifest.route.https_port) + launch_path(manifest, paths) if host else ""
        found.append({"id": app.id, "name": manifest.name, "sees": manifest.guests.sees, "url": url})
    return sorted(found, key=lambda item: item["name"].casefold())


def ports(apps: list[str] | tuple[str, ...]) -> list[str]:
    """What a guest must reach on this server, in Tailscale's ``proto:port`` words: Authentik's sign-in,
    then each given app's private address."""
    catalog = cached()
    found: set[str] = set()
    identity = by_capability("identity_provider", catalog).manifest.route
    if apps and identity is not None:
        found.add(f"tcp:{identity.https_port}")
    for app in catalog.apps:
        if app.id in apps and offered(app):
            assert app.manifest.route is not None
            found.add(f"tcp:{app.manifest.route.https_port}")
    return sorted(found, key=lambda item: (int(item.split(":")[1]), item))


def _username(client: Authentik, email: str) -> str:
    base = "guest-" + (re.sub(r"[^a-z0-9._-]", "", email.split("@")[0])[:120] or "guest")
    taken = {user["username"] for user in client.users()}
    name, suffix = base, 1
    while name in taken:
        suffix += 1
        name = f"{base}{suffix}"
    return name


def _invite(client: Authentik, user: dict[str, Any]) -> dict[str, Any]:
    """A one-time link that signs the guest in and asks them to choose a password."""
    identity = by_capability("identity_provider").manifest.route
    host = tailnet_dns_name()
    link = urlsplit(client.recovery_link(user["pk"], INVITE_HOURS))
    origin = _origin(host, identity.https_port if identity else None)
    return {"url": origin + link.path + ("?" + link.query if link.query else ""), "valid_hours": INVITE_HOURS}


def give(guest: dict[str, Any], name: str, email: str, apps: list[str]) -> tuple[dict[str, Any], dict | None]:
    """Let an outside person sign in to exactly ``apps``; returns what to keep and, for a new account,
    their invite link. An empty list keeps the account but lets them into nothing."""
    email = email.strip().lower()
    offered_ids = {app["id"] for app in available()}
    unknown = sorted(set(apps) - offered_ids)
    if unknown:
        raise PeopleError("Choose from the apps listed: " + ", ".join(unknown) + " can't be given to a guest.")
    invite = None
    try:
        with locked(RuntimePaths().runtime / "people.lock"):
            client = Authentik.runtime()
            user = client.user(str(guest.get("username") or "")) if guest.get("username") else None
            if user is None:
                if not valid_email(email):
                    raise PeopleError("Enter the email address they will sign in with.")
                if any(str(item.get("email") or "").lower() == email for item in client.users()):
                    raise PeopleError("Someone with that email already has an account here.")
                user = client.create_user(_username(client, email), name or email, email)
                invite = _invite(client, user)
            elif not user.get("is_active"):
                user = client.update_user(user["pk"], is_active=True)
            client.add_to_group(GUEST_GROUP, user["pk"])
            for app in cached().apps:
                if offered(app):
                    if app.id in apps:
                        client.add_to_group(app_group(app.id), user["pk"])
                    else:
                        client.remove_from_group(app_group(app.id), user["pk"])
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc
    return {
        "email": str(user.get("email") or email),
        "username": str(user["username"]),
        "uid": str(user.get("uid") or ""),
        "apps": sorted(apps),
    }, invite


def new_invite(guest: dict[str, Any]) -> dict[str, Any]:
    """Another invite link, for a guest whose last one ran out."""
    try:
        client = Authentik.runtime()
        user = client.user(str(guest.get("username") or ""))
        if user is None:
            raise PeopleError("This person has no app sign-in yet.")
        return _invite(client, user)
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc


def end(guest: dict[str, Any]) -> None:
    """Their time is up or they were removed: their account stops and every app lets them go."""
    username = str(guest.get("username") or "")
    if not username:
        return
    try:
        client = Authentik.runtime()
        user = client.user(username)
        if user is None:
            return
        if user.get("is_active"):
            client.update_user(user["pk"], is_active=False)
        client.end_sessions(username)
        for app in cached().apps:
            if offered(app):
                client.remove_from_group(app_group(app.id), user["pk"])
    except AuthentikError as exc:
        raise PeopleError(str(exc)) from exc
