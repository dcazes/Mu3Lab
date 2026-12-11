"""AdventureLog's steps for leaving for good (ctl/household/departures.py).

AdventureLog has its own account backup: one zip with every location, trip, collection, note,
checklist and their photos, which its restore loads into another account (replacing what is
there). scripts/person-data.py runs them inside AdventureLog; the zip passes through its media
folder, which belongs to the container's user, so the file mover carries it.
"""

from __future__ import annotations

import os
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.py"
ZIP = "adventurelog.zip"
PASSING = "mu3lab-exports"
TIMEOUT = 3 * 3600


def _media(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id) / "media", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        "app", ["python", "-"], SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "AdventureLog didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their trips, places, collections and notes, with their photos"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no AdventureLog account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f'cp -- "/from/{made["zip"]}" /to/{ZIP} && chown {os.getuid()}:{os.getgid()} /to/{ZIP}'],
                [(_media(ctx) / PASSING, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", made["zip"])
        return "Their trips, places, collections and notes, with their photos."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        return (
            "They had no AdventureLog account."
            if done.get("none")
            else "Their AdventureLog account and trips are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / ZIP).is_file():
            return "There were no trips of theirs."
        if _step(ctx, "exists", person["email"]).get("exists") != "yes":
            raise NotYet("They haven't opened AdventureLog yet.")
        name = f"restore-{person['uid'] or 'person'}.zip".replace("/", "_")
        passing = _media(ctx) / PASSING
        # Owned like the media folder itself, so AdventureLog can read and remove it.
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{ZIP} '/to/{name}' && chown \"$(stat -c %u:%g /media)\" /to '/to/{name}'"],
            [(folder, "/from", True), (passing, "/to", False), (_media(ctx), "/media", True)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        try:
            done = _step(ctx, "import", person["email"], name)
        except NotYet:
            _step(ctx, "clean", name)
            raise
        return f"Their trips are back ({done.get('summary') or 'nothing to restore'})."
