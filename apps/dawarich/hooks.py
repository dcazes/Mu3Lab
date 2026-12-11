"""Dawarich's steps for leaving for good (ctl/household/departures.py).

Dawarich has its own whole-account export and import (Users::ExportData, Users::ImportData): one
zip with every location point, import, trip, visit, place and statistic. scripts/person-data.rb
runs them inside Dawarich; the zip passes through its storage folder, which belongs to the
container's user, so the file mover carries it to and from the person's export.
"""

from __future__ import annotations

import os
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.rb"
RUNNER = ["bin/rails", "runner", "/dev/stdin"]
ZIP = "dawarich.zip"
PASSING = "mu3lab-exports"
# A long location history makes a large archive; Dawarich builds and reads it in one go.
TIMEOUT = 6 * 3600


def _storage(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id) / "storage", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script("app", RUNNER, SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT)
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Dawarich didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their location history, with trips, visits and places"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no Dawarich account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f'cp -- "/from/{made["zip"]}" /to/{ZIP} && chown {os.getuid()}:{os.getgid()} /to/{ZIP}'],
                [(_storage(ctx) / PASSING, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", "", made["zip"])
        return f"{made.get('points', 'Their')} location points, with trips, visits and places."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        return (
            "They had no Dawarich account." if done.get("none") else "Their Dawarich account and history are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / ZIP).is_file():
            return "There was no location history of theirs."
        name = f"restore-{person['uid'] or 'person'}.zip".replace("/", "_")
        storage = _storage(ctx) / PASSING
        # Dawarich runs as root, which reads and removes it whoever owns it.
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{ZIP} '/to/{name}'"],
            [(folder, "/from", True), (storage, "/to", False)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        try:
            done = _step(ctx, "import", person["email"], name)
        except NotYet:
            _step(ctx, "clean", "", name)
            raise
        return f"{done.get('points', 'Their')} location points are back, with trips, visits and places."
