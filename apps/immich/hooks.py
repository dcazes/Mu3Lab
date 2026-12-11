"""Immich creates its administrator only through its password sign-up API.

Mu3Lab signs up the owner with a generated password, marks onboarding done,
and saves the login so the owner is never asked for it. The
``password_login_off_after_setup`` rule then switches password login off,
leaving Authentik as the only way in.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.engine.loopback import LoopbackError, request
from ctl.host import actions
from ctl.store import onboarding as onboarding_state

ROOT = Path(__file__).resolve().parents[2]
KEY_SCRIPT = Path(__file__).resolve().parent / "scripts" / "import-key.sh"
# immich-go, built from its release (platform/photo-import); it reads the export where it is.
IMPORTER = ROOT / "platform" / "photo-import" / "docker-compose.yml"
IMPORT_TIMEOUT = 24 * 3600


NOT_OPENED = "sign in once first"


@contextmanager
def _key(ctx: HookContext, email: str) -> Iterator[str]:
    """A short-lived Immich key for ``email`` ("--admin": Immich's first administrator), removed after."""
    script = KEY_SCRIPT.read_text()
    made = ctx.compose.run_script("database", ["sh", "-s", "--"], script, ctx.log, args=["create", email])
    key = made.outputs.get("api_key", "")
    if not made.ok or not key:
        if NOT_OPENED in (made.error or ""):
            raise NotYet(made.error)
        raise RuntimeError(made.error or "Immich could not make a key.")
    try:
        yield key
    finally:
        removed = ctx.compose.run_script("database", ["sh", "-s", "--"], script, ctx.log, args=["remove", email])
        if not removed.ok:
            ctx.log("Mu3Lab's short-lived Immich key could not be removed; it is named Mu3Lab import in Immich.")


def _go(ctx: HookContext, service: str, folder: Path, key: str, args: list[str]) -> list[str]:
    """Run immich-go (platform/photo-import) as ``service`` on ``folder``; returns its log lines."""
    lines: list[str] = []

    def log(line: str) -> None:
        # Never let the key reach the job log, whatever the tool prints.
        clean = line.replace(key, "[key]")
        lines.append(clean)
        ctx.log(clean)

    rc, _output = actions.docker_cmd_stream(
        ["docker", "compose", "-f", str(IMPORTER), "run", "--rm", "--no-deps", service, *args],
        log,
        timeout=IMPORT_TIMEOUT,
        env={"IMMICH_KEY": key, "MU3LAB_IMPORT_FOLDER": str(folder)},
        context=actions.project_context(ctx.project),
    )
    if rc:
        raise RuntimeError("immich-go stopped: " + (lines[-1] if lines else "it did not finish."))
    return lines


def _count(lines: list[str], word: str) -> int | None:
    return next(
        (
            int(found.group(1))
            for line in reversed(lines)
            if (found := re.search(rf"{word}\D{{0,20}}(\d+)", line, re.IGNORECASE))
        ),
        None,
    )


def _admin(port: int, key: str, path: str, method: str = "GET", data: object = None) -> Any:
    request_ = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={"x-api-key": key, "Accept": "application/json", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request_, timeout=60) as response:
            raw = response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Immich didn't answer: {exc}") from exc
    return json.loads(raw) if raw else None


LIBRARY = "library.json"  # each photo's file, dates, favourite, archive and description; their albums
FILES = "files"
PAGE = 1000
CHUNK = 1024 * 1024
# What Immich's search returns per call is one visibility; locked photos need the person's PIN, so stay.
VISIBILITIES = ("timeline", "archive", "hidden")


def _search(port: int, key: str, filters: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    page: int | None = 1
    while page:
        reply = _admin(port, key, "/api/search/metadata", method="POST", data={**filters, "page": page, "size": PAGE})
        assets = (reply or {}).get("assets") or {}
        found.extend(assets.get("items") or [])
        page = int(assets["nextPage"]) if assets.get("nextPage") else None
    return found


def _assets(port: int, key: str) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for visibility in VISIBILITIES:
        for item in _search(port, key, {"visibility": visibility, "withExif": True}):
            found[item["id"]] = item
    return list(found.values())


def _download(port: int, key: str, asset_id: str, target: Path) -> None:
    request_ = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/assets/{asset_id}/original", headers={"x-api-key": key}
    )
    partial = target.with_name(target.name + ".part")
    try:
        with urllib.request.urlopen(request_, timeout=600) as response, partial.open("wb") as out:
            while chunk := response.read(CHUNK):
                out.write(chunk)
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Immich didn't send a photo: {exc}") from exc
    partial.replace(target)


def _upload(port: int, key: str, path: Path, fields: dict[str, str]) -> dict[str, Any]:
    """One file into the key's owner's library, sent in pieces (videos can be large)."""
    boundary = uuid.uuid4().hex
    head = b"".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    )
    head += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="assetData"; '
        f'filename="{path.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
    ).encode()
    tail = f"\r\n--{boundary}--\r\n".encode()

    def body() -> Iterator[bytes]:
        yield head
        with path.open("rb") as source:
            while chunk := source.read(CHUNK):
                yield chunk
        yield tail

    request_ = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/assets",
        data=body(),
        headers={
            "x-api-key": key,
            "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(head) + path.stat().st_size + len(tail)),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request_, timeout=3600) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"Immich didn't take {path.name}: {exc}") from exc


def _export(port: int, key: str, folder: Path, log) -> int:
    """Every photo and video of the key's owner, by its original name, with what Immich knows of it."""
    files = folder / FILES
    files.mkdir(parents=True, exist_ok=True)
    kept = []
    for number, asset in enumerate(_assets(port, key), 1):
        name = re.sub(r"[/\\\x00]", "_", str(asset.get("originalFileName") or asset["id"]))
        target = files / asset["id"] / name
        target.parent.mkdir(exist_ok=True)
        if not target.is_file():  # an export picked up again skips what it already has
            _download(port, key, asset["id"], target)
        if number % 200 == 0:
            log(f"{number} photos and videos so far.")
        kept.append(
            {
                "id": asset["id"],
                "file": f"{FILES}/{asset['id']}/{name}",
                "created": asset.get("fileCreatedAt") or "",
                "modified": asset.get("fileModifiedAt") or "",
                "favourite": bool(asset.get("isFavorite")),
                "visibility": asset.get("visibility") or "timeline",
                "description": (asset.get("exifInfo") or {}).get("description") or "",
            }
        )
    me = (_admin(port, key, "/api/users/me") or {}).get("id")
    albums = []
    for album in _admin(port, key, "/api/albums") or []:
        full = _admin(port, key, f"/api/albums/{album['id']}") or {}
        owners = [item["user"]["id"] for item in full.get("albumUsers") or [] if item.get("role") == "owner"]
        if me not in owners:  # albums others shared with them stay theirs
            continue
        inside = {
            item["id"]
            for visibility in VISIBILITIES
            for item in _search(port, key, {"albumIds": [album["id"]], "visibility": visibility})
        }
        albums.append(
            {
                "name": full.get("albumName") or "",
                "description": full.get("description") or "",
                "assets": sorted(inside),
            }
        )
    (folder / LIBRARY).write_text(json.dumps({"assets": kept, "albums": albums}, indent=2))
    return len(kept)


def _restore(port: int, key: str, folder: Path, log) -> int:
    library = json.loads((folder / LIBRARY).read_text())
    made: dict[str, str] = {}
    for number, item in enumerate(library["assets"], 1):
        fields = {
            "deviceAssetId": item["id"],
            "deviceId": "mu3lab-bring-back",
            "fileCreatedAt": item["created"],
            "fileModifiedAt": item["modified"] or item["created"],
            "isFavorite": "true" if item["favourite"] else "false",
            "visibility": item["visibility"],
        }
        # Already there (an earlier try, or the same photo twice): Immich answers with that one.
        made[item["id"]] = _upload(port, key, folder / item["file"], fields)["id"]
        if item["description"]:
            _admin(
                port, key, f"/api/assets/{made[item['id']]}", method="PUT", data={"description": item["description"]}
            )
        if number % 200 == 0:
            log(f"{number} photos and videos back so far.")
    existing = {album.get("albumName"): album["id"] for album in _admin(port, key, "/api/albums") or []}
    for album in library["albums"]:
        ids = [made[old] for old in album["assets"] if old in made]
        if album["name"] in existing:
            _admin(port, key, f"/api/albums/{existing[album['name']]}/assets", method="PUT", data={"ids": ids})
        else:
            _admin(
                port,
                key,
                "/api/albums",
                method="POST",
                data={"albumName": album["name"], "description": album["description"], "assetIds": ids},
            )
    if len(made) != len(library["assets"]):
        raise RuntimeError(f"Only {len(made)} of {len(library['assets'])} photos and videos went back.")
    return len(made)


class Hooks(AppHooks):
    person_data = "Photos and videos, with their dates, favourites, descriptions and albums"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        port = ctx.app.manifest.service.local_port
        try:
            with _key(ctx, person["email"]) as key:
                count = _export(port, key, folder, ctx.log)
        except NotYet:
            return "They never opened Immich, so there were no photos."
        return f"{count} photos and videos, with their albums."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        port = ctx.app.manifest.service.local_port
        with _key(ctx, "--admin") as key:
            users = _admin(port, key, "/api/admin/users?withDeleted=true") or []
            found = next(
                (user for user in users if str(user.get("email", "")).lower() == person["email"].lower()),
                None,
            )
            if not found:
                return "They had no Immich account."
            # force: their photos and videos go too, not only the account.
            _admin(port, key, f"/api/admin/users/{found['id']}", method="DELETE", data={"force": True})
        return "Their Immich account, photos and videos are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / LIBRARY).is_file():
            return "There were no photos of theirs."
        with _key(ctx, person["email"]) as key:
            count = _restore(ctx.app.manifest.service.local_port, key, folder, ctx.log)
        return f"{count} photos and videos are back, with their albums."

    def bootstrap_account(self, ctx: HookContext) -> str:
        assert ctx.owner is not None and ctx.facts is not None
        port = ctx.app.manifest.service.local_port
        paths = ctx.facts.paths
        try:
            config = request(port, "/api/server/config")
            record = onboarding_state.read(ctx.app.id, paths)
            # An existing installation never gets a new administrator or password.
            if config.get("isInitialized") and (record.get("provisioned") or not record.get("password")):
                return "Existing Immich administrator kept; Open uses Authentik."
            login = onboarding_state.prepare_login(ctx.app.id, paths)
            email = ctx.owner["email"]
            if not config.get("isInitialized"):
                name = ctx.owner["display_name"] or ctx.owner["username"]
                body = {"email": email, "name": name, "password": login["password"]}
                request(port, "/api/auth/admin-sign-up", method="POST", data=body)
            auth = request(port, "/api/auth/login", method="POST", data={"email": email, "password": login["password"]})
            token = auth.get("accessToken", "")
            if not token or not auth.get("isAdmin"):
                ctx.fail(
                    "account_bootstrap", "account_provisioning_failed", "Immich did not confirm its administrator."
                )
            try:
                request(port, "/api/users/me/onboarding", method="PUT", data={"isOnboarded": True}, token=token)
                url = ctx.facts.public_url(ctx.app) + "/auth/login?autoLaunch=0"
                onboarding_state.complete_login(ctx.app.id, email, url, paths)
            finally:
                request(port, "/api/auth/logout", method="POST", token=token)
        except LoopbackError as exc:
            ctx.fail("account_bootstrap", "account_provisioning_failed", str(exc))
        return "Immich administrator created and onboarding finished; Open uses Authentik."

    def run_import(
        self, ctx: HookContext, import_id: str, files: Path, names: list[str], person: dict[str, str]
    ) -> str:
        """Google Photos: immich-go uploads a Takeout into the person's own Immich, with each photo's
        date, place and albums, using a key made for this import and removed after it."""
        if import_id != "google-photos":
            return super().run_import(ctx, import_id, files, names, person)
        try:
            with _key(ctx, person["email"]) as key:
                lines = _go(ctx, "importer", files, key, [f"/takeout/{name}" for name in names])
        except NotYet as exc:
            raise RuntimeError(str(exc)) from exc
        uploaded = _count(lines, "uploaded")
        return (
            f"{uploaded} photos and videos are in your Immich, with their albums."
            if uploaded is not None
            else "Your photos and videos are in your Immich, with their albums."
        )
