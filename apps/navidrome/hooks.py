"""Navidrome's people are created through its own API.

The browser trusts Authentik (Caddy passes the username), but phone apps sign
in with a Navidrome password. So Mu3Lab keeps its own Navidrome administrator
(``mu3lab-service``, a generated password) and gives every household member an
account with a generated password, saved to their vault. The chat connector
signs in as that administrator too. Administrators in
Mu3Lab are administrators in Navidrome. A deactivated person's password is
replaced with one nobody knows, which keeps their playlists and history for
when they come back.
"""

from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.engine.loopback import LoopbackError, request
from ctl.host.runtime import RuntimePaths
from ctl.store import person_logins
from ctl.store.env_secrets import read_runtime_env

if TYPE_CHECKING:
    from ctl.manifest.catalog import App

SERVICE = "mu3lab-service"
PASSWORD_ENV = "NAVIDROME_ADMIN_PASSWORD"
READY_SECONDS = 180
HEADER = "x-nd-authorization"


# Navidrome allows a few sign-ins per 20 seconds from one address (ND_AUTHREQUESTLIMIT).
LIMIT_WINDOW = 21


def _post(port: int, path: str, data: dict[str, str]) -> tuple[int, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(data).encode(),
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (OSError, ValueError) as exc:
        raise LoopbackError(f"Navidrome did not answer {path}.") from exc


def _token(port: int, password: str) -> str:
    """Sign in as Mu3Lab's administrator, waiting out Navidrome's sign-in limit once."""
    for attempt in (1, 2):
        status, body = _post(port, "/auth/login", {"username": SERVICE, "password": password})
        if status == 429 and attempt == 1:
            time.sleep(LIMIT_WINDOW)
            continue
        if status == 200 and isinstance(body, dict) and body.get("token"):
            return str(body["token"])
        break
    raise LoopbackError(f"Navidrome did not accept Mu3Lab's administrator (HTTP {status}).")


def _api(port: int, token: str, path: str, *, method: str = "GET", data: Any = None) -> Any:
    """Navidrome's admin API takes its token in its own header, not Authorization."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Accept": "application/json", "Content-Type": "application/json", HEADER: f"Bearer {token}"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise LoopbackError(f"Navidrome refused {method} {path.split('?')[0]} (HTTP {exc.code}).") from None
    except OSError as exc:
        raise LoopbackError(f"Navidrome did not answer {path.split('?')[0]}.") from exc
    return json.loads(raw) if raw else None


LIKED = "music.json"  # their stars, ratings and playlists


def _subsonic(port: int, username: str, password: str, method: str, **params: Any) -> dict[str, Any]:
    """One Subsonic call as the person (stars, ratings and playlists are theirs alone)."""
    query = urllib.parse.urlencode(
        {"u": username, "p": "enc:" + password.encode().hex(), "v": "1.16.1", "c": "mu3lab", "f": "json", **params},
        doseq=True,
    )
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/rest/{method}?{query}", timeout=60) as response:
            reply = json.loads(response.read()).get("subsonic-response") or {}
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Navidrome did not answer {method}.") from exc
    if reply.get("status") != "ok":
        raise RuntimeError(f"Navidrome refused {method}: {(reply.get('error') or {}).get('message', '')}")
    return reply


def _songs(port: int, username: str, password: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    while True:
        page = (
            _subsonic(
                port,
                username,
                password,
                "search3",
                query="",
                songCount=500,
                songOffset=len(found),
                albumCount=0,
                artistCount=0,
            )
            .get("searchResult3", {})
            .get("song")
            or []
        )
        found.extend(page)
        if len(page) < 500:
            return found


def _export_music(port: int, username: str, password: str) -> dict[str, Any]:
    songs = [
        {
            "path": song.get("path") or "",
            "starred": bool(song.get("starred")),
            "rating": int(song.get("userRating") or 0),
        }
        for song in _songs(port, username, password)
        if song.get("starred") or song.get("userRating")
    ]
    starred = _subsonic(port, username, password, "getStarred2").get("starred2") or {}
    albums = [{"name": album.get("name"), "artist": album.get("artist")} for album in starred.get("album") or []]
    artists = [artist.get("name") for artist in starred.get("artist") or []]
    playlists = []
    for playlist in _subsonic(port, username, password, "getPlaylists").get("playlists", {}).get("playlist") or []:
        if str(playlist.get("owner") or "").casefold() != username.casefold():
            continue  # shared with them by someone else: stays that person's
        full = _subsonic(port, username, password, "getPlaylist", id=playlist["id"]).get("playlist") or {}
        playlists.append(
            {
                "name": full.get("name") or "",
                "comment": full.get("comment") or "",
                "songs": [entry.get("path") or "" for entry in full.get("entry") or []],
            }
        )
    return {"songs": songs, "albums": albums, "artists": artists, "playlists": playlists}


def _restore_music(port: int, username: str, password: str, saved: dict[str, Any]) -> tuple[int, int]:
    by_path = {song.get("path"): song["id"] for song in _songs(port, username, password)}
    marked = 0
    for song in saved.get("songs") or []:
        found = by_path.get(song["path"])
        if not found:
            continue
        if song["starred"]:
            _subsonic(port, username, password, "star", id=found)
        if song["rating"]:
            _subsonic(port, username, password, "setRating", id=found, rating=song["rating"])
        marked += 1
    if saved.get("albums") or saved.get("artists"):
        albums = _subsonic(port, username, password, "getAlbumList2", type="alphabeticalByName", size=500)
        by_album = {
            (item.get("name"), item.get("artist")): item["id"]
            for item in albums.get("albumList2", {}).get("album") or []
        }
        for album in saved.get("albums") or []:
            if (album["name"], album["artist"]) in by_album:
                _subsonic(port, username, password, "star", albumId=by_album[(album["name"], album["artist"])])
        names = _subsonic(port, username, password, "getArtists").get("artists", {}).get("index") or []
        by_artist = {artist["name"]: artist["id"] for index in names for artist in index.get("artist") or []}
        for artist in saved.get("artists") or []:
            if artist in by_artist:
                _subsonic(port, username, password, "star", artistId=by_artist[artist])
    have = {
        item.get("name")
        for item in _subsonic(port, username, password, "getPlaylists").get("playlists", {}).get("playlist") or []
    }
    made = 0
    for playlist in saved.get("playlists") or []:
        if playlist["name"] in have:  # made by an earlier try
            continue
        ids = [by_path[path] for path in playlist["songs"] if path in by_path]
        _subsonic(port, username, password, "createPlaylist", name=playlist["name"], songId=ids)
        made += 1
    return marked, made


class Hooks(AppHooks):
    person_data = "Starred and rated music, and their playlists"

    def _as_person(self, ctx: HookContext, username: str, *, borrow: bool) -> tuple[str, dict[str, Any], str]:
        """(admin token, their Navidrome user, a password they can be signed in with). Someone removed has
        no saved login any more: with ``borrow`` they get a short-lived one, replaced after (``_give_back``)."""
        port = ctx.app.manifest.service.local_port
        token = _token(port, ctx.env()[PASSWORD_ENV])
        user = next(
            (
                item
                for item in _api(port, token, "/api/user") or []
                if str(item["userName"]).casefold() == username.casefold()
            ),
            None,
        )
        if user is None:
            return token, {}, ""
        login = person_logins.get(ctx.app.id, username, ctx.facts.paths if ctx.facts else None)
        if login:
            return token, user, str(login["password"])
        if not borrow:
            raise NotYet("Mu3Lab hasn't saved their Navidrome login yet.")
        password = secrets.token_urlsafe(24)
        _api(port, token, f"/api/user/{user['id']}", method="PUT", data=_body(user, password))
        return token, user, password

    def _give_back(self, ctx: HookContext, token: str, user: dict[str, Any], username: str) -> None:
        if not person_logins.get(ctx.app.id, username, ctx.facts.paths if ctx.facts else None):
            port = ctx.app.manifest.service.local_port
            _api(port, token, f"/api/user/{user['id']}", method="PUT", data=_body(user, secrets.token_urlsafe(24)))

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        token, user, password = self._as_person(ctx, person["username"], borrow=True)
        if not user:
            return "They had no Navidrome account."
        try:
            saved = _export_music(ctx.app.manifest.service.local_port, user["userName"], password)
        finally:
            self._give_back(ctx, token, user, person["username"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / LIKED).write_text(json.dumps(saved, indent=2))
        return f"{len(saved['songs'])} starred or rated songs and {len(saved['playlists'])} playlists."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        port = ctx.app.manifest.service.local_port
        token = _token(port, ctx.env()[PASSWORD_ENV])
        users = _api(port, token, "/api/user") or []
        user = next((item for item in users if str(item["userName"]).casefold() == person["username"].casefold()), {})
        if not user:
            return "They had no Navidrome account."
        _api(port, token, f"/api/user/{user['id']}", method="DELETE")
        return "Their Navidrome account, stars and playlists are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / LIKED).is_file():
            return "There was nothing of theirs in Navidrome."
        _admin, user, password = self._as_person(ctx, person["username"], borrow=False)
        if not user:
            raise NotYet("Mu3Lab hasn't made their Navidrome account yet.")
        marked, made = _restore_music(
            ctx.app.manifest.service.local_port, user["userName"], password, json.loads((folder / LIKED).read_text())
        )
        return f"{marked} starred or rated songs and {made} playlists are back."

    def bootstrap_account(self, ctx: HookContext) -> str:
        port = ctx.app.manifest.service.local_port
        password = ctx.env()[PASSWORD_ENV]
        deadline = time.monotonic() + READY_SECONDS
        while True:
            try:
                request(port, "/ping", json_reply=False)
                break
            except LoopbackError:
                if time.monotonic() > deadline:
                    ctx.fail("account_bootstrap", "account_provisioning_failed", "Navidrome did not start.")
                time.sleep(3)
        # Only possible while Navidrome has no users at all; it signs the new administrator in.
        status, body = _post(port, "/auth/createAdmin", {"username": SERVICE, "password": password})
        if status == 200 and isinstance(body, dict) and body.get("token"):
            return "Navidrome is ready; Mu3Lab creates each person's account next."
        try:
            _token(port, password)
        except LoopbackError as exc:
            ctx.fail(
                "account_bootstrap",
                "account_provisioning_failed",
                f"Navidrome's Mu3Lab administrator could not be created or signed in: {exc}",
            )
        return "Navidrome's Mu3Lab administrator already exists."

    def connector_credentials(self, app: App, connector_id: str, paths: RuntimePaths) -> dict[str, str]:
        """The chat connector signs in as Mu3Lab's own administrator: no person's login is shared."""
        password = read_runtime_env(paths.projects / app.id / ".env").get(PASSWORD_ENV, "")
        if not password:
            raise RuntimeError("Navidrome's Mu3Lab administrator has no password yet; reinstall Navidrome.")
        return {"password": password}

    def sync_people(self, ctx: HookContext, people: list[dict[str, Any]]) -> None:
        port = ctx.app.manifest.service.local_port
        paths = ctx.facts.paths if ctx.facts else None
        token = _token(port, ctx.env()[PASSWORD_ENV])
        users = {str(user["userName"]).casefold(): user for user in _api(port, token, "/api/user") or []}
        for person in people:
            username = person["username"]
            if username.casefold() == SERVICE:
                continue
            user = users.get(username.casefold())
            login = person_logins.get(ctx.app.id, username, paths)
            if not person["member"]:
                if user and login:
                    # Lock phone apps out; the browser is already closed by Authentik.
                    _api(
                        port,
                        token,
                        f"/api/user/{user['id']}",
                        method="PUT",
                        data=_body(user, secrets.token_urlsafe(24)),
                    )
                    person_logins.forget(ctx.app.id, username, paths)
                continue
            password = login["password"] if login else secrets.token_urlsafe(24)
            if user is None:
                body = {
                    "userName": username,
                    "name": person["name"],
                    "email": person["email"],
                    "isAdmin": person["admin"],
                    "password": password,
                }
                _api(port, token, "/api/user", method="POST", data=body)
            elif login is None or bool(user.get("isAdmin")) != person["admin"]:
                # A first visit through the browser created the account, or the role changed.
                _api(port, token, f"/api/user/{user['id']}", method="PUT", data=_body(user, password, person["admin"]))
            if login is None:
                person_logins.put(ctx.app.id, username, username, password, paths)


def _body(user: dict[str, Any], password: str, admin: bool | None = None) -> dict[str, Any]:
    return {
        "id": user["id"],
        "userName": user["userName"],
        "name": user.get("name") or user["userName"],
        "email": user.get("email") or "",
        "isAdmin": bool(user.get("isAdmin")) if admin is None else admin,
        "password": password,
    }
