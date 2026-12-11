"""Actual Budget's steps for leaving for good (ctl/household/departures.py).

The budgets a person owns (each a budget file and its sync history on the server) are copied into
their export and put back, owned by their new account, by scripts/person-data.js inside Actual.
They pass through Actual's data folder, which belongs to the container's user, so the file mover
carries them.
"""

from __future__ import annotations

import os
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.js"
SERVICE = "actual-server"
PASSING = "mu3lab-exports"
TIMEOUT = 1800


def _data(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id), paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        SERVICE, ["node", "-"], SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Actual Budget didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their budgets, with every account and transaction"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["username"])
        if made.get("none"):
            return "They had no Actual Budget account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f"cp -a /from/. /to/ && chown -R {os.getuid()}:{os.getgid()} /to"],
                [(_data(ctx) / PASSING / made["folder"], "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", made["folder"])
        return f"{made['count']} budgets."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["username"])
        return (
            "They had no Actual Budget account."
            if done.get("none")
            else "Their Actual Budget account and budgets are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / "files.json").is_file():
            return "There were no budgets of theirs."
        if _step(ctx, "exists", person["username"]).get("exists") != "yes":
            raise NotYet("They haven't opened Actual Budget yet.")
        name = f"restore-{person['uid'] or 'person'}".lower().replace("_", "-")
        # Owned like Actual's own data folder, so the server can read and remove them.
        transfer.mover(
            ['mkdir -p /to && cp -a /from/. /to/ && chown -R "$(stat -c %u:%g /data)" /to'],
            [(folder, "/from", True), (_data(ctx) / PASSING / name, "/to", False), (_data(ctx), "/data", True)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        done = _step(ctx, "import", person["username"], name)
        return f"{done['count']} budgets are back."
