"""Home widgets for Outline (manifest ``widgets``; ctl/home/app_widgets.py runs them).

Wiki: the household wiki's most recently updated pages and who changed them, through Outline's API
with the viewer's own key (so it lists only the pages they can open).

Notes: one document the viewer chooses, shown and edited right on Home, saved to Outline as them
(their key), so Outline's own access, history and search all still apply.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from ctl.home.app_widgets import WidgetContext, WidgetError, ago

CONNECTOR = "outline-builtin"
KEY_ENV = "MCP_AUTH_TOKEN"


def wiki(ctx: WidgetContext) -> dict[str, Any]:
    key = ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")
    reply = ctx.request(
        "POST",
        "/api/documents.list",
        json={"sort": "updatedAt", "direction": "DESC", "limit": 10},
        headers={"Authorization": f"Bearer {key}"},
    )
    pages = (reply or {}).get("data") or []
    return {
        "items_title": "Recently updated",
        "items": [
            {
                "title": str(page.get("title") or "Untitled"),
                "subtitle": f"By {(page.get('updatedBy') or {}).get('name')}"
                if (page.get("updatedBy") or {}).get("name")
                else "",
                "meta": ago(page["updatedAt"]) if page.get("updatedAt") else "",
                "url": ctx.web(str(page["url"])) if str(page.get("url") or "").startswith("/") else "",
            }
            for page in pages
        ],
        "empty": "No pages yet. Write the first one in Outline.",
    }


# ---------- Notes: one Outline document, read and written as the viewer ----------

DOCUMENT_ID = re.compile(r"^[A-Za-z0-9-]{1,100}$")
NOTES_TITLE = "Home notes"
MAX_NOTE = 100_000


def _call(ctx: WidgetContext, method: str, body: dict[str, Any]) -> Any:
    key = ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")
    reply = ctx.request("POST", f"/api/{method}", json=body, headers={"Authorization": f"Bearer {key}"})
    return (reply or {}).get("data")


def notes_settings(given: dict[str, Any]) -> dict[str, Any]:
    document = str(given.get("document_id") or "")
    return {"document_id": document} if DOCUMENT_ID.match(document) else {}


def _recent(ctx: WidgetContext) -> list[dict[str, str]]:
    pages = _call(ctx, "documents.list", {"sort": "updatedAt", "direction": "DESC", "limit": 25}) or []
    return [{"id": str(page["id"]), "title": str(page.get("title") or "Untitled")} for page in pages if page.get("id")]


def notes(ctx: WidgetContext) -> dict[str, Any]:
    """The chosen document's text (Markdown), and the viewer's recent documents to choose from."""
    chosen = str(ctx.settings.get("document_id") or "")
    document = None
    if chosen:
        try:
            page = _call(ctx, "documents.info", {"id": chosen}) or {}
        except WidgetError:
            page = {}
        if page.get("id"):
            document = {
                "id": str(page["id"]),
                "title": str(page.get("title") or "Untitled"),
                "text": str(page.get("text") or "")[:MAX_NOTE],
                "url": ctx.web(str(page["url"])) if str(page.get("url") or "").startswith("/") else "",
                "updated_at": str(page.get("updatedAt") or ""),
            }
    return {
        "view": {"document": document, "documents": _recent(ctx), "missing": bool(chosen and document is None)},
        "empty": "Choose a document in this widget's settings, or make a new one.",
    }


def notes_action(ctx: WidgetContext, action: str) -> dict[str, Any] | None:
    """``save``: the note's new text, unless someone changed it in Outline since it was loaded.
    ``create``: a new "Home notes" document in the first collection the viewer can write to."""
    if action == "create":
        collections = _call(ctx, "collections.list", {"limit": 25}) or []
        writable = [item for item in collections if item.get("id") and item.get("permission") != "read"]
        if not writable:
            raise WidgetError("You have no Outline collection to write in yet. Make one in Outline first.")
        page = _call(
            ctx,
            "documents.create",
            {"title": NOTES_TITLE, "text": "", "collectionId": writable[0]["id"], "publish": True},
        )
        if not (page or {}).get("id"):
            raise WidgetError("Outline did not make the document.")
        return {"document_id": str(page["id"])}
    if action != "save":
        raise WidgetError("Outline was asked for something it does not do here.")
    document = str(ctx.payload.get("id") or "")
    if not DOCUMENT_ID.match(document) or document != ctx.settings.get("document_id"):
        raise WidgetError("This widget's document changed. Reload the page.")
    text = str(ctx.payload.get("text") or "")
    if len(text) > MAX_NOTE:
        raise WidgetError("That note is too long for the Home widget; edit it in Outline.")
    base = str(ctx.payload.get("updated_at") or "")
    current = _call(ctx, "documents.info", {"id": document}) or {}
    if base and str(current.get("updatedAt") or "") != base:
        raise WidgetError("This note changed in Outline since it was opened here. Reload to see it, then type again.")
    page = _call(ctx, "documents.update", {"id": document, "text": text}) or {}
    return {"updated_at": str(page.get("updatedAt") or "")}


# ---------- Journal and dreams: each person's own private collections ----------

JOURNAL = "Journal"
DREAMS = "Dreams"
# Which collection is whose, so a renamed one is still found and a shared one of the same name is never used.
COLLECTIONS = "outline-journal"
MAX_ENTRY = 50_000
MAX_DREAM = 20_000


def _private_collection(ctx: WidgetContext, name: str, description: str) -> dict[str, Any]:
    """The person's own collection for ``name``, made private to them on first use."""
    from ctl.store import records

    saved = records.get(COLLECTIONS, ctx.uid, ctx.paths) if ctx.uid else {}
    saved = saved if isinstance(saved, dict) else {}
    known = str(saved.get(name.lower()) or "")
    if known:
        try:
            found = _call(ctx, "collections.info", {"id": known}) or {}
        except WidgetError:
            found = {}
        if found.get("id"):
            return found
    # One already there by that name (brought back from an export, say) is theirs to keep using.
    listed = _call(ctx, "collections.list", {"limit": 100}) or []
    made = next((item for item in listed if item.get("name") == name and item.get("permission") is None), None)
    made = made or _call(
        ctx,
        "collections.create",
        # No permission: only the person (its creator) can open it. No public share links.
        {"name": name, "description": description, "permission": None, "sharing": False},
    )
    if not (made or {}).get("id"):
        raise WidgetError(f"Outline did not make your {name} collection.")
    if ctx.uid:
        records.put(COLLECTIONS, ctx.uid, saved | {name.lower(): str(made["id"])}, ctx.paths)
    return made


def _url(ctx: WidgetContext, item: dict[str, Any]) -> str:
    path = str(item.get("url") or "")
    return ctx.web(path) if path.startswith("/") else ""


def _day_title(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b %Y}"


def _quote_block(quote: dict[str, Any]) -> str:
    return f"> “{quote['text']}”\n>\n> — {quote['author']}"


def _entry_of(text: str) -> str:
    """A journal page's writing: what follows the quote at its top."""
    lines = text.split("\n")
    while lines and (lines[0].startswith(">") or lines[0].startswith("\\>") or not lines[0].strip()):
        lines.pop(0)
    return "\n".join(lines)


def _today_page(ctx: WidgetContext, collection: str, day: date) -> dict[str, Any] | None:
    pages = _call(
        ctx, "documents.list", {"collectionId": collection, "sort": "createdAt", "direction": "DESC", "limit": 15}
    )
    title = _day_title(day)
    return next((page for page in pages or [] if page.get("title") == title), None)


def journal(ctx: WidgetContext) -> dict[str, Any]:
    """Today's quotes, and today's page in the person's Journal: its writing, below the quote."""
    from ctl.home import quotes

    day = date.today()
    collection = _private_collection(ctx, JOURNAL, "My journal: one page a day, with the day's quote.")
    page = _today_page(ctx, str(collection["id"]), day)
    entry = None
    if page:
        entry = {
            "id": str(page["id"]),
            "text": _entry_of(str(page.get("text") or ""))[:MAX_ENTRY],
            "url": _url(ctx, page),
            "updated_at": str(page.get("updatedAt") or ""),
        }
    return {
        "view": {"quotes": quotes.today(ctx.uid, paths=ctx.paths), "entry": entry, "journal_url": _url(ctx, collection)}
    }


def journal_action(ctx: WidgetContext, action: str) -> dict[str, Any] | None:
    """``write``: today's page (made on the first words, with the quote shown then at its top).
    ``more``, ``remove``, ``favourite``: the day's quotes."""
    from ctl.home import quotes

    if action == "more":
        quotes.generate(ctx.uid, paths=ctx.paths)
        return {"quotes": quotes.today(ctx.uid, paths=ctx.paths)}
    if action == "remove":
        quotes.remove(ctx.uid, str(ctx.payload.get("text") or ""), paths=ctx.paths)
        return {"quotes": quotes.today(ctx.uid, paths=ctx.paths)}
    if action == "favourite":
        quote = ctx.payload.get("quote")
        quotes.favourite(
            ctx.uid, quote if isinstance(quote, dict) else {}, bool(ctx.payload.get("keep")), paths=ctx.paths
        )
        return {"quotes": quotes.today(ctx.uid, paths=ctx.paths)}
    if action == "documents":
        return {"documents": _recent(ctx)}
    if action == "append":
        return _append(ctx)
    if action != "write":
        raise WidgetError("Outline was asked for something it does not do here.")
    text = str(ctx.payload.get("text") or "")
    if len(text) > MAX_ENTRY:
        raise WidgetError("That entry is too long for the Home widget; keep writing in Outline.")
    day = date.today()
    collection = _private_collection(ctx, JOURNAL, "My journal: one page a day, with the day's quote.")
    page = _today_page(ctx, str(collection["id"]), day)
    if page is None:
        shown = ctx.payload.get("quote")
        quote = shown if isinstance(shown, dict) and shown.get("text") else quotes.built_in(day)
        made = _call(
            ctx,
            "documents.create",
            {
                "title": _day_title(day),
                "text": f"{_quote_block(quote)}\n\n{text}",
                "collectionId": collection["id"],
                "publish": True,
            },
        )
        if not (made or {}).get("id"):
            raise WidgetError("Outline did not make today's page.")
        return {"id": str(made["id"]), "updated_at": str(made.get("updatedAt") or ""), "url": _url(ctx, made)}
    base = str(ctx.payload.get("updated_at") or "")
    if base and str(page.get("updatedAt") or "") != base:
        raise WidgetError(
            "Today's page changed in Outline since it was opened here. Reload to see it, then type again."
        )
    current = str(page.get("text") or "")
    top = current[: len(current) - len(_entry_of(current))].rstrip("\n")
    updated = _call(ctx, "documents.update", {"id": page["id"], "text": f"{top}\n\n{text}" if top else text}) or {}
    return {"id": str(page["id"]), "updated_at": str(updated.get("updatedAt") or ""), "url": _url(ctx, page)}


def _append(ctx: WidgetContext) -> dict[str, Any]:
    """Add words (the Dictate widget's) to the end of a document the person chose, or of today's
    journal page, made with the day's quote when there is none yet."""
    from ctl.home import quotes

    text = str(ctx.payload.get("text") or "").strip()
    if not text:
        raise WidgetError("There is nothing to add yet.")
    if len(text) > MAX_ENTRY:
        raise WidgetError("That is too long to add from Home.")
    chosen = str(ctx.payload.get("document_id") or "")
    if chosen:
        if not DOCUMENT_ID.match(chosen):
            raise WidgetError("Choose a document again.")
        page = _call(ctx, "documents.info", {"id": chosen}) or {}
    else:
        day = date.today()
        collection = _private_collection(ctx, JOURNAL, "My journal: one page a day, with the day's quote.")
        page = _today_page(ctx, str(collection["id"]), day) or {}
        if not page.get("id"):
            made = _call(
                ctx,
                "documents.create",
                {
                    "title": _day_title(day),
                    "text": f"{_quote_block(quotes.built_in(day))}\n\n{text}",
                    "collectionId": collection["id"],
                    "publish": True,
                },
            )
            if not (made or {}).get("id"):
                raise WidgetError("Outline did not make today's page.")
            return {"title": str(made.get("title") or ""), "url": _url(ctx, made)}
    if not page.get("id"):
        raise WidgetError("That document is gone, or you can no longer open it.")
    current = str(page.get("text") or "").rstrip()
    _call(ctx, "documents.update", {"id": page["id"], "text": f"{current}\n\n{text}" if current else text})
    return {"title": str(page.get("title") or ""), "url": _url(ctx, page)}


def _dream_title(day: date, text: str) -> str:
    words = re.sub(r"[^\w\s'’-]", " ", text).split()[:6]
    first = " ".join(words)
    return f"{day.day} {day:%b %Y}" + (f" · {first}…" if first else "")


def dreams(ctx: WidgetContext) -> dict[str, Any]:
    """The person's latest dreams, newest first."""
    collection = _private_collection(ctx, DREAMS, "My dream journal: one page a dream.")
    pages = _call(
        ctx, "documents.list", {"collectionId": collection["id"], "sort": "createdAt", "direction": "DESC", "limit": 8}
    )
    return {
        "view": {
            "dreams": [
                {"title": str(page.get("title") or "A dream"), "url": _url(ctx, page), "when": ago(page["createdAt"])}
                for page in pages or []
                if page.get("createdAt")
            ],
            "dreams_url": _url(ctx, collection),
        }
    }


def dreams_action(ctx: WidgetContext, action: str) -> dict[str, Any] | None:
    """``write``: a new page in the person's Dreams, titled with the date and its first words."""
    if action != "write":
        raise WidgetError("Outline was asked for something it does not do here.")
    text = str(ctx.payload.get("text") or "").strip()
    if not text:
        raise WidgetError("Write the dream down first.")
    if len(text) > MAX_DREAM:
        raise WidgetError("That dream is too long for the Home widget; write it in Outline.")
    collection = _private_collection(ctx, DREAMS, "My dream journal: one page a dream.")
    made = _call(
        ctx,
        "documents.create",
        {
            "title": _dream_title(date.today(), text)[:100],
            "text": text,
            "collectionId": collection["id"],
            "publish": True,
        },
    )
    if not (made or {}).get("id"):
        raise WidgetError("Outline did not save the dream.")
    return {"url": _url(ctx, made), "title": str(made.get("title") or "")}
