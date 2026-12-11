"""Paperless-ngx's steps for leaving for good (ctl/household/departures.py).

A person's own documents leave as their original files, with each one's title, date, tags,
correspondent, type and notes, read through Paperless's API with their own token
(scripts/person-data.py). Coming back, each is uploaded again and Paperless's processing waited for;
deleting empties their documents from the trash too, then removes their account.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.py"
INDEX = "documents.json"
FILES = "files"
KINDS = {"tags": "tags", "correspondent": "correspondents", "document_type": "document_types"}
# Paperless reads each upload in the background; a large scan can take a few minutes.
PROCESSING = 600


def _step(ctx: HookContext, step: str, email: str) -> dict[str, str]:
    result = ctx.compose.run_script("webserver", ["python", "-"], SCRIPT.read_text(), ctx.log, args=[step, email])
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Paperless didn't finish.")
    return result.outputs


class _Api:
    def __init__(self, ctx: HookContext, key: str) -> None:
        self.base = f"http://127.0.0.1:{ctx.app.manifest.service.local_port}"
        self.headers = {"Authorization": f"Token {key}", "Accept": "application/json; version=9"}

    def call(self, path: str, method: str = "GET", data: Any = None, raw: bytes | None = None, kind: str = "") -> Any:
        headers = dict(self.headers)
        body = raw
        if data is not None:
            body, headers["Content-Type"] = json.dumps(data).encode(), "application/json"
        if kind:
            headers["Content-Type"] = kind
        request = urllib.request.Request(
            path if path.startswith("http") else self.base + path, data=body, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                out = response.read()
        except (urllib.error.URLError, OSError) as exc:
            raise RuntimeError(f"Paperless refused {method} {path.split('?')[0]}: {exc}") from exc
        if not out:
            return None
        try:
            return json.loads(out)
        except ValueError:
            return out

    def all(self, path: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        url: str | None = path + ("&" if "?" in path else "?") + "page_size=100"
        while url:
            page = self.call(url) or {}
            found.extend(page.get("results") or [])
            url = page.get("next")
        return found


def _names(api: _Api) -> dict[str, dict[int, str]]:
    return {field: {item["id"]: item["name"] for item in api.all(f"/api/{path}/")} for field, path in KINDS.items()}


def _upload(api: _Api, path: Path, fields: list[tuple[str, str]]) -> str:
    boundary = uuid.uuid4().hex
    body = b"".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields
    )
    body += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{path.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body += path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    task = api.call("/api/documents/post_document/", "POST", raw=body, kind=f"multipart/form-data; boundary={boundary}")
    return task.decode().strip('"') if isinstance(task, bytes) else str(task)


def _wait(api: _Api, task: str) -> int | None:
    """The new document's id once Paperless has read the upload; None for one it already had."""
    deadline = time.monotonic() + PROCESSING
    while time.monotonic() < deadline:
        found = api.call(f"/api/tasks/?task_id={urllib.parse.quote(task)}") or []
        state = found[0] if found else {}
        if state.get("status") == "SUCCESS":
            return int(state["related_document"]) if state.get("related_document") else None
        if state.get("status") == "FAILURE":
            if "duplicate" in str(state.get("result") or "").lower():
                return None
            raise RuntimeError(f"Paperless couldn't read a document: {state.get('result')}")
        time.sleep(2)
    raise RuntimeError("Paperless is still reading the documents; it will be tried again.")


class Hooks(AppHooks):
    person_data = "Documents, with their titles, dates, tags, correspondents and notes"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        try:
            made = _step(ctx, "key", person["email"])
        except NotYet:
            return "They never opened Paperless, so there were no documents."
        api = _Api(ctx, made["api_key"])
        names = _names(api)
        (folder / FILES).mkdir(parents=True, exist_ok=True)
        kept = []
        for document in api.all(f"/api/documents/?owner__id={made['user']}"):
            name = re.sub(r"[/\\\x00]", "_", document.get("original_file_name") or f"{document['id']}.pdf")
            target = folder / FILES / str(document["id"]) / name
            target.parent.mkdir(exist_ok=True)
            content = api.call(f"/api/documents/{document['id']}/download/?original=true")
            target.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
            kept.append(
                {
                    "file": f"{FILES}/{document['id']}/{name}",
                    "title": document.get("title") or "",
                    "created": str(document.get("created_date") or document.get("created") or "")[:10],
                    "tags": [names["tags"].get(tag, "") for tag in document.get("tags") or []],
                    "correspondent": names["correspondent"].get(document.get("correspondent") or 0, ""),
                    "document_type": names["document_type"].get(document.get("document_type") or 0, ""),
                    "notes": [note.get("note") or "" for note in document.get("notes") or []],
                }
            )
        (folder / INDEX).write_text(json.dumps(kept, indent=2))
        return f"{len(kept)} documents."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        try:
            made = _step(ctx, "key", person["email"])
        except NotYet:
            return "They had no Paperless account."
        api = _Api(ctx, made["api_key"])
        ids = [document["id"] for document in api.all(f"/api/documents/?owner__id={made['user']}")]
        if ids:
            api.call("/api/documents/bulk_edit/", "POST", {"documents": ids, "method": "delete", "parameters": {}})
            # Paperless moves them to the trash in the background; once they are there, they go for good.
            deadline = time.monotonic() + PROCESSING
            while {item["id"] for item in api.all("/api/trash/")} < set(ids):
                if time.monotonic() > deadline:
                    raise RuntimeError(
                        "Paperless hasn't moved their documents to the trash yet; it will be tried again."
                    )
                time.sleep(2)
            api.call("/api/trash/", "POST", {"action": "empty", "documents": ids})
        _step(ctx, "forget", person["email"])
        return f"Their Paperless account and {len(ids)} documents are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        kept = json.loads((folder / INDEX).read_text()) if (folder / INDEX).is_file() else []
        if not kept:
            return "There were no documents of theirs."
        api = _Api(ctx, _step(ctx, "key", person["email"])["api_key"])
        names = _names(api)
        wanted = {field: {name: key for key, name in found.items()} for field, found in names.items()}

        def ids(field: str, values: list[str]) -> list[str]:
            out = []
            for value in values:
                if value and value not in wanted[field]:
                    wanted[field][value] = api.call(f"/api/{KINDS[field]}/", "POST", {"name": value})["id"]
                if value:
                    out.append(str(wanted[field][value]))
            return out

        # Paperless takes the same file twice, so what went back already is remembered (a retry carries on).
        progress = folder / f".restored-{person['uid']}.json"
        done = set(json.loads(progress.read_text())) if progress.is_file() else set()
        for item in kept:
            if item["file"] in done:
                continue
            fields = [("title", item["title"])]
            if item["created"]:
                fields.append(("created", item["created"]))
            fields += [("tags", tag) for tag in ids("tags", item["tags"])]
            fields += [
                (field, value) for field in ("correspondent", "document_type") for value in ids(field, [item[field]])
            ]
            made = _wait(api, _upload(api, folder / item["file"], fields))
            for note in item["notes"] if made else []:
                api.call(f"/api/documents/{made}/notes/", "POST", {"note": note})
            done.add(item["file"])
            progress.write_text(json.dumps(sorted(done)))
        return f"{len(done)} documents are back."
