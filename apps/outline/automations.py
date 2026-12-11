"""Outline's steps for Mu3Lab's automations (ctl/automations): the person's journal pages of the past
week, and a page of their own to keep a review in (their private Journal)."""

from __future__ import annotations

import importlib.util
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ctl.home.app_widgets import WidgetContext, WidgetError


def _widgets() -> Any:
    spec = importlib.util.spec_from_file_location(
        "mu3lab_outline_widgets_for_automations", Path(__file__).with_name("widgets.py")
    )
    if spec is None or spec.loader is None:
        raise WidgetError("Outline's journal could not be loaded.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def week_entries(ctx: WidgetContext, days: int = 7) -> list[dict[str, str]]:
    """The writing on each of the last ``days`` journal pages that has any."""
    outline = _widgets()
    collection = outline._private_collection(ctx, outline.JOURNAL, "My journal: one page a day, with the day's quote.")
    pages = outline._call(
        ctx, "documents.list", {"collectionId": collection["id"], "sort": "createdAt", "direction": "DESC", "limit": 25}
    )
    wanted = {outline._day_title(date.today() - timedelta(days=back)) for back in range(days)}
    found = []
    for page in pages or []:
        if page.get("title") in wanted:
            text = outline._entry_of(str(page.get("text") or "")).strip()
            if text:
                found.append({"day": str(page["title"]), "text": text[:4000]})
    return found


def add_review(ctx: WidgetContext, title: str, text: str) -> str:
    outline = _widgets()
    collection = outline._private_collection(ctx, outline.JOURNAL, "My journal: one page a day, with the day's quote.")
    made = outline._call(
        ctx, "documents.create", {"title": title[:100], "text": text, "collectionId": collection["id"], "publish": True}
    )
    if not (made or {}).get("id"):
        raise WidgetError("Outline did not make the review page.")
    return f"{title} is in your Journal"
