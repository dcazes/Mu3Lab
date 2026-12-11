"""Vaultwarden's steps for leaving for good (ctl/household/departures.py).

A vault is locked with its owner's master password, so no server can export it readably. The export
says so and the administrator asks the person to export from Bitwarden first; deleting removes the
account through Vaultwarden's admin page, signed in with Mu3Lab's admin password.
"""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ctl.engine.hooks import AppHooks, HookContext

NOTE = (
    "Passwords can't be exported by the server: only their own master password unlocks them. "
    "Before deleting, ask them to export their vault in Bitwarden (Settings, Vault, Export vault)."
)


def _admin(ctx: HookContext) -> tuple[urllib.request.OpenerDirector, str]:
    base = f"http://127.0.0.1:{ctx.app.manifest.service.local_port}"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    token = ctx.env().get("MU3LAB_ADMIN_PASSWORD", "")
    if not token:
        raise RuntimeError("Mu3Lab's Vaultwarden admin password is missing.")
    try:
        opener.open(f"{base}/admin", data=urllib.parse.urlencode({"token": token}).encode(), timeout=30)
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Vaultwarden didn't answer: {exc}") from exc
    return opener, base


def _call(opener: urllib.request.OpenerDirector, url: str, method: str = "GET") -> Any:
    request = urllib.request.Request(
        url,
        data=b"" if method == "POST" else None,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=30) as response:
            raw = response.read()
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Vaultwarden refused: {exc}") from exc
    return json.loads(raw) if raw and raw[:1] in b"[{" else None


class Hooks(AppHooks):
    locked_data = NOTE
    person_data = "Their password vault (they export it themselves)"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "README.txt").write_text(NOTE + "\n")
        return "A note: they export their own passwords from Bitwarden."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        opener, base = _admin(ctx)
        users = _call(opener, f"{base}/admin/users") or []
        found = next((user for user in users if str(user.get("email", "")).lower() == person["email"].lower()), None)
        if not found:
            return "They had no Vaultwarden account."
        # Vaultwarden's own admin page posts here, with a JSON content type (without it the route isn't found).
        _call(opener, f"{base}/admin/users/{found['id']}/delete", method="POST")
        return "Their Vaultwarden account and vault are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        # Mu3Lab invites them to a new vault as for anyone new; they import their own Bitwarden export.
        return "They get a new vault and import their own Bitwarden export into it."
