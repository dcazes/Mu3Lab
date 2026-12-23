"""Seerr is set up, and its people added, through its own API; nobody sees its setup screens.

Install: Seerr's owner becomes Jellyfin's hidden Mu3Lab administrator (``mu3lab-service``),
signed in once with the password Jellyfin's settings hold (``integrates_with``). Seerr then
makes its own Jellyfin key. Mu3Lab keeps Seerr's key in its settings for what follows.

At every start, and every few minutes after, Mu3Lab puts back what it owns:

- sign-in with Jellyfin logins only (no Seerr passwords), and only for people Mu3Lab added;
- Jellyfin's Movies and Shows libraries, and the addresses Seerr links to;
- Radarr for films and Sonarr for shows while they are installed, with their "Mu3Lab" quality
  profile and library folders. Films wait until released, so nothing is fetched from a cinema.

People: every household member is added from their Jellyfin account and may request and report
problems; Mu3Lab administrators' requests are approved at once, and they approve everyone
else's. Their Jellyfin login, which Mu3Lab made, is saved to their vault for Seerr's address
too. A deactivated person can no longer request (their Jellyfin account is closed as well).
"""

from __future__ import annotations

import http.cookiejar
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ctl.engine.hooks import AppHooks, HookContext
from ctl.engine.loopback import LoopbackError
from ctl.engine.project import provider
from ctl.store import onboarding as onboarding_state
from ctl.store import person_logins
from ctl.store.env_secrets import read_runtime_env

if TYPE_CHECKING:
    from ctl.host.runtime import RuntimePaths
    from ctl.manifest.catalog import App

KEY_ENV = "SEERR_API_KEY"
JELLYFIN_PASSWORD_ENV = "MU3LAB_JELLYFIN_ADMIN_PASSWORD"
SERVICE = "mu3lab-service"  # Jellyfin's hidden administrator (apps/jellyfin/hooks.py)
READY_SECONDS = 300
JELLYFIN = {"hostname": "jellyfin", "port": 8096}
SERVER_TYPE_JELLYFIN = 2

# Seerr's permission bits (server/lib/permissions.ts).
MANAGE_REQUESTS, REQUEST, AUTO_APPROVE, REQUEST_ADVANCED, REQUEST_VIEW = 16, 32, 128, 8192, 16384
MANAGE_ISSUES, VIEW_ISSUES, CREATE_ISSUES = 1048576, 2097152, 4194304
HOUSEHOLD = REQUEST | VIEW_ISSUES | CREATE_ISSUES
ADMINISTRATOR = HOUSEHOLD | MANAGE_REQUESTS | AUTO_APPROVE | REQUEST_VIEW | REQUEST_ADVANCED | MANAGE_ISSUES
NONE = 0

# (key the integration provides, Seerr's word for it, name in Seerr, address, library folder, extra settings)
SERVERS: tuple[tuple[str, str, str, dict[str, Any], str, dict[str, Any]], ...] = (
    (
        "MU3LAB_RADARR_API_KEY",
        "radarr",
        "Radarr (Mu3Lab)",
        {"hostname": "radarr", "port": 7878},
        "/media/movies",
        {"minimumAvailability": "released"},
    ),
    (
        "MU3LAB_SONARR_API_KEY",
        "sonarr",
        "Sonarr (Mu3Lab)",
        {"hostname": "sonarr", "port": 8989},
        "/media/shows",
        {"enableSeasonFolders": True},
    ),
)
PROFILE = "Mu3Lab"
OWNER_ID = 1  # Seerr's first account, Jellyfin's hidden Mu3Lab administrator


def _reason(exc: urllib.error.HTTPError) -> str:
    """Seerr's own words for a refusal (``{"error": ...}`` or ``{"message": ...}``), if it gave any."""
    try:
        body = json.loads(exc.read() or b"{}")
    except (OSError, ValueError):
        return ""
    reason = body.get("error") or body.get("message") if isinstance(body, dict) else ""
    return f": {str(reason)[:200]}" if reason else ""


class Seerr:
    """Seerr's API on this computer's loopback port, with its key or a sign-in session."""

    def __init__(self, port: int, key: str = "") -> None:
        self.port, self.key = port, key
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method: str, path: str, data: Any = None) -> Any:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.key:
            headers["X-Api-Key"] = self.key
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/v1/{path.lstrip('/')}",
            data=json.dumps(data).encode() if data is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise LoopbackError(
                f"Seerr refused {method} {path.split('?')[0]} (HTTP {exc.code}){_reason(exc)}."
            ) from None
        except OSError as exc:
            raise LoopbackError(f"Seerr did not answer {path.split('?')[0]}.") from exc
        return json.loads(raw) if raw.strip() else None

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def post(self, path: str, data: Any = None) -> Any:
        return self.call("POST", path, {} if data is None else data)

    def put(self, path: str, data: Any) -> Any:
        return self.call("PUT", path, data)

    def delete(self, path: str) -> Any:
        return self.call("DELETE", path)


def _wait(api: Seerr) -> None:
    deadline = time.monotonic() + READY_SECONDS
    while True:
        try:
            api.get("status")
            return
        except LoopbackError:
            if time.monotonic() > deadline:
                raise
        time.sleep(3)


def owner_key(port: int, env: dict[str, str]) -> str:
    """Sign Seerr's owner in with Jellyfin (making the owner on a new Seerr) and return Seerr's key."""
    password = env.get(JELLYFIN_PASSWORD_ENV, "")
    if not password:
        raise LoopbackError("Jellyfin's Mu3Lab administrator is not known yet; Jellyfin must be installed first.")
    session = Seerr(port)
    login = {"username": SERVICE, "password": password}
    # Seerr's first sign-in names its Jellyfin server and makes the owner. Seerr refuses the
    # server's address once it has one, and an install that stopped after this sign-in leaves
    # Seerr with Jellyfin set but not yet "initialized", so ask about Jellyfin itself.
    if session.get("settings/public").get("mediaServerType") != SERVER_TYPE_JELLYFIN:
        login |= {**JELLYFIN, "useSsl": False, "urlBase": "", "email": f"{SERVICE}@mu3lab.invalid"}
        login["serverType"] = SERVER_TYPE_JELLYFIN
    session.post("auth/jellyfin", login)
    key = str(session.get("settings/main").get("apiKey") or "")
    if not key:
        raise LoopbackError("Seerr did not give its key.")
    return key


def _addresses(ctx: HookContext) -> tuple[str, str]:
    """Seerr's own home address and Jellyfin's, for the links Seerr shows."""
    env = ctx.env()
    home = env.get("MU3LAB_HOME_IP", "")
    seerr_port = ctx.app.manifest.service.home_port
    jellyfin = provider("videos", ctx.facts) if ctx.facts else None
    jellyfin_port = jellyfin.manifest.service.home_port if jellyfin else None
    if not home:
        return "", ""
    return (
        f"http://{home}:{seerr_port}" if seerr_port else "",
        f"http://{home}:{jellyfin_port}" if jellyfin_port else "",
    )


def configure(
    api: Seerr, env: dict[str, str], own_url: str = "", jellyfin_url: str = ""
) -> tuple[list[str], list[str]]:
    """Put back what Mu3Lab owns in Seerr; returns what changed and what must wait, in words.

    Seerr asks Radarr and Sonarr for their quality profiles, so one that is stopped (or not
    installed yet in the same batch) is connected by the upkeep once it is running.
    """
    changed: list[str] = []
    waiting: list[str] = []
    main = api.get("settings/main")
    wanted = {
        "localLogin": False,
        "mediaServerLogin": True,
        "newPlexLogin": False,
        "defaultPermissions": HOUSEHOLD,
        **({"applicationUrl": own_url} if own_url else {}),
    }
    if any(main.get(key) != value for key, value in wanted.items()):
        api.post("settings/main", wanted)
    jellyfin = api.get("settings/jellyfin")
    if jellyfin_url and jellyfin.get("externalHostname") != jellyfin_url:
        api.post("settings/jellyfin", {"externalHostname": jellyfin_url})  # only what changes
    libraries = api.post("settings/jellyfin/library/sync") or []
    for library in libraries:
        if not library.get("enabled"):
            api.put(f"settings/jellyfin/library/{library['id']}", {"enabled": True})
    for key_env, kind, name, address, folder, extra in SERVERS:
        key = env.get(key_env, "")
        existing = [server for server in api.get(f"settings/{kind}") or [] if server.get("name") == name]
        if not key:
            for server in existing:
                api.delete(f"settings/{kind}/{server['id']}")
                changed.append(f"{kind} disconnected")
            continue
        try:
            found = api.post(f"settings/{kind}/test", {**address, "apiKey": key, "useSsl": False, "baseUrl": ""})
        except LoopbackError as exc:
            waiting.append(f"{kind} is connected once it is running ({exc})")
            continue
        profile = next((item for item in (found or {}).get("profiles") or [] if item.get("name") == PROFILE), None)
        if profile is None:
            waiting.append(f"{kind} has no {PROFILE} quality profile yet; it is made when {kind} starts")
            continue
        settings = {
            "name": name,
            **address,
            "apiKey": key,
            "useSsl": False,
            "baseUrl": "",
            "activeProfileId": profile["id"],
            "activeProfileName": PROFILE,
            "activeDirectory": folder,
            "is4k": False,
            "isDefault": True,
            "syncEnabled": True,
            "preventSearch": False,
            **extra,
        }
        if kind == "sonarr":
            languages = found.get("languageProfiles") or []
            settings |= {
                "activeAnimeProfileId": profile["id"],
                "activeAnimeProfileName": PROFILE,
                "activeAnimeDirectory": folder,
                **({"activeLanguageProfileId": languages[0]["id"]} if languages else {}),
            }
        if not existing:
            api.post(f"settings/{kind}", settings)
            changed.append(f"{kind} connected")
        elif any(existing[0].get(field) != value for field, value in settings.items()):
            api.put(f"settings/{kind}/{existing[0]['id']}", {**existing[0], **settings})
    if not api.get("settings/public").get("initialized"):
        api.post("settings/initialize")
    return changed, waiting


def _jellyfin_app(ctx: HookContext) -> App:
    found = provider("videos", ctx.facts) if ctx.facts else None
    if found is None:
        raise RuntimeError("Jellyfin is not installed; Seerr signs people in with their Jellyfin login.")
    return found


def copy_logins(ctx: HookContext, people: list[dict[str, Any]]) -> int:
    """Each member's Jellyfin login, saved again for Seerr's address; returns how many changed.

    Raises while a member has no Jellyfin login yet, so the household sync runs again.
    """
    paths = ctx.facts.paths if ctx.facts else None
    jellyfin = _jellyfin_app(ctx)
    changed = 0
    for person in people:
        username = person["username"]
        if not person["member"]:
            person_logins.forget(ctx.app.id, username, paths)
            continue
        login = person_logins.get(jellyfin.id, username, paths)
        if not login:
            raise RuntimeError(f"{username} has no Jellyfin login yet; Mu3Lab creates it shortly.")
        mine = person_logins.get(ctx.app.id, username, paths)
        if not mine or (mine["login"], mine["password"]) != (login["login"], login["password"]):
            person_logins.put(ctx.app.id, username, str(login["login"]), str(login["password"]), paths)
            changed += 1
    return changed


def _api(ctx: HookContext) -> Seerr:
    key = ctx.env().get(KEY_ENV, "")
    if not key:
        raise LoopbackError("Seerr's key is not known yet; it is kept when Seerr is set up.")
    return Seerr(ctx.app.manifest.service.local_port, key)


REQUESTS = "requests.json"


def _seerr_user(api: Seerr, username: str) -> dict[str, Any] | None:
    users = (api.get("user?take=1000") or {}).get("results") or []
    return next(
        (user for user in users if str(user.get("jellyfinUsername") or "").casefold() == username.casefold()), None
    )


def _chat_identity(app: App, username: str, paths: RuntimePaths) -> dict[str, str]:
    """Seerr's key and whom to use it as. Seerr has no keys of people's own, so the connector's gate
    holds this one and names the person on every call; Seerr then applies that person's rights."""
    key = read_runtime_env(paths.projects / app.id / ".env").get(KEY_ENV, "")
    if not key:
        raise RuntimeError("Seerr's key is not known yet; it is kept when Seerr is set up.")
    user = _seerr_user(Seerr(app.manifest.service.local_port, key), username)
    # Never Seerr's own first account: its requests skip every approval.
    if user is None or int(user["id"]) == OWNER_ID:
        raise RuntimeError(f"{username} is not in Seerr yet; Mu3Lab adds them shortly.")
    return {"api_key": key, "user_id": str(user["id"])}


class Hooks(AppHooks):
    # Restoring requests would make Radarr and Sonarr download them again, so they are kept for the
    # record only; the films and shows themselves stay in the household's libraries.
    person_data = "Their requests (kept for the record; nothing is requested again)"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        api = _api(ctx)
        user = _seerr_user(api, person["username"])
        if user is None:
            return "They had no Seerr account."
        found: list[dict[str, Any]] = []
        while True:
            page = api.get(f"request?take=100&skip={len(found)}&filter=all&requestedBy={user['id']}") or {}
            results = page.get("results") or []
            found.extend(results)
            if len(results) < 100:
                break
        kept = [
            {
                "tmdb_id": (item.get("media") or {}).get("tmdbId"),
                "type": (item.get("media") or {}).get("mediaType") or item.get("type"),
                "four_k": bool(item.get("is4k")),
                "seasons": [season.get("seasonNumber") for season in item.get("seasons") or []],
                "status": item.get("status"),
                "requested_at": item.get("createdAt") or "",
            }
            for item in found
        ]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / REQUESTS).write_text(json.dumps(kept, indent=2))
        return f"{len(kept)} requests, for the record."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        api = _api(ctx)
        user = _seerr_user(api, person["username"])
        if user is None:
            return "They had no Seerr account."
        api.delete(f"user/{user['id']}")
        return "Their Seerr account and requests are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        return "Their past requests are in their export; nothing is requested again, so nothing downloads twice."

    def bootstrap_account(self, ctx: HookContext) -> str:
        port = ctx.app.manifest.service.local_port
        try:
            _wait(Seerr(port))
            ctx.set_env({KEY_ENV: owner_key(port, ctx.env())})
        except LoopbackError as exc:
            ctx.fail("account_bootstrap", "account_provisioning_failed", f"Seerr could not be set up: {exc}")
        return "Seerr is set up with Jellyfin; Mu3Lab adds each person next."

    def after_healthy(self, ctx: HookContext) -> None:
        ctx.stage("configure_application", "Connect Seerr to Jellyfin, Radarr and Sonarr.")
        try:
            api = _api(ctx)
            _wait(api)
            _, waiting = configure(api, ctx.env(), *_addresses(ctx))
        except LoopbackError as exc:
            ctx.fail("configure_application", "application_configuration_failed", f"Seerr could not be set up: {exc}")
        for note in waiting:
            ctx.log(f"Seerr: {note}")

    def periodic(self, ctx: HookContext) -> str:
        changed, _ = configure(_api(ctx), ctx.env(), *_addresses(ctx))
        return f"Seerr: {', '.join(changed)}." if changed else ""

    def connector_credentials(self, app: App, connector_id: str, paths: RuntimePaths) -> dict[str, str]:
        """The installing owner's own chat (everyone else gets theirs per person)."""
        owner = (onboarding_state.read(app.id, paths).get("owner") or {}).get("username")
        if not owner:
            raise RuntimeError("Seerr's owner is not known yet; reinstall Seerr to record it.")
        return _chat_identity(app, str(owner), paths)

    def person_connector_credentials(
        self, app: App, connector_id: str, person: dict[str, str], paths: RuntimePaths
    ) -> dict[str, str]:
        return _chat_identity(app, person["username"], paths)

    def sync_people(self, ctx: HookContext, people: list[dict[str, Any]]) -> None:
        api = _api(ctx)
        copy_logins(ctx, people)
        accounts = {
            str(user["username"]).casefold(): str(user["id"]) for user in api.get("settings/jellyfin/users") or []
        }
        users = {
            str(user.get("jellyfinUsername") or "").casefold(): user
            for user in (api.get("user?take=1000") or {}).get("results") or []
        }
        for person in people:
            name = person["username"].casefold()
            if name == SERVICE:
                continue
            user = users.get(name)
            if not person["member"]:
                if user and user.get("permissions") != NONE:
                    api.post(f"user/{user['id']}/settings/permissions", {"permissions": NONE})
                continue
            if user is None:
                if name not in accounts:
                    raise RuntimeError(f"{person['username']} has no Jellyfin account yet; Mu3Lab creates it shortly.")
                made = api.post("user/import-from-jellyfin", {"jellyfinUserIds": [accounts[name]]}) or []
                user = made[0] if made else None
                if user is None:
                    raise RuntimeError(f"Seerr did not add {person['username']}.")
            wanted = ADMINISTRATOR if person["admin"] else HOUSEHOLD
            if user.get("permissions") != wanted:
                api.post(f"user/{user['id']}/settings/permissions", {"permissions": wanted})
