"""Audiobookshelf is set up only through its API, never from settings.

On a new server Mu3Lab creates the root account under the owner's Authentik
username (with a generated password nobody uses), creates the Audiobooks
and Podcasts libraries, and switches sign-in to Authentik alone. The
owner's first OpenID sign-in then links to that root account by username;
everyone else is registered on first sign-in with the role Authentik's
``abs_roles`` claim names.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ctl.chat.mcp_registry import credential_path
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.engine.loopback import LoopbackError, request
from ctl.store import onboarding as onboarding_state
from ctl.store.env_secrets import read_runtime_env

BASE_PATH = "/audiobookshelf"  # the image's default router base path
LIBRARIES = (
    {"name": "Audiobooks", "mediaType": "book", "icon": "audiobookshelf", "folders": [{"fullPath": "/audiobooks"}]},
    {"name": "Podcasts", "mediaType": "podcast", "icon": "podcast", "folders": [{"fullPath": "/podcasts"}]},
)


def openid_settings(host: str, app_id: str, client_id: str, client_secret: str) -> dict[str, Any]:
    """Authentik's endpoints for this app, plus Mu3Lab's sign-in policy."""
    issuer = f"https://{host}/application/o/mu3lab-{app_id}/"
    return {
        "authOpenIDIssuerURL": issuer,
        "authOpenIDAuthorizationURL": f"https://{host}/application/o/authorize/",
        "authOpenIDTokenURL": f"https://{host}/application/o/token/",
        "authOpenIDUserInfoURL": f"https://{host}/application/o/userinfo/",
        "authOpenIDJwksURL": issuer + "jwks/",
        "authOpenIDLogoutURL": issuer + "end-session/",
        "authOpenIDClientID": client_id,
        "authOpenIDClientSecret": client_secret,
        "authOpenIDTokenSigningAlgorithm": "RS256",
        "authOpenIDButtonText": "Sign in with Mu3Lab",
        "authOpenIDAutoLaunch": True,
        "authOpenIDAutoRegister": True,
        # The root account carries the owner's Authentik username.
        "authOpenIDMatchExistingBy": "username",
        # The phone apps finish sign-in here; the server itself redirects to them.
        "authOpenIDMobileRedirectURIs": ["audiobookshelf://oauth"],
        "authOpenIDGroupClaim": "abs_roles",
        # The web app lives under /audiobookshelf; sign-in returns there.
        "authOpenIDSubfolderForRedirectURLs": BASE_PATH,
        "authActiveAuthMethods": ["openid"],
    }


LISTENED = "listening.json"  # how far they got in each book or episode, and their bookmarks
CONNECTOR = "audiobookshelf-adapter"  # its key is the root account's (the installing owner)
KEY_ENV = "ABS_API_KEY"


def _abs(port: int, key: str, path: str, method: str = "GET", data: Any = None) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{BASE_PATH}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        method=method,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Audiobookshelf refused {method} {path.split('?')[0]}: {exc}") from exc
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _root_key() -> str:
    key = read_runtime_env(credential_path(CONNECTOR)).get(KEY_ENV, "")
    if not key:
        raise RuntimeError("Mu3Lab's Audiobookshelf key isn't there yet.")
    return key


def _abs_user(port: int, root: str, username: str, email: str) -> dict[str, Any] | None:
    users = (_abs(port, root, "/api/users") or {}).get("users") or []
    wanted = {username.casefold(), email.casefold()}
    return next(
        (
            user
            for user in users
            if str(user.get("username") or "").casefold() in wanted or str(user.get("email") or "").casefold() in wanted
        ),
        None,
    )


@contextmanager
def _as(port: int, root: str, user_id: str) -> Iterator[str]:
    """A short-lived API key of theirs, made by the root account and deleted after."""
    made = _abs(port, root, "/api/api-keys", "POST", {"name": "Mu3Lab export", "userId": user_id, "isActive": True})
    found = (made or {}).get("apiKey") or {}
    if not found.get("apiKey"):
        raise RuntimeError("Audiobookshelf didn't make a key for them.")
    try:
        yield str(found["apiKey"])
    finally:
        _abs(port, root, f"/api/api-keys/{found['id']}", "DELETE")


def _paths(port: int, key: str) -> dict[str, str]:
    """Every book and podcast by folder, as {path: id}: an item is found again by where it is."""
    found = {}
    for library in (_abs(port, key, "/api/libraries") or {}).get("libraries") or []:
        reply = _abs(port, key, f"/api/libraries/{library['id']}/items?limit=0") or {}
        for item in reply.get("results") or []:
            found[str(item.get("path") or "")] = item["id"]
    return found


class Hooks(AppHooks):
    person_data = "How far they got in each book and podcast, and their bookmarks"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        port = ctx.app.manifest.service.local_port
        root = _root_key()
        user = _abs_user(port, root, person["username"], person["email"])
        if user is None:
            return "They had no Audiobookshelf account."
        with _as(port, root, user["id"]) as key:
            me = _abs(port, key, "/api/me") or {}
            where = {item_id: path for path, item_id in _paths(port, key).items()}
        progress = [
            {
                "path": where.get(item["libraryItemId"], ""),
                "episode": item.get("episodeId") or "",
                "current_time": item.get("currentTime") or 0,
                "duration": item.get("duration") or 0,
                "progress": item.get("progress") or 0,
                "finished": bool(item.get("isFinished")),
            }
            for item in me.get("mediaProgress") or []
        ]
        bookmarks = [
            {
                "path": where.get(item["libraryItemId"], ""),
                "time": item.get("time") or 0,
                "title": item.get("title") or "",
            }
            for item in me.get("bookmarks") or []
        ]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / LISTENED).write_text(json.dumps({"progress": progress, "bookmarks": bookmarks}, indent=2))
        return f"{len(progress)} books or episodes started and {len(bookmarks)} bookmarks."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        port = ctx.app.manifest.service.local_port
        root = _root_key()
        user = _abs_user(port, root, person["username"], person["email"])
        if user is None:
            return "They had no Audiobookshelf account."
        _abs(port, root, f"/api/users/{user['id']}", "DELETE")
        return "Their Audiobookshelf account, progress and bookmarks are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / LISTENED).is_file():
            return "There was nothing of theirs in Audiobookshelf."
        saved = json.loads((folder / LISTENED).read_text())
        port = ctx.app.manifest.service.local_port
        root = _root_key()
        user = _abs_user(port, root, person["username"], person["email"])
        if user is None:
            raise NotYet("They haven't opened Audiobookshelf yet.")
        with _as(port, root, user["id"]) as key:
            items = _paths(port, key)
            # An update near an item's end would mark it finished (Audiobookshelf's own rule), so what
            # went back already (an earlier try) is left alone.
            started = {
                (entry.get("libraryItemId"), entry.get("episodeId") or "")
                for entry in (_abs(port, key, "/api/me") or {}).get("mediaProgress") or []
            }
            marked = 0
            for item in saved.get("progress") or []:
                found = items.get(item["path"])
                if not found or (found, item["episode"]) in started:
                    continue
                target = f"/api/me/progress/{found}" + (f"/{item['episode']}" if item["episode"] else "")
                body = {
                    key_: item[name]
                    for name, key_ in (
                        ("current_time", "currentTime"),
                        ("duration", "duration"),
                        ("progress", "progress"),
                        ("finished", "isFinished"),
                    )
                }
                body["markAsFinishedTimeRemaining"] = 0  # only what was saved says whether it was finished
                _abs(port, key, target, "PATCH", body)
                marked += 1
            have = {
                (mark.get("libraryItemId"), mark.get("time"))
                for mark in (_abs(port, key, "/api/me") or {}).get("bookmarks") or []
            }
            for mark in saved.get("bookmarks") or []:
                found = items.get(mark["path"])
                if found and (found, mark["time"]) not in have:
                    _abs(
                        port,
                        key,
                        f"/api/me/item/{found}/bookmark",
                        "POST",
                        {"time": mark["time"], "title": mark["title"]},
                    )
        return f"{marked} books or episodes and their bookmarks are back."

    def bootstrap_account(self, ctx: HookContext) -> str:
        assert ctx.owner is not None and ctx.facts is not None
        port = ctx.app.manifest.service.local_port
        paths = ctx.facts.paths
        oidc = ctx.app.manifest.sign_in.oidc
        assert oidc is not None
        env = ctx.env()
        try:
            status = request(port, "/status")
            if status.get("isInit") and status.get("authMethods") == ["openid"]:
                return "Existing Audiobookshelf kept; Open uses Authentik."
            login = onboarding_state.prepare_login(ctx.app.id, paths)
            username = ctx.owner["username"]
            if not status.get("isInit"):
                root = {"newRoot": {"username": username, "password": login["password"]}}
                request(port, "/init", method="POST", data=root, json_reply=False)
            # A retry after an interrupted install resumes with the password saved before /init.
            try:
                auth = request(
                    port, "/login", method="POST", data={"username": username, "password": login["password"]}
                )
            except LoopbackError:
                ctx.fail(
                    "account_bootstrap",
                    "account_provisioning_failed",
                    "This Audiobookshelf data has an owner Mu3Lab did not create; it can only set up a new server.",
                )
                raise
            user = auth.get("user") or {}
            token = user.get("accessToken") or user.get("token") or ""
            if not token or user.get("type") != "root":
                ctx.fail(
                    "account_bootstrap", "account_provisioning_failed", "Audiobookshelf did not confirm its owner."
                )
            listed = request(port, "/api/libraries", token=token) or {}
            existing = {item.get("name") for item in listed.get("libraries", [])}
            for library in LIBRARIES:
                if library["name"] not in existing:
                    request(port, "/api/libraries", method="POST", data=library, token=token)
            settings = openid_settings(
                ctx.facts.dns_name, ctx.app.id, env.get(oidc.env.client_id, ""), env.get(oidc.env.client_secret, "")
            )
            request(port, "/api/auth-settings", method="PATCH", data=settings, token=token)
            onboarding_state.complete_login(ctx.app.id, username, ctx.facts.public_url(ctx.app), paths)
            if (request(port, "/status") or {}).get("authMethods") != ["openid"]:
                ctx.fail(
                    "account_bootstrap", "account_provisioning_failed", "Audiobookshelf did not switch to Authentik."
                )
        except LoopbackError as exc:
            ctx.fail("account_bootstrap", "account_provisioning_failed", str(exc))
        return "Audiobookshelf owner and libraries created; sign-in now uses Authentik only."
