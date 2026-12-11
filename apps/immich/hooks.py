"""Immich creates its administrator only through its password sign-up API.

Mu3Lab signs up the owner with a generated password, marks onboarding done,
and saves the login so the owner is never asked for it. The
``password_login_off_after_setup`` rule then switches password login off,
leaving Authentik as the only way in.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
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
        env={
            "IMMICH_KEY": key,
            "MU3LAB_IMPORT_FOLDER": str(folder),
            "MU3LAB_UID": str(os.getuid()),
            "MU3LAB_GID": str(os.getgid()),
        },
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


class Hooks(AppHooks):
    person_data = "Photos and videos, with their dates, places and albums"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with _key(ctx, person["email"]) as key:
                lines = _go(ctx, "archiver", folder, key, [])
        except NotYet:
            return "They never opened Immich, so there were no photos."
        count = _count(lines, "written|archived|downloaded")
        return f"{count} photos and videos." if count is not None else "Their photos and videos."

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
        with _key(ctx, person["email"]) as key:
            lines = _go(ctx, "restorer", folder, key, [])
        count = _count(lines, "uploaded")
        return f"{count} photos and videos are back." if count is not None else "Their photos and videos are back."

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
