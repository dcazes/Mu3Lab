"""Nextcloud's own steps for Mu3Lab: where a person's files are, and unpacking exports into them."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from ctl.drives import libraries
from ctl.engine.hooks import AppHooks, HookContext
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App

SCRIPT = Path(__file__).resolve().parent / "scripts" / "import-zip.php"
# Unpacking a large export takes a while; each zip is read once.
UNPACK_TIMEOUT = 6 * 3600


class Hooks(AppHooks):
    def person_folder(self, app: App, username: str, paths: RuntimePaths) -> Path | None:
        # Nextcloud's data folder, wherever Settings > Storage put it (ctl/drives/libraries.py).
        data = paths.data / (app.manifest.data_dir or app.id) / "html" / "data"
        return libraries.real(data, paths) / username / "files"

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
