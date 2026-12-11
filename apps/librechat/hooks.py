"""Add everyone's app assistants once LibreChat answers."""

import os
from pathlib import Path

from ctl.chat.librechat_ops import sync_agents
from ctl.drives import libraries, transfer
from ctl.engine.hooks import AppHooks, HookContext, NotYet
from ctl.host.runtime import RuntimePaths

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.js"
EXPORT = "librechat.json"
PASSING = "mu3lab-exports"
TIMEOUT = 1800


def _uploads(ctx: HookContext) -> Path:
    paths = RuntimePaths()
    return libraries.real(paths.data / (ctx.app.manifest.data_dir or ctx.app.id) / "uploads", paths)


def _step(ctx: HookContext, *args: str) -> dict[str, str]:
    result = ctx.compose.run_script("api", ["node", "-"], SCRIPT.read_text(), ctx.log, args=list(args), timeout=TIMEOUT)
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "LibreChat didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their conversations, presets, tags and memories"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no LibreChat account."
        folder.mkdir(parents=True, exist_ok=True)
        try:
            transfer.mover(
                [f'cp -- "/from/{made["file"]}" /to/{EXPORT} && chown {os.getuid()}:{os.getgid()} /to/{EXPORT}'],
                [(_uploads(ctx) / PASSING, "/from", True), (folder, "/to", False)],
                ctx.log,
                shell=True,
                timeout=TIMEOUT,
            )
        finally:
            _step(ctx, "clean", made["file"])
        return f"{made['count']} conversations, with their presets, tags and memories."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        if done.get("none"):
            return "They had no LibreChat account."
        return f"Their LibreChat account and {done['deleted']} records (conversations, files, agents) are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / EXPORT).is_file():
            return "There were no conversations of theirs."
        if _step(ctx, "exists", person["email"]).get("exists") != "yes":
            raise NotYet("They haven't opened LibreChat yet.")
        name = f"restore-{person['uid'] or 'person'}.json".replace("/", "_")
        transfer.mover(
            [f"mkdir -p /to && cp -- /from/{EXPORT} '/to/{name}'"],
            [(folder, "/from", True), (_uploads(ctx) / PASSING, "/to", False)],
            ctx.log,
            shell=True,
            timeout=TIMEOUT,
        )
        done = _step(ctx, "import", person["email"], name)
        return f"{done['count']} conversations are back, with their presets, tags and memories."

    def after_healthy(self, ctx: HookContext) -> None:
        ready, detail = sync_agents(ctx.log)
        if not ready:
            ctx.fail("chat_policy", "chat_sync_failed", detail)
