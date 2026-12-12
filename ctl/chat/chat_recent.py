"""The Ask widget's chat switch: the chat apps a person can pick, and their own recent chats in one.

Each person sees only their own chats, found by their sign-in email. They get each chat's title and
when it was last used, never what was said.

They come from LibreChat's database, which only Mu3Lab reaches, since LibreChat has no API for
another person's chats; the person's account is found through its admin API (``ctl.chat.librechat_ops``).

Lists are kept briefly, so several screens or a quick switch back do not ask the app again.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from ctl.chat import chat_ops
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App

CHATS = 5
KEEP_SECONDS = 60
MONGO_ID = re.compile(r"^[a-f0-9]{24}$")


class RecentError(RuntimeError):
    """Why the chats cannot be listed now; the message is for the person."""


_kept: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def choices() -> list[App]:
    """The installed chat apps, the household's own first."""
    household = chat_ops.selected()
    apps = [app for app in chat_ops.chat_apps() if chat_ops.installed(app.id)]
    return sorted(apps, key=lambda app: (app.id != household.id, app.manifest.name))


def prompt_url(app: App) -> str:
    """Opens the app with a question typed in ("{question}" marks the spot)."""
    try:
        return chat_ops.origin(app) + chat_ops.PROMPT_PATH
    except chat_ops.ChatError:
        return ""


def _chat(title: Any, url: str, when: Any) -> dict[str, Any]:
    try:
        moment = float(when or 0)
    except (TypeError, ValueError):
        moment = 0.0
    return {"title": " ".join(str(title or "New chat").split())[:120], "url": url, "updated_at": moment}


# LibreChat's own database, asked for one person's newest chats: titles and times only.
LIBRE_QUERY = (
    "const rows = db.conversations.find({user: %s, isArchived: {$ne: true}},"
    " {_id: 0, conversationId: 1, title: 1, updatedAt: 1}).sort({updatedAt: -1}).limit(%d).toArray();"
    " print(JSON.stringify(rows.map(r => ({id: r.conversationId, title: r.title,"
    " at: r.updatedAt ? r.updatedAt.getTime() / 1000 : 0}))));"
)


def _librechat(app: App, email: str, origin: str) -> list[dict[str, Any]]:
    from ctl.chat import librechat_ops
    from ctl.host import actions
    from ctl.integrations.librechat import ChatError

    try:
        with librechat_ops.client() as api:
            person = next((user for user in api.users() if str(user.get("email") or "").lower() == email), None)
    except ChatError as exc:
        raise RecentError(str(exc)) from None
    user_id = str((person or {}).get("id") or "")
    if not MONGO_ID.match(user_id):
        return []
    project = RuntimePaths().projects / app.id
    code, output = actions.compose_exec(
        project,
        "mongodb",
        ["mongosh", "LibreChat", "--quiet", "--eval", LIBRE_QUERY % (json.dumps(user_id), CHATS)],
        lambda _line: None,
        timeout=30,
    )
    lines = [line for line in (output or "").splitlines() if line.startswith("[")]
    if code or not lines:
        raise RecentError(f"{app.manifest.name}'s chats could not be read just now.")
    try:
        rows = json.loads(lines[-1])
    except ValueError:
        raise RecentError(f"{app.manifest.name}'s chats could not be read just now.") from None
    return [
        _chat(row.get("title"), f"{origin}/c/{quote(str(row.get('id')), safe='')}", row.get("at"))
        for row in rows
        if isinstance(row, dict) and row.get("id")
    ]


def recent(app: App, *, uid: str, email: str) -> list[dict[str, Any]]:
    """This person's newest chats in ``app``, newest first."""
    if not chat_ops.installed(app.id):
        raise RecentError(f"{app.manifest.name} isn't installed.")
    email = email.strip().lower()
    if not email or not uid:
        raise RecentError("Mu3Lab could not tell who you are; sign in again.")
    key = (app.id, uid)
    with _lock:
        hit = _kept.get(key)
        if hit and time.time() - hit[0] < KEEP_SECONDS:
            return hit[1]
    try:
        origin = chat_ops.origin(app)
    except chat_ops.ChatError as exc:
        raise RecentError(str(exc)) from None
    chats = _librechat(app, email, origin)
    with _lock:
        _kept[key] = (time.time(), chats)
    return chats
