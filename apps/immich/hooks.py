"""Immich creates its administrator only through its password sign-up API.

Mu3Lab signs up the owner with a generated password, marks onboarding done,
and saves the login so the owner is never asked for it. The
``password_login_off_after_setup`` rule then switches password login off,
leaving Authentik as the only way in.
"""

from __future__ import annotations

import re
from pathlib import Path

from ctl.engine.hooks import AppHooks, HookContext
from ctl.engine.loopback import LoopbackError, request
from ctl.host import actions
from ctl.store import onboarding as onboarding_state

ROOT = Path(__file__).resolve().parents[2]
KEY_SCRIPT = Path(__file__).resolve().parent / "scripts" / "import-key.sh"
# immich-go, built from its release (platform/photo-import); it reads the export where it is.
IMPORTER = ROOT / "platform" / "photo-import" / "docker-compose.yml"
IMPORT_TIMEOUT = 24 * 3600


class Hooks(AppHooks):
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
        script = KEY_SCRIPT.read_text()
        made = ctx.compose.run_script("database", ["sh", "-s", "--"], script, ctx.log, args=["create", person["email"]])
        key = made.outputs.get("api_key", "")
        if not made.ok or not key:
            raise RuntimeError(made.error or "Immich could not make a key for the import.")
        lines: list[str] = []

        def log(line: str) -> None:
            # Never let the key reach the job log, whatever the tool prints.
            clean = line.replace(key, "[key]")
            lines.append(clean)
            ctx.log(clean)

        try:
            rc, _output = actions.docker_cmd_stream(
                [
                    "docker",
                    "compose",
                    "-f",
                    str(IMPORTER),
                    "run",
                    "--rm",
                    "--no-deps",
                    "importer",
                    *[f"/takeout/{name}" for name in names],
                ],
                log,
                timeout=IMPORT_TIMEOUT,
                env={"IMMICH_KEY": key, "MU3LAB_IMPORT_FOLDER": str(files)},
                # The export is on the machine that runs Nextcloud, which is this app's machine too (ctl/imports).
                context=actions.project_context(ctx.project),
            )
        finally:
            removed = ctx.compose.run_script(
                "database", ["sh", "-s", "--"], script, ctx.log, args=["remove", person["email"]]
            )
            if not removed.ok:
                ctx.log("The import's Immich key could not be removed; it is named Mu3Lab import in Immich.")
        if rc:
            raise RuntimeError("The photo import stopped: " + (lines[-1] if lines else "immich-go did not finish."))
        uploaded = next(
            (
                int(found.group(1))
                for line in reversed(lines)
                if (found := re.search(r"[Uu]ploaded\D{0,20}(\d+)", line))
            ),
            None,
        )
        return (
            f"{uploaded} photos and videos are in your Immich, with their albums."
            if uploaded is not None
            else "Your photos and videos are in your Immich, with their albums."
        )
