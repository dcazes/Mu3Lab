"""Jellyfin is set up, and its people are created, through its own API.

Nobody sees Jellyfin's setup screens. Mu3Lab completes the wizard with its own
hidden administrator (``mu3lab-service``, a generated password), then:

- adds the Movies and Shows libraries (and Music, read-only, when Navidrome is
  installed);
- keeps Jellyfin's own remote access off: the only "local" networks are the
  home network and Docker's (Mu3Lab's own checks, the chat connector and the
  tailnet route, which Authentik guards, arrive from Docker's addresses);
- converts video on the NVIDIA card in the NVIDIA build.

Every household member gets a Jellyfin account with a generated password saved
to their vault; Mu3Lab administrators are Jellyfin administrators. A
deactivated person's account is disabled and their TVs and phones signed out,
keeping their watch history for when they come back.

Chat signs in to Jellyfin as each person (a "Mu3Lab chat" device), so their
library access and parental limits apply; no administrator key is shared.
"""

from __future__ import annotations

import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.engine.loopback import LoopbackError
from ctl.host.docker_config import POOL
from ctl.host.runtime import RuntimePaths
from ctl.store import onboarding as onboarding_state
from ctl.store import person_logins

if TYPE_CHECKING:
    from ctl.manifest.catalog import App

SERVICE = "mu3lab-service"
PASSWORD_ENV = "JELLYFIN_ADMIN_PASSWORD"
READY_SECONDS = 300
CONTROL_DEVICE = "mu3lab-control"
# Docker's default ranges besides Mu3Lab's own pool: older networks may still use them.
DOCKER_NETWORKS = (POOL["base"], "172.16.0.0/12")
LIBRARIES = (
    ("Movies", "movies", "/media/movies"),
    ("Shows", "tvshows", "/media/shows"),
)
MUSIC = ("Music", "music", "/media/music")
# What every card Jellyfin's NVIDIA build supports decodes (Maxwell 2nd gen and later). Jellyfin hands
# each ticked codec to the card and does not check that the card can decode it; its NVIDIA guide says
# to tick only what the card decodes, so an AV1 film fails to convert on a card without AV1.
NVDEC_CODECS = ["h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9"]
# AV1 decoding came with Ampere: GeForce RTX 30, 40 and 50, RTX A-series, Ada and Blackwell workstation
# cards. Not GTX 10/16 or RTX 20 (Quadro RTX 4000 is Turing too). Anything else stays on the processor.
AV1_DECODING = re.compile(r"GeForce RTX [345]0\d\d|\bRTX A\d{3,4}\b|\bAda Generation\b|\bBlackwell\b", re.IGNORECASE)


def nvdec_codecs(card: str) -> list[str]:
    """The codecs Jellyfin hands to this NVIDIA card (its name as ``nvidia-smi`` gives it, or "none")."""
    return [*NVDEC_CODECS, "av1"] if AV1_DECODING.search(card) else list(NVDEC_CODECS)


# Quick Sync since 7th-gen Core (Kaby Lake); AV1 only from 11th-gen, so left to the processor.
QSV_CODECS = ["h264", "hevc", "mpeg2video", "vc1", "vp8", "vp9"]


def _client(device: str, token: str = "") -> str:
    value = f'MediaBrowser Client="Mu3Lab", Device="Mu3Lab", DeviceId="{device}", Version="1.0"'
    return value + (f', Token="{token}"' if token else "")


def _call(
    port: int,
    path: str,
    *,
    method: str = "GET",
    data: Any = None,
    token: str = "",
    device: str = CONTROL_DEVICE,
) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": _client(device, token),
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise LoopbackError(f"Jellyfin refused {method} {path.split('?')[0]} (HTTP {exc.code}).") from None
    except OSError as exc:
        raise LoopbackError(f"Jellyfin did not answer {path.split('?')[0]}.") from exc
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return raw.decode(errors="replace")


def _sign_in(port: int, username: str, password: str, device: str = CONTROL_DEVICE) -> dict[str, Any]:
    body = _call(
        port, "/Users/AuthenticateByName", method="POST", data={"Username": username, "Pw": password}, device=device
    )
    if not isinstance(body, dict) or not body.get("AccessToken"):
        raise LoopbackError(f"Jellyfin did not sign {username} in.")
    return body


def _admin(port: int, env: dict[str, str]) -> str:
    return str(_sign_in(port, SERVICE, env[PASSWORD_ENV])["AccessToken"])


def _wait(port: int, ctx: HookContext) -> None:
    deadline = time.monotonic() + READY_SECONDS
    while True:
        try:
            if _call(port, "/health") == "Healthy":
                return
        except LoopbackError:
            pass
        if time.monotonic() > deadline:
            ctx.fail("account_bootstrap", "account_provisioning_failed", "Jellyfin did not start.")
        time.sleep(3)


def _local_networks(env: dict[str, str]) -> list[str]:
    home = env.get("MU3LAB_HOME_NETWORK", "")
    return [network for network in (home, *DOCKER_NETWORKS) if network]


def _configure(port: int, token: str, env: dict[str, str]) -> None:
    """Settings Mu3Lab owns, put back at every start; the rest stays the household's to change."""
    network = _call(port, "/System/Configuration/network", token=token)
    network |= {
        "EnableRemoteAccess": False,
        "LocalNetworkSubnets": _local_networks(env),
        "AutoDiscovery": False,
        "EnableUPnP": False,
        "EnableHttps": False,
        "RequireHttps": False,
        "KnownProxies": [],
        "RemoteIPFilter": [],
        "IsRemoteIPFilterBlacklist": False,
    }
    _call(port, "/System/Configuration/network", method="POST", data=network, token=token)

    encoding = _call(port, "/System/Configuration/encoding", token=token)
    if env.get("JELLYFIN_VIDEO_ACCEL") == "nvenc":
        encoding |= {
            "HardwareAccelerationType": "nvenc",
            "EnableHardwareEncoding": True,
            "HardwareDecodingCodecs": nvdec_codecs(env.get("JELLYFIN_VIDEO_CARD", "")),
            "EnableDecodingColorDepth10Hevc": True,
            "EnableDecodingColorDepth10Vp9": True,
            "EnableTonemapping": True,
        }
    elif env.get("JELLYFIN_VIDEO_ACCEL") == "intel":
        # Quick Sync through the render node docker-compose.yml maps (jellyfin.org/docs/general/post-install/
        # transcoding/hardware-acceleration/intel). Codecs every Quick Sync since 7th-gen Core decodes.
        encoding |= {
            "HardwareAccelerationType": "qsv",
            "QsvDevice": "/dev/dri/renderD128",
            "EnableHardwareEncoding": True,
            "HardwareDecodingCodecs": QSV_CODECS,
            "EnableDecodingColorDepth10Hevc": True,
            "EnableDecodingColorDepth10Vp9": True,
            "EnableTonemapping": False,
        }
    else:
        encoding |= {"HardwareAccelerationType": "none", "EnableTonemapping": False}
    _call(port, "/System/Configuration/encoding", method="POST", data=encoding, token=token)

    wanted = [*LIBRARIES, *([MUSIC] if env.get("MU3LAB_MUSIC_SHARED") == "1" else [])]
    existing = _call(port, "/Library/VirtualFolders", token=token) or []
    have = {str(folder.get("Name") or "").casefold(): folder for folder in existing if isinstance(folder, dict)}
    scan = False
    for name, kind, path in wanted:
        folder = have.get(name.casefold())
        if folder is None:
            query = urllib.parse.urlencode({"name": name, "collectionType": kind, "refreshLibrary": "true"})
            options = {"PathInfos": [{"Path": path}], "SaveLocalMetadata": False, "EnableRealtimeMonitor": True}
            _call(
                port, f"/Library/VirtualFolders?{query}", method="POST", data={"LibraryOptions": options}, token=token
            )
            continue
        # Real-time monitoring: a film saved in Nextcloud or finished in qBittorrent shows up at
        # once, not at the next scheduled scan. Libraries made before this was set get it too.
        options = folder.get("LibraryOptions")
        if isinstance(options, dict) and folder.get("ItemId") and options.get("EnableRealtimeMonitor") is not True:
            update = {"Id": folder["ItemId"], "LibraryOptions": options | {"EnableRealtimeMonitor": True}}
            _call(port, "/Library/VirtualFolders/LibraryOptions", method="POST", data=update, token=token)
            scan = True
    if scan:
        # Files added while nobody was watching are found by one scan.
        _call(port, "/Library/Refresh", method="POST", token=token)


def _policy(port: int, token: str, user: dict[str, Any], **changes: Any) -> None:
    policy = dict(user.get("Policy") or {})
    wanted = {"EnableRemoteAccess": False, **changes}
    if all(policy.get(key) == value for key, value in wanted.items()):
        return
    _call(port, f"/Users/{user['Id']}/Policy", method="POST", data=policy | wanted, token=token)


def _set_password(port: int, token: str, user_id: str, password: str) -> None:
    query = urllib.parse.urlencode({"userId": user_id})
    _call(
        port,
        f"/Users/Password?{query}",
        method="POST",
        data={"NewPw": password, "ResetPassword": False},
        token=token,
    )


def _sign_out(port: int, token: str, user_id: str) -> None:
    """Sign out every TV, phone and browser of one person (and their chat sign-in)."""
    found = _call(port, "/Devices?" + urllib.parse.urlencode({"userId": user_id}), token=token) or {}
    for device in found.get("Items") or []:
        if isinstance(device, dict) and device.get("Id"):
            _call(port, "/Devices?" + urllib.parse.urlencode({"id": device["Id"]}), method="DELETE", token=token)


def _chat_token(port: int, app: App, username: str, paths: RuntimePaths) -> dict[str, str]:
    login = person_logins.get(app.id, username, paths)
    if not login:
        raise RuntimeError(f"{username} has no Jellyfin account yet; Mu3Lab creates it shortly.")
    body = _sign_in(port, str(login["login"]), str(login["password"]), device=f"mu3lab-chat-{username}")
    return {"token": str(body["AccessToken"])}


WATCHED = "watched.json"  # what they watched or listened to, how far, their favourites and playlists
TICKS = 10_000_000  # Jellyfin counts time in 100 ns ticks


def _user(port: int, token: str, username: str) -> dict[str, Any] | None:
    users = _call(port, "/Users", token=token) or []
    return next((user for user in users if str(user["Name"]).casefold() == username.casefold()), None)


def _items(port: int, token: str, query: str) -> list[dict[str, Any]]:
    reply = _call(port, f"/Items?Recursive=true&Fields=ProviderIds,Path,OwnerId&{query}", token=token) or {}
    return reply.get("Items") or []


def _key(item: dict[str, Any]) -> list[str]:
    """How an item is found again: its file, then each online id (a library moved to another drive keeps those)."""
    keys = [f"path:{item['Path']}"] if item.get("Path") else []
    return keys + [
        f"{name}:{value}".lower() for name, value in sorted((item.get("ProviderIds") or {}).items()) if value
    ]


def _export(port: int, token: str, user_id: str) -> dict[str, Any]:
    found: dict[str, dict[str, Any]] = {}
    for kind in ("IsPlayed", "IsFavorite", "IsResumable"):
        for item in _items(port, token, f"userId={user_id}&Filters={kind}"):
            if str(item.get("Type") or "").endswith("Folder") or item.get("Type") in ("UserView", "Playlist"):
                continue  # Jellyfin's own folders; playlists are kept on their own below
            data = item.get("UserData") or {}
            found[item["Id"]] = {
                "name": item.get("Name") or "",
                "type": item.get("Type") or "",
                "keys": _key(item),
                "played": bool(data.get("Played")),
                "plays": int(data.get("PlayCount") or 0),
                "position": int(data.get("PlaybackPositionTicks") or 0),
                "favourite": bool(data.get("IsFavorite")),
                "last_played": data.get("LastPlayedDate") or "",
            }
    playlists = []
    for playlist in _items(port, token, f"userId={user_id}&IncludeItemTypes=Playlist"):
        inside = (
            _call(port, f"/Playlists/{playlist['Id']}/Items?userId={user_id}&Fields=ProviderIds,Path", token=token)
            or {}
        )
        playlists.append(
            {
                "name": playlist.get("Name") or "",
                "media": playlist.get("MediaType") or "",
                "items": [_key(item) for item in inside.get("Items") or []],
            }
        )
    return {"items": list(found.values()), "playlists": playlists}


def _restore(port: int, token: str, user_id: str, saved: dict[str, Any]) -> tuple[int, int, int]:
    library: dict[str, str] = {}
    for item in _items(
        port, token, "IncludeItemTypes=Movie,Episode,Series,Season,Audio,MusicAlbum,MusicVideo,Video,AudioBook,Book"
    ):
        for key in _key(item):
            library.setdefault(key, item["Id"])

    def match(keys: list[str]) -> str | None:
        return next((library[key] for key in keys if key in library), None)

    marked = missing = 0
    for item in saved.get("items") or []:
        found = match(item["keys"])
        if not found:
            missing += 1
            continue
        data: dict[str, Any] = {
            "Played": item["played"],
            "PlayCount": item["plays"],
            "PlaybackPositionTicks": item["position"],
            "IsFavorite": item["favourite"],
        }
        if item["last_played"]:
            data["LastPlayedDate"] = item["last_played"]
        _call(port, f"/UserItems/{found}/UserData?userId={user_id}", method="POST", data=data, token=token)
        marked += 1
    have = {playlist.get("Name") for playlist in _items(port, token, f"userId={user_id}&IncludeItemTypes=Playlist")}
    made = 0
    for playlist in saved.get("playlists") or []:
        if playlist["name"] in have:  # made by an earlier try
            continue
        ids = [found for keys in playlist["items"] if (found := match(keys))]
        body = {"Name": playlist["name"], "Ids": ids, "UserId": user_id}
        if playlist["media"]:
            body["MediaType"] = playlist["media"]
        _call(port, "/Playlists", method="POST", data=body, token=token)
        made += 1
    return marked, missing, made


class Hooks(AppHooks):
    person_data = "What they watched and listened to, how far they got, their favourites and playlists"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        port = ctx.app.manifest.service.local_port
        token = _admin(port, ctx.env())
        user = _user(port, token, person["username"])
        if user is None:
            return "They had no Jellyfin account."
        saved = _export(port, token, str(user["Id"]))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / WATCHED).write_text(json.dumps(saved, indent=2))
        return f"{len(saved['items'])} watched or favourite items and {len(saved['playlists'])} playlists."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        port = ctx.app.manifest.service.local_port
        token = _admin(port, ctx.env())
        user = _user(port, token, person["username"])
        if user is None:
            return "They had no Jellyfin account."
        # Playlists are library items of their own and outlive their owner; theirs go first.
        for playlist in _items(port, token, f"userId={user['Id']}&IncludeItemTypes=Playlist"):
            if str(playlist.get("OwnerId") or user["Id"]).replace("-", "") == str(user["Id"]).replace("-", ""):
                _call(port, f"/Items/{playlist['Id']}", method="DELETE", token=token)
        _call(port, f"/Users/{user['Id']}", method="DELETE", token=token)
        return "Their Jellyfin account, history and playlists are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / WATCHED).is_file():
            return "There was nothing of theirs in Jellyfin."
        port = ctx.app.manifest.service.local_port
        token = _admin(port, ctx.env())
        user = _user(port, token, person["username"])
        if user is None:
            raise NotYet("Mu3Lab hasn't made their Jellyfin account yet.")
        marked, missing, made = _restore(port, token, str(user["Id"]), json.loads((folder / WATCHED).read_text()))
        gone = f"; {missing} {'is' if missing == 1 else 'are'} no longer in the library" if missing else ""
        return f"{marked} watched or favourite items and {made} playlists are back{gone}."

    def bootstrap_account(self, ctx: HookContext) -> str:
        port = ctx.app.manifest.service.local_port
        env = ctx.env()
        _wait(port, ctx)
        try:
            info = _call(port, "/System/Info/Public") or {}
            if not info.get("StartupWizardCompleted"):
                country = env.get("MU3LAB_COUNTRY") or "US"
                _call(
                    port,
                    "/Startup/Configuration",
                    method="POST",
                    data={"UICulture": "en-US", "MetadataCountryCode": country, "PreferredMetadataLanguage": "en"},
                )
                _call(port, "/Startup/User")  # Jellyfin prepares its first user here
                _call(port, "/Startup/User", method="POST", data={"Name": SERVICE, "Password": env[PASSWORD_ENV]})
                _call(port, "/Startup/RemoteAccess", method="POST", data={"EnableRemoteAccess": False})
                _call(port, "/Startup/Complete", method="POST")
                done = "Jellyfin is set up"
            else:
                done = "Jellyfin's existing setup was kept"
            token = _admin(port, env)
            service = next(
                (user for user in _call(port, "/Users", token=token) or [] if str(user.get("Name")) == SERVICE), None
            )
            if service:
                _policy(port, token, service)  # home network only, like everyone else
            settings = _call(port, "/System/Configuration", token=token)
            settings |= {"ServerName": "Mu3Lab", "QuickConnectAvailable": True}
            _call(port, "/System/Configuration", method="POST", data=settings, token=token)
            _configure(port, token, env)
        except LoopbackError as exc:
            ctx.fail("account_bootstrap", "account_provisioning_failed", f"Jellyfin could not be set up: {exc}")
        return f"{done}; Mu3Lab creates each person's account next."

    def after_healthy(self, ctx: HookContext) -> None:
        """After a restart (a new home address, Navidrome arriving): put Mu3Lab's settings back."""
        port = ctx.app.manifest.service.local_port
        env = ctx.env()
        _wait(port, ctx)
        try:
            _configure(port, _admin(port, env), env)
        except LoopbackError as exc:
            ctx.fail("configure_application", "application_configuration_failed", str(exc))

    def sync_people(self, ctx: HookContext, people: list[dict[str, Any]]) -> None:
        port = ctx.app.manifest.service.local_port
        paths = ctx.facts.paths if ctx.facts else None
        token = _admin(port, ctx.env())
        users = {str(user["Name"]).casefold(): user for user in _call(port, "/Users", token=token) or []}
        for person in people:
            username = person["username"]
            if username.casefold() == SERVICE:
                continue
            user = users.get(username.casefold())
            login = person_logins.get(ctx.app.id, username, paths)
            if not person["member"]:
                if user and not (user.get("Policy") or {}).get("IsDisabled"):
                    _policy(port, token, user, IsDisabled=True)
                    _sign_out(port, token, str(user["Id"]))
                person_logins.forget(ctx.app.id, username, paths)
                continue
            password = login["password"] if login else secrets.token_urlsafe(24)
            if user is None:
                user = _call(
                    port, "/Users/New", method="POST", data={"Name": username, "Password": password}, token=token
                )
            elif login is None:
                # Back after leaving, or made by hand: a fresh password, saved to their vault.
                _set_password(port, token, str(user["Id"]), password)
            _policy(port, token, user, IsAdministrator=person["admin"], IsDisabled=False)
            if login is None:
                person_logins.put(ctx.app.id, username, username, password, paths)

    def connector_credentials(self, app: App, connector_id: str, paths: RuntimePaths) -> dict[str, str]:
        """The installing owner's own chat sign-in (everyone else gets theirs per person)."""
        owner = (onboarding_state.read(app.id, paths).get("owner") or {}).get("username")
        if not owner:
            raise RuntimeError("Jellyfin's owner is not known yet; reinstall Jellyfin to record it.")
        return _chat_token(app.manifest.service.local_port, app, str(owner), paths)

    def person_connector_credentials(
        self, app: App, connector_id: str, person: dict[str, str], paths: RuntimePaths
    ) -> dict[str, str]:
        return _chat_token(app.manifest.service.local_port, app, person["username"], paths)
