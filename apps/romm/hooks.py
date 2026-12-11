"""RomM's steps for leaving for good (ctl/household/departures.py).

The games are the household's library and stay. A person's own are their saves, save states and
screenshots, and their notes, ratings, play status and collections: scripts/person-data.py packs
them into one tar inside RomM (games matched by platform and file name), which passes through RomM's
assets folder, so the file mover carries it.
"""

from __future__ import annotations

import os
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.py"
ZIP = "romm.tar"
PASSING = "mu3lab-exports"
TIMEOUT = 3 * 3600
SERVICE = "romm"


def _assets(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id) / "assets", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        SERVICE, ["python", "-"], SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "RomM didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their game saves, save states and screenshots, notes, ratings and collections"
    shared_data = "The household's game library"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no RomM account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f'cp -- "/from/{made["tar"]}" /to/{ZIP} && chown {os.getuid()}:{os.getgid()} /to/{ZIP}'],
                [(_assets(ctx) / PASSING, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", made["tar"])
        return f"{made.get('count', 'Their')} saves, save states and screenshots, with notes, ratings and collections."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        return "They had no RomM account." if done.get("none") else "Their RomM account, saves and notes are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / ZIP).is_file():
            return "There was nothing of theirs in RomM."
        if _step(ctx, "exists", person["email"]).get("exists") != "yes":
            raise NotYet("They haven't opened RomM yet.")
        name = f"restore-{person['uid'] or 'person'}.tar".replace("/", "_")
        passing = _assets(ctx) / PASSING
        # Owned like the assets folder itself, so RomM can read and remove it.
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{ZIP} '/to/{name}' && chown \"$(stat -c %u:%g /media)\" /to '/to/{name}'"],
            [(folder, "/from", True), (passing, "/to", False), (_assets(ctx), "/media", True)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        try:
            done = _step(ctx, "import", person["email"], name)
        except NotYet:
            _step(ctx, "clean", name)
            raise
        return f"{done.get('count', 'Their')} saves, save states and screenshots are back, with notes, ratings and collections."
