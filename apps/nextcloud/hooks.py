"""Nextcloud's own steps for Mu3Lab: where a person's files are, unpacking exports into them, and
one person's whole Nextcloud out and back in when they leave for good."""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App

SCRIPT = Path(__file__).resolve().parent / "scripts" / "import-zip.php"
PERSON_SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.sh"
FILES = "files"  # in their export: their Nextcloud files as they were
CALENDARS = "calendars"  # one .ics per calendar
CONTACTS = "contacts"  # one .vcf per address book
NAMES = "names.json"  # each calendar's and address book's own name
# A whole person's files can be large.
PERSON_TIMEOUT = 12 * 3600
DAV = "{DAV:}"
# Nextcloud makes these itself (birthdays from contacts, everyone in the system, recently contacted).
GENERATED = frozenset({"contact_birthdays"})
# Unpacking a large export takes a while; each zip is read once.
UNPACK_TIMEOUT = 6 * 3600


def _data(app: App, paths: RuntimePaths) -> Path:
    # Nextcloud's data folder, wherever Settings > Storage put it (ctl/drives/libraries.py).
    return libraries.real(paths.data / (app.manifest.data_dir or app.id) / "html" / "data", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        "app", ["sh", "-s", "--"], PERSON_SCRIPT.read_text(), ctx.log, args=list(args), timeout=PERSON_TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Nextcloud didn't finish.")
    return result.outputs


@contextmanager
def _password(ctx: HookContext, username: str) -> Iterator[tuple[str, str]]:
    """A short-lived app password for ``username``, as (Basic auth header, DAV base); deleted after."""
    token = _step(ctx, "token", username)["token"]
    auth = "Basic " + base64.b64encode(f"{username}:{token}".encode()).decode()
    base = f"http://127.0.0.1:{ctx.app.manifest.service.local_port}"
    try:
        yield auth, base
    finally:
        try:
            _dav(base + "/ocs/v2.php/core/apppassword", auth, "DELETE", headers={"OCS-APIRequest": "true"})
        except RuntimeError:
            ctx.log("The short-lived Nextcloud app password could not be removed; it is named Mu3Lab export.")


def _dav(url: str, auth: str, method: str = "GET", body: bytes | None = None, headers: dict | None = None) -> bytes:
    request = urllib.request.Request(url, data=body, method=method, headers={"Authorization": auth, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Nextcloud refused {method} {unquote(url.split('/remote.php')[-1])}: {exc}") from exc


def _collections(base: str, auth: str, path: str, kind: str) -> dict[str, str]:
    """The person's calendars or address books under ``path``, as {uri: their own name}."""
    reply = _dav(
        base + path,
        auth,
        "PROPFIND",
        b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:displayname/></d:prop></d:propfind>',
        {"Depth": "1", "Content-Type": "application/xml"},
    )
    found = {}
    for response in ET.fromstring(reply).iter(f"{DAV}response"):
        href = unquote(response.findtext(f"{DAV}href") or "").rstrip("/")
        types = response.find(f".//{DAV}resourcetype")
        if types is None or not any(child.tag.endswith(kind) for child in types):
            continue
        uri = href.rsplit("/", 1)[-1]
        if uri not in GENERATED and not uri.startswith(("z-server-generated--", "z-app-generated--")):
            found[uri] = response.findtext(f".//{DAV}displayname") or ""
    return found


def _cards(text: str) -> list[str]:
    return re.findall(r"BEGIN:VCARD.*?END:VCARD\r?\n?", text, re.DOTALL)


def _export(ctx: HookContext, username: str, folder: Path) -> tuple[int, int, int]:
    """Their files (by the file mover, as Nextcloud's files are its own user's), calendars and contacts."""
    (folder / FILES).mkdir(parents=True, exist_ok=True)
    transfer.mover(
        [f"cp -a /from/. /to/ && chown -R {os.getuid()}:{os.getgid()} /to"],
        [(_data(ctx.app, RuntimePaths()) / username / "files", "/from", True), (folder / FILES, "/to", False)],
        ctx.log,
        shell=True,
        timeout=PERSON_TIMEOUT,
    )
    files = sum(1 for item in (folder / FILES).rglob("*") if item.is_file())
    names: dict[str, dict[str, str]] = {CALENDARS: {}, CONTACTS: {}}
    events = cards = 0
    with _password(ctx, username) as (auth, base):
        for kind, path, part, suffix in (
            (CALENDARS, f"/remote.php/dav/calendars/{quote(username)}/", "calendar", "ics"),
            (CONTACTS, f"/remote.php/dav/addressbooks/users/{quote(username)}/", "addressbook", "vcf"),
        ):
            (folder / kind).mkdir(exist_ok=True)
            for uri, name in _collections(base, auth, path, part).items():
                text = _dav(f"{base}{path}{quote(uri)}?export", auth).decode()
                (folder / kind / f"{uri}.{suffix}").write_text(text)
                names[kind][uri] = name
                if kind == CALENDARS:
                    events += text.count("BEGIN:VEVENT") + text.count("BEGIN:VTODO")
                else:
                    cards += len(_cards(text))
    (folder / NAMES).write_text(json.dumps(names, indent=2))
    return files, events, cards


def _restore(ctx: HookContext, username: str, folder: Path) -> tuple[int, int, int]:
    files = sum(1 for item in (folder / FILES).rglob("*") if item.is_file())
    if files:
        transfer.mover(
            ["mkdir -p /to && cp -a /from/. /to/ && chown -R 33:33 /to"],
            [(folder / FILES, "/from", True), (_data(ctx.app, RuntimePaths()) / username / "files", "/to", False)],
            ctx.log,
            shell=True,
            timeout=PERSON_TIMEOUT,
        )
        _step(ctx, "scan", username)
    names = json.loads((folder / NAMES).read_text()) if (folder / NAMES).is_file() else {}
    events = cards = 0
    for path in sorted((folder / CALENDARS).glob("*.ics")):
        _step(ctx, "calendar", username, path.stem)
        result = ctx.compose.run_script(
            "app",
            ["runuser", "-u", "www-data", "--", "php", "/var/www/html/occ", "calendar:import", "--errors=0"],
            path.read_text(),
            ctx.log,
            args=[username, path.stem],
            timeout=PERSON_TIMEOUT,
        )
        if not result.ok:
            name = names.get(CALENDARS, {}).get(path.stem) or path.stem
            raise RuntimeError(f"Nextcloud didn't take the calendar {name}.")
        text = path.read_text()
        events += text.count("BEGIN:VEVENT") + text.count("BEGIN:VTODO")
    with _password(ctx, username) as (auth, base):
        for path in sorted((folder / CONTACTS).glob("*.vcf")):
            _step(ctx, "addressbook", username, path.stem)
            book = f"{base}/remote.php/dav/addressbooks/users/{quote(username)}/{quote(path.stem)}/"
            for number, card in enumerate(_cards(path.read_text())):
                uid = re.search(r"^UID:(.+?)\r?$", card, re.MULTILINE)
                name = re.sub(r"[^\w.-]", "_", uid.group(1).strip() if uid else f"brought-back-{number}")
                _dav(f"{book}{name}.vcf", auth, "PUT", card.encode(), {"Content-Type": "text/vcard; charset=utf-8"})
                cards += 1
    return files, events, cards


class Hooks(AppHooks):
    person_data = "Files, calendars and contacts"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if _step(ctx, "exists", person["username"]).get("exists") != "yes":
            return "They had no Nextcloud account."
        files, events, cards = _export(ctx, person["username"], folder)
        return f"{files} files, {events} calendar events and {cards} contacts."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["username"])
        return (
            "They had no Nextcloud account." if done.get("none") else "Their Nextcloud account and files are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / NAMES).is_file():
            return "There was nothing of theirs in Nextcloud."
        if _step(ctx, "exists", person["username"]).get("exists") != "yes":
            raise NotYet("They haven't opened Nextcloud yet.")
        files, events, cards = _restore(ctx, person["username"], folder)
        return f"{files} files, {events} calendar events and {cards} contacts are back."

    def person_folder(self, app: App, username: str, paths: RuntimePaths) -> Path | None:
        return _data(app, paths) / username / "files"

    def run_import(
        self, ctx: HookContext, import_id: str, files: Path, names: list[str], person: dict[str, str]
    ) -> str:
        if import_id != "files":
            return super().run_import(ctx, import_id, files, names, person)
        # Into one new folder, so nothing already there is touched: "Imported/Takeout 2026-12-01".
        stem = PurePosixPath(names[0]).stem if len(names) == 1 else "Files"
        into = f"Imported/{stem}"
        result = ctx.compose.run_script(
            "app",
            ["runuser", "-u", "www-data", "--", "php", "--"],
            SCRIPT.read_text(),
            ctx.log,
            args=[person["username"], into, *names],
            timeout=UNPACK_TIMEOUT,
        )
        if not result.ok:
            raise RuntimeError(result.error or "Nextcloud could not unpack the export.")
        count = int(result.outputs.get("files") or 0)
        return f"{count} file{' is' if count == 1 else 's are'} in your Nextcloud, in {into}."
