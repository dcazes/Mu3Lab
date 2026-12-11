"""Outline's steps for leaving for good (ctl/household/departures.py).

Everything a person wrote is exported as Markdown through Outline's API with a short-lived key of
theirs (scripts/person-data.js), with an index of each document's collection and parent, so it can
be written back into their new account the same way: private collections stay private.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.js"
INDEX = "documents.json"
PAGE = 100


def _step(ctx: HookContext, step: str, email: str) -> dict[str, str]:
    result = ctx.compose.run_script("outline", ["node", "-"], SCRIPT.read_text(), ctx.log, args=[step, email])
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Outline didn't finish.")
    return result.outputs


@contextmanager
def _key(ctx: HookContext, email: str) -> Iterator[str]:
    key = _step(ctx, "key", email)["api_key"]
    try:
        yield key
    finally:
        _step(ctx, "unkey", email)


def _call(ctx: HookContext, key: str, method: str, body: dict[str, Any]) -> Any:
    request = urllib.request.Request(
        f"http://127.0.0.1:{ctx.app.manifest.service.local_port}/api/{method}",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read()).get("data")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"Outline refused {method}: {exc}") from exc


def _all(ctx: HookContext, key: str, method: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    while True:
        page = _call(ctx, key, method, {**body, "limit": PAGE, "offset": len(found)}) or []
        found.extend(page)
        if len(page) < PAGE:
            return found


def _file_name(title: str, used: set[str]) -> str:
    stem = re.sub(r"[^\w .-]", "", title).strip()[:80] or "Untitled"
    name, number = f"{stem}.md", 1
    while name.lower() in used:
        number += 1
        name = f"{stem} ({number}).md"
    used.add(name.lower())
    return name


def _export(ctx: HookContext, key: str, folder: Path) -> int:
    """Write every document the key's owner wrote as Markdown, with an index; returns how many."""
    me = (_call(ctx, key, "auth.info", {}) or {}).get("user") or {}
    collections = {item["id"]: item for item in _all(ctx, key, "collections.list", {})}
    folder.mkdir(parents=True, exist_ok=True)
    used: set[str] = set()
    index = []
    for document in _all(ctx, key, "documents.list", {"userId": me.get("id")}):
        name = _file_name(document.get("title") or "Untitled", used)
        (folder / name).write_text(_call(ctx, key, "documents.export", {"id": document["id"]}) or "")
        collection = collections.get(document.get("collectionId") or "") or {}
        index.append(
            {
                "id": document["id"],
                "title": document.get("title") or "",
                "file": name,
                "parent": document.get("parentDocumentId") or "",
                "collection": collection.get("name") or "",
                "private": collection.get("permission") is None,
                "created_at": document.get("createdAt") or "",
            }
        )
    (folder / INDEX).write_text(json.dumps(index, indent=2))
    return len(index)


class Hooks(AppHooks):
    person_data = "Notes and documents they wrote, with their journal and dreams"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        try:
            with _key(ctx, person["email"]) as key:
                count = _export(ctx, key, folder)
        except NotYet:
            return "They never opened Outline, so there were no notes."
        return f"{count} notes and documents."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        found = _step(ctx, "private", person["email"])
        if found.get("none"):
            return "They had no Outline account."
        private = [item for item in found.get("collections", "").split(",") if item]
        if private:
            with _key(ctx, person["email"]) as key:
                for collection in private:
                    _call(ctx, key, "collections.delete", {"id": collection})
        with _key(ctx, "--admin") as key:
            _call(ctx, key, "users.delete", {"id": found["user"]})
        count = f"{len(private)} private collection{'' if len(private) == 1 else 's'}"
        return f"Their Outline account and {count} are deleted; what they wrote in shared collections stays."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        index = json.loads((folder / INDEX).read_text()) if (folder / INDEX).is_file() else []
        # What they wrote in shared collections stayed with the household when they were deleted;
        # their export keeps a copy of it, and only their private collections go back.
        index = [item for item in index if item["private"]]
        if not index:
            return "There were no notes of theirs."
        with _key(ctx, person["email"]) as key:
            collections = {item["name"]: item["id"] for item in _all(ctx, key, "collections.list", {})}
            made: dict[str, str] = {}
            # Parents before their children, so each one can be put back under its parent.
            waiting = list(index)
            while waiting:
                ready = [item for item in waiting if not item["parent"] or item["parent"] in made]
                ready = ready or waiting  # a parent that wasn't theirs: put the rest at the top
                for item in ready:
                    waiting.remove(item)
                    name = item["collection"] or "Brought back"
                    if name not in collections:
                        created = _call(
                            ctx,
                            key,
                            "collections.create",
                            {"name": name, "permission": None if item["private"] else "read_write", "sharing": False},
                        )
                        collections[name] = created["id"]
                    text = (folder / item["file"]).read_text()
                    # Outline's export starts with the title as a heading; the title is set on its own.
                    heading = f"# {item['title']}"
                    if text.startswith(heading):
                        text = text[len(heading) :].lstrip("\n")
                    body: dict[str, Any] = {
                        "title": item["title"],
                        "text": text,
                        "collectionId": collections[name],
                        "publish": True,
                    }
                    if made.get(item["parent"]):
                        body["parentDocumentId"] = made[item["parent"]]
                    made[item["id"]] = (_call(ctx, key, "documents.create", body) or {}).get("id", "")
        return f"{len(made)} notes and documents are back."
