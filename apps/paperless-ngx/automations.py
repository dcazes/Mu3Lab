"""Paperless-ngx's steps for Mu3Lab's automations (ctl/automations): the person's own documents with
a tag (their bills), with their text, read with their own Paperless key."""

from __future__ import annotations

from typing import Any

from ctl.home.app_widgets import WidgetContext

CONNECTOR = "paperless-community"
KEY_ENV = "PAPERLESS_API_KEY"
NEWEST = 25


def bills(ctx: WidgetContext, tag: str) -> list[dict[str, Any]]:
    key = ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")
    reply = (
        ctx.get(
            "/api/documents/",
            params={"tags__name__iexact": tag, "ordering": "-added", "page_size": NEWEST},
            headers={"Authorization": f"Token {key}", "Accept": "application/json; version=5"},
        )
        or {}
    )
    return [
        {"id": int(item["id"]), "title": str(item.get("title") or "A bill"), "content": str(item.get("content") or "")}
        for item in reply.get("results") or []
        if item.get("id")
    ]


def upload(ctx: WidgetContext, image: bytes, filename: str, media_type: str, title: str) -> None:
    """A photo (a receipt) into the person's Paperless, which reads and files it as usual."""
    key = ctx.own_credentials(CONNECTOR).get(KEY_ENV, "")
    ctx.request(
        "POST",
        "/api/documents/post_document/",
        headers={"Authorization": f"Token {key}"},
        data={"title": title[:120]},
        files={"document": (filename, image, media_type)},
    )
