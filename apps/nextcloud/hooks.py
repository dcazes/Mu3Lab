"""Nextcloud's own steps for Mu3Lab: where a person's files are, unpacking exports into them, and
one person's whole Nextcloud out and back in when they leave for good."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App

SCRIPT = Path(__file__).resolve().parent / "scripts" / "import-zip.php"
PERSON_SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.sh"
PASSING = ".mu3lab-exports"  # in Nextcloud's data folder: where a person's zip passes through
ZIP = "nextcloud.zip"
# A whole person's files can be large; Nextcloud zips them in one go.
PERSON_TIMEOUT = 12 * 3600
# Unpacking a large export takes a while; each zip is read once.
UNPACK_TIMEOUT = 6 * 3600


def _data(app: App, paths: RuntimePaths) -> Path:
    # Nextcloud's data folder, wherever Settings > Storage put it (ctl/drives/libraries.py).
    return libraries.real(paths.data / (app.manifest.data_dir or app.id) / "html" / "data", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        "app", ["sh", "-s", "--"], PERSON_SCRIPT.read_text(), ctx.log, args=list(args), timeout=PERSON_TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Nextcloud didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Files, calendars and contacts"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["username"])
        if made.get("none"):
            return "They had no Nextcloud account."
        folder.mkdir(parents=True, exist_ok=True)
        passing = _data(ctx.app, RuntimePaths()) / PASSING
        name = made["zip"]
        try:
            # Nextcloud's files belong to its own user; the file mover copies the zip out as root and
            # gives it to the desktop login, who owns the exports.
            transfer.mover(
                [f'cp -- "/from/{name}" /to/{ZIP} && chown {os.getuid()}:{os.getgid()} /to/{ZIP}'],
                [(passing, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=PERSON_TIMEOUT,
            )
        finally:
            _step(ctx, "clean", person["username"])
        return "Their files, calendars and contacts."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["username"])
        return (
            "They had no Nextcloud account." if done.get("none") else "Their Nextcloud account and files are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / ZIP).is_file():
            return "There was nothing of theirs in Nextcloud."
        passing = _data(ctx.app, RuntimePaths()) / PASSING
        name = f"restore-{person['username']}.zip"
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{ZIP} '/to/{name}' && chown 33:33 /to '/to/{name}'"],
            [(folder, "/from", True), (passing, "/to", False)],
            ctx.log,
            shell=True,
            timeout=PERSON_TIMEOUT,
        )
        try:
            _step(ctx, "import", person["username"], name)
        except NotYet:
            _step(ctx, "clean", name)
            raise
        return "Their files, calendars and contacts are back."

    def person_folder(self, app: App, username: str, paths: RuntimePaths) -> Path | None:
        return _data(app, paths) / username / "files"

    def run_import(
        self, ctx: HookContext, import_id: str, files: Path, names: list[str], person: dict[str, str]
    ) -> str:
        if import_id != "files":
            return super().run_import(ctx, import_id, files, names, person)
        # Into one new folder, so nothing already there is touched: "Imported/Takeout 2026-12-01".
        stem = PurePosixPath(names[0]).stem if len(names) == 1 else "Files"
        into = f"Imported/{stem}"
        result = ctx.compose.run_script(
            "app",
            ["runuser", "-u", "www-data", "--", "php", "--"],
            SCRIPT.read_text(),
            ctx.log,
            args=[person["username"], into, *names],
            timeout=UNPACK_TIMEOUT,
        )
        if not result.ok:
            raise RuntimeError(result.error or "Nextcloud could not unpack the export.")
        count = int(result.outputs.get("files") or 0)
        return f"{count} file{' is' if count == 1 else 's are'} in your Nextcloud, in {into}."
