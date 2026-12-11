"""ContextForge's steps for leaving for good (ctl/household/departures.py).

What someone has in ContextForge (their own team, their copies of the app tools and their account) is
made by Mu3Lab, and made again when they come back and connect their apps to chat. So nothing needs
exporting: deleting removes their copies and team the way removing them from the household does
(ctl/chat/person_connectors.py), then their account.
"""

from __future__ import annotations

from pathlib import Path

from ctl.chat import person_connectors
from ctl.chat.contextforge import ContextForgeError, client
from ctl.engine.hooks import AppHooks, HookContext


class Hooks(AppHooks):
    person_data = "Their chat tool connections (Mu3Lab makes them again when they come back)"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        return "Nothing to keep: Mu3Lab makes their chat tools again when they come back."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        try:
            person_connectors.forget(person["uid"], ctx.log)
            with client() as api:
                had = api.delete_user(person["email"])
        except ContextForgeError as exc:
            raise RuntimeError(f"ContextForge refused: {exc}") from exc
        return "Their ContextForge account and chat tools are deleted." if had else "They had no ContextForge account."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        return "Their chat tools are made again when they connect their apps to chat."
