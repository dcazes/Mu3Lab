"""Nextcloud share links made by Mu3Lab, as the person whose files they are.

Each household member gets one Nextcloud app password named "Mu3Lab Sharing", made with
Nextcloud's own ``occ user:auth-tokens:add`` the first time they share (as the calendar does,
``ctl.calendars.nextcloud_calendar.auto_connect``), and kept encrypted in Mu3Lab's secret store. With it
Mu3Lab lists their files (WebDAV) and makes, changes and stops their public links (Nextcloud's
sharing API), so a link belongs to that person in Nextcloud just like one they made there.

Files from the person's own device go into their Nextcloud first, through Nextcloud's chunked
upload (WebDAV), so they can be sent like any other file there.

Links point at Nextcloud's tailnet address, so only people on the tailnet, or with this machine
shared to them in Tailscale, can open them (``ctl.sharing.outside_sharing``).
"""

from __future__ import annotations

import contextlib
import posixpath
import secrets
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from ctl.calendars.nextcloud_calendar import _USERNAME, BASE
from ctl.catalog.platform_apps import by_capability
from ctl.host.runtime import RuntimePaths
from ctl.store.secrets import SecretStore

SCOPE = "nextcloud-sharing"
TOKEN_NAME = "Mu3Lab Sharing"
TIMEOUT = 30
# Uploads go in pieces: Nextcloud's Apache refuses one request over about 1 GB, and a piece that
# fails is the only part lost. Each piece is held in memory while it is sent.
CHUNK_BYTES = 32 * 1024 * 1024
UPLOAD_TIMEOUT = httpx.Timeout(TIMEOUT, read=300.0, write=300.0)
OCS = {"OCS-APIRequest": "true", "Accept": "application/json"}
SHARES = f"{BASE}/ocs/v2.php/apps/files_sharing/api/v1/shares"
# Nextcloud's link permissions: download only, or upload only into a folder ("file drop").
PERMISSIONS = {"download": 1, "collect": 4}
LINK_TYPE = 3
_DAV = "{DAV:}"
_OC = "{http://owncloud.org/ns}"
_PROPFIND = (
    '<?xml version="1.0"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:prop><d:resourcetype/><d:getcontentlength/><d:getlastmodified/><d:getcontenttype/>"
    "<oc:size/><oc:permissions/></d:prop></d:propfind>"
)


class SharingError(RuntimeError):
    """A sharing step that could not be done, in words the person can act on."""

    def __init__(self, message: str, status: int = 503) -> None:
        super().__init__(message)
        self.status = status


def _project(paths: RuntimePaths):
    return paths.projects / by_capability("files_calendar").id


def installed(paths: RuntimePaths | None = None) -> bool:
    paths = paths or RuntimePaths()
    try:
        return (_project(paths) / "docker-compose.yml").is_file()
    except ValueError:
        return False


def _saved(owner_uid: str, paths: RuntimePaths) -> dict[str, str]:
    value = SecretStore(paths).get(SCOPE, owner_uid)
    return value if isinstance(value, dict) and value.get("username") and value.get("token") else {}


def _make_key(owner_uid: str, username: str, paths: RuntimePaths) -> dict[str, str]:
    """A new "Mu3Lab Sharing" app password for this person, checked and saved."""
    from ctl.tasks import actions

    if not installed(paths):
        raise SharingError("Nextcloud is not installed yet.", 409)
    rc, output = actions.compose_exec(
        _project(paths),
        "app",
        [
            "runuser",
            "-u",
            "www-data",
            "--",
            "php",
            "occ",
            "user:auth-tokens:add",
            username,
            f"--name={TOKEN_NAME}",
            "--no-interaction",
        ],
        lambda _line: None,
        timeout=120,
    )
    token = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "") if not rc else ""
    if rc or len(token) < 20 or any(char.isspace() for char in token):
        # Nextcloud makes a person's account the first time they open it.
        raise SharingError("Open Nextcloud once first, so it has your account, then try again.", 409)
    try:
        response = httpx.get(
            f"{BASE}/ocs/v2.php/cloud/user",
            params={"format": "json"},
            headers=OCS,
            auth=(username, token),
            timeout=TIMEOUT,
        )
        canonical = str(response.json()["ocs"]["data"]["id"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        _forget_token(username, token)
        raise SharingError("Nextcloud could not be reached. Is it running?") from None
    if canonical != username:
        _forget_token(username, token)
        raise SharingError("Nextcloud named a different account for you.", 409)
    value = {"username": username, "token": token}
    SecretStore(paths).put(SCOPE, owner_uid, value)
    return value


def _forget_token(username: str, token: str) -> bool:
    """Delete an app password in Nextcloud; True when Nextcloud confirmed it."""
    try:
        response = httpx.delete(
            f"{BASE}/ocs/v2.php/core/apppassword",
            params={"format": "json"},
            headers=OCS,
            auth=(username, token),
            timeout=TIMEOUT,
        )
    except httpx.HTTPError:
        return False
    return response.status_code in {200, 204, 401}


class Session:
    """One person's Nextcloud files and links, through their "Mu3Lab Sharing" app password."""

    def __init__(self, owner_uid: str, username: str, paths: RuntimePaths | None = None) -> None:
        if not owner_uid or not _USERNAME.fullmatch(username or ""):
            raise SharingError("Mu3Lab could not tell who you are in Nextcloud; sign in again.", 403)
        self.paths = paths or RuntimePaths()
        self.owner_uid = owner_uid
        saved = _saved(owner_uid, self.paths)
        if saved and saved["username"] != username:
            saved = {}
        self.key = saved or _make_key(owner_uid, username, self.paths)

    @property
    def username(self) -> str:
        return self.key["username"]

    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in (1, 2):
            try:
                response = httpx.request(
                    method, url, auth=(self.key["username"], self.key["token"]), timeout=TIMEOUT, **kwargs
                )
            except httpx.HTTPError:
                raise SharingError("Nextcloud could not be reached. Is it running?") from None
            if response.status_code != 401 or attempt == 2:
                return response
            # The app password was deleted in Nextcloud (Settings, Security): make a new one once.
            self.key = _make_key(self.owner_uid, self.key["username"], self.paths)
        raise AssertionError("unreachable")

    def _ocs(self, method: str, url: str, **kwargs) -> Any:
        response = self._send(method, url, headers=OCS, params={"format": "json"}, **kwargs)
        try:
            body = response.json()["ocs"]
        except (ValueError, KeyError, TypeError):
            raise SharingError(f"Nextcloud answered {response.status_code}.") from None
        meta = body.get("meta") or {}
        if response.status_code == 404 or meta.get("statuscode") == 404:
            return None
        if response.status_code >= 400 or meta.get("status") != "ok":
            message = str(meta.get("message") or f"Nextcloud answered {response.status_code}.")
            raise SharingError(message, 422 if response.status_code < 500 else 503)
        return body.get("data")

    # ----------------------------------------------------------------- files

    def _dav(self, path: str) -> str:
        return f"{BASE}/remote.php/dav/files/{quote(self.username)}/{quote(path)}"

    def browse(self, path: str = "") -> list[dict[str, Any]]:
        """What is in one of this person's Nextcloud folders: folders first, then files, by name."""
        path = clean_path(path)
        response = self._send(
            "PROPFIND", self._dav(path), headers={"Depth": "1", "Content-Type": "application/xml"}, content=_PROPFIND
        )
        if response.status_code == 404:
            raise SharingError("That folder is not in your Nextcloud any more.", 404)
        if response.status_code != 207:
            raise SharingError(f"Nextcloud answered {response.status_code} listing your files.")
        try:
            root = ET.fromstring(response.content)
        except ET.ParseError:
            raise SharingError("Nextcloud's list of your files could not be read.") from None
        base = urlsplit(self._dav(path)).path.rstrip("/")
        found: list[dict[str, Any]] = []
        for item in root.findall(f"{_DAV}response"):
            href = unquote((item.findtext(f"{_DAV}href") or "").rstrip("/"))
            if href == unquote(base) or not href:
                continue
            prop = item.find(f"{_DAV}propstat/{_DAV}prop")
            if prop is None:
                continue
            folder = prop.find(f"{_DAV}resourcetype/{_DAV}collection") is not None
            size = prop.findtext(f"{_OC}size") or prop.findtext(f"{_DAV}getcontentlength") or "0"
            name = href.rsplit("/", 1)[-1]
            found.append(
                {
                    "name": name,
                    "path": posixpath.join(path, name) if path else name,
                    "kind": "folder" if folder else "file",
                    "size": int(size) if size.isdigit() else 0,
                    "modified": _modified(prop.findtext(f"{_DAV}getlastmodified") or ""),
                    "type": "" if folder else str(prop.findtext(f"{_DAV}getcontenttype") or ""),
                    # Nextcloud's "R": this person may share it (a view-only shared folder still allows a link).
                    "shareable": "R" in (prop.findtext(f"{_OC}permissions") or "R"),
                }
            )
        found.sort(key=lambda entry: (entry["kind"] != "folder", str(entry["name"]).casefold()))
        return found

    # ----------------------------------------------------------------- uploads

    def upload_target(self, folder: str, name: str) -> tuple[str, str]:
        """Where a file from the person's device goes: ``folder``, under a name not already used there."""
        folder = clean_path(folder)
        name = clean_name(name)
        return folder, free_name((item["name"] for item in self.browse(folder)), name)

    async def upload(self, folder: str, name: str, chunks: AsyncIterator[bytes]) -> int:
        """Save the bytes as a new file, through Nextcloud's chunked upload; returns its size.

        ``upload_target`` comes first: it picks the name, and it renews the app password if needed.
        Anything that stops the upload part way (the browser leaving included) deletes the pieces.
        """
        path = posixpath.join(folder, name) if folder else name
        headers = {"Destination": self._dav(path)}
        upload = f"{BASE}/remote.php/dav/uploads/{quote(self.username)}/mu3lab-{secrets.token_hex(12)}"
        size = 0
        async with httpx.AsyncClient(auth=(self.key["username"], self.key["token"]), timeout=UPLOAD_TIMEOUT) as client:
            started = False
            try:
                _saved_ok(await client.request("MKCOL", upload, headers=headers), {201})
                started = True
                number = 0
                buffer = bytearray()

                async def send(piece: bytes) -> None:
                    nonlocal number
                    number += 1
                    _saved_ok(await client.put(f"{upload}/{number}", content=piece, headers=headers), {201, 204})

                async for data in chunks:
                    buffer += data
                    size += len(data)
                    while len(buffer) >= CHUNK_BYTES:
                        await send(bytes(buffer[:CHUNK_BYTES]))
                        del buffer[:CHUNK_BYTES]
                if not size:
                    raise SharingError("That file is empty.", 422)
                if buffer:
                    await send(bytes(buffer))
                done = await client.request(
                    "MOVE", f"{upload}/.file", headers={**headers, "OC-Total-Length": str(size)}
                )
                _saved_ok(done, {201, 204})
            except BaseException as exc:
                if started:
                    with contextlib.suppress(httpx.HTTPError):
                        await client.request("DELETE", upload)
                if isinstance(exc, httpx.HTTPError):
                    raise SharingError("Nextcloud could not be reached. Is it running?") from None
                raise
        return size

    # ----------------------------------------------------------------- links

    def create_link(self, path: str, mode: str, expires: str, label: str) -> dict[str, Any]:
        """A new public link to one file or folder; ``expires`` is a date (YYYY-MM-DD) or ""."""
        path = clean_path(path)
        if not path:
            raise SharingError("Choose a file or folder inside your files, not all of them.", 422)
        if mode not in PERMISSIONS:
            raise SharingError("Choose whether they download it or add files to it.", 422)
        data = {"path": f"/{path}", "shareType": LINK_TYPE, "permissions": PERMISSIONS[mode], "label": label[:200]}
        if expires:
            data["expireDate"] = expires
        made = self._ocs("POST", SHARES, data=data)
        if not isinstance(made, dict) or not made.get("id") or not made.get("url"):
            raise SharingError(f"Nextcloud did not make a link for {path.rsplit('/', 1)[-1]}.")
        return {"id": str(made["id"]), "url": str(made["url"]), "expires": str(made.get("expiration") or "")[:10]}

    def set_expiry(self, share_id: str, expires: str) -> None:
        self._ocs("PUT", f"{SHARES}/{quote(share_id)}", data={"expireDate": expires})

    def delete_link(self, share_id: str) -> None:
        """Stop one link; one already gone in Nextcloud counts as stopped."""
        self._ocs("DELETE", f"{SHARES}/{quote(share_id)}")

    def link_ids(self) -> set[str]:
        """Every public link this person has in Nextcloud now, to forget ones stopped there."""
        data = self._ocs("GET", SHARES) or []
        return {str(item.get("id")) for item in data if isinstance(item, dict) and item.get("share_type") == LINK_TYPE}


def forget(owner_uid: str, paths: RuntimePaths | None = None) -> None:
    """Delete this person's "Mu3Lab Sharing" app password in Nextcloud, then Mu3Lab's copy."""
    paths = paths or RuntimePaths()
    saved = _saved(owner_uid, paths)
    # With Nextcloud removed, its app passwords went with it.
    if saved and installed(paths) and not _forget_token(saved["username"], saved["token"]):
        raise SharingError("Nextcloud could not confirm the sharing key was deleted; Mu3Lab will try again.")
    SecretStore(paths).delete(SCOPE, owner_uid)


def connected(owner_uid: str, paths: RuntimePaths | None = None) -> bool:
    return bool(_saved(owner_uid, paths or RuntimePaths()))


def clean_path(path: str) -> str:
    """A path inside someone's files, without leading or trailing slashes; never above their top."""
    path = str(path or "").replace("\\", "/").strip("/")
    if not path:
        return ""
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts) or any("\x00" in part for part in parts):
        raise SharingError("That is not a path inside your files.", 422)
    return "/".join(parts)


def clean_name(name: str) -> str:
    """A file name Nextcloud takes as it is: no folders in it, no control characters."""
    name = str(name or "").strip()
    if (
        not name
        or name in {".", ".."}
        or any(char in name for char in "/\\")
        or any(ord(char) < 32 for char in name)
        or len(name.encode()) > 250
    ):
        raise SharingError("Nextcloud can’t save a file with that name. Rename it and try again.", 422)
    return name


def free_name(taken: Iterable[str], name: str) -> str:
    """``name``, or "name (2).ext" and so on: never one already in the folder, whatever its case."""
    used = {item.casefold() for item in taken}
    if name.casefold() not in used:
        return name
    stem, dot, ext = name.rpartition(".")
    if not stem:
        stem, dot, ext = name, "", ""
    number = 2
    while f"{stem} ({number}){dot}{ext}".casefold() in used:
        number += 1
    return f"{stem} ({number}){dot}{ext}"


def _saved_ok(response: httpx.Response, ok: set[int]) -> None:
    """Nextcloud's answer to one upload step, in words the person can act on."""
    code = response.status_code
    if code in ok:
        return
    if code == 507:
        raise SharingError("There isn’t enough space in your Nextcloud for this file.", 422)
    if code == 403:
        raise SharingError("Nextcloud doesn’t let you add files to this folder.", 403)
    if code in {404, 409}:
        raise SharingError("That folder is not in your Nextcloud any more.", 404)
    if code == 413:
        raise SharingError("Nextcloud refused a file this large.", 422)
    raise SharingError(f"Nextcloud answered {code} saving the file.")


def _modified(text: str) -> str:
    try:
        return parsedate_to_datetime(text).astimezone(UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return ""


def today() -> str:
    return datetime.now(UTC).date().isoformat()
