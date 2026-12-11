"""Mealie's steps for leaving for good (ctl/household/departures.py).

Mealie is the household's: its recipes, meal plans and shopping lists stay when someone leaves.
What is a person's own is which recipes they favourited and how they rated them; those go into
their export and back, read and written inside Mealie by scripts/person-data.py.
"""

from __future__ import annotations

import base64
from pathlib import Path

from ctl.engine.hooks import AppHooks, HookContext, NotYet

SCRIPT = Path(__file__).resolve().parent / "scripts" / "person-data.py"
PYTHON = ["/opt/mealie/bin/python", "-"]
EXPORT = "ratings.json"


def _step(ctx: HookContext, step: str, email: str, payload: str = "") -> dict[str, str]:
    script = SCRIPT.read_text()
    if payload:
        # The export travels inside the script on standard input: never on a command line.
        script = f"MU3LAB_PAYLOAD = {payload!r}\n" + script
    result = ctx.compose.run_script("mealie", PYTHON, script, ctx.log, args=[step, email])
    if not result.ok:
        if (result.error or "").startswith("NOT_YET"):
            raise NotYet(result.error)
        raise RuntimeError(result.error or "Mealie didn't finish.")
    return result.outputs


class Hooks(AppHooks):
    person_data = "Their favourite and rated recipes"
    shared_data = "The household's recipes, meal plans and shopping lists"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        made = _step(ctx, "export", person["email"])
        if made.get("none"):
            return "They had no Mealie account."
        folder.mkdir(parents=True, exist_ok=True)
        (folder / EXPORT).write_bytes(base64.b64decode(made["data"]))
        return f"{made['count']} favourite or rated recipes."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        done = _step(ctx, "delete", person["email"])
        return "They had no Mealie account." if done.get("none") else "Their Mealie account is deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / EXPORT).is_file():
            return "There were no favourite or rated recipes of theirs."
        payload = base64.b64encode((folder / EXPORT).read_bytes()).decode()
        done = _step(ctx, "restore", person["email"], payload)
        return f"{done['count']} favourite or rated recipes are back."
