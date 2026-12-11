"""Open WebUI's steps for leaving for good (ctl/household/departures.py).

A person's chats (with their folders), memories and notes leave as one JSON file written inside Open
WebUI by scripts/person-data.py with its own models, and come back through its own chat import. The
file passes through Open WebUI's data folder, which belongs to the container's user, so the file
mover carries it.
"""

from __future__ import annotations

import os
from pathlib import Path

from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.py"
SERVICE = "open-webui"
EXPORT = "open-webui.json"
PASSING = "mu3lab-exports"
TIMEOUT = 1800


def _data(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id), paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script(
        SERVICE, ["python3", "-"], SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT
    )
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Open WebUI didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their chats, memories and notes"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no Open WebUI account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f'cp -- "/from/{made["file"]}" /to/{EXPORT} && chown {os.getuid()}:{os.getgid()} /to/{EXPORT}'],
                [(_data(ctx) / PASSING, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", made["file"])
        return f"{made['count']} chats, with their memories and notes."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        return (
            "They had no Open WebUI account." if done.get("none") else "Their Open WebUI account and chats are deleted."
        )

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / EXPORT).is_file():
            return "There were no chats of theirs."
        if _step(ctx, "exists", person["email"]).get("exists") != "yes":
            raise NotYet("They haven't opened Open WebUI yet.")
        name = f"restore-{person['uid'] or 'person'}.json".replace("/", "_")
        # Owned like Open WebUI's own data folder, so it can read and remove it.
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{EXPORT} '/to/{name}' && chown \"$(stat -c %u:%g /data)\" /to '/to/{name}'"],
            [(folder, "/from", True), (_data(ctx) / PASSING, "/to", False), (_data(ctx), "/data", True)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        done = _step(ctx, "import", person["email"], name)
        return f"{done['count']} chats are back, with their memories and notes."
