"""Prepare already connected people's assistants after chat starts; and one person's LobeHub out
and back in when they leave for good (ctl/household/departures.py)."""

import base64
import json
from pathlib import Path

from ctl.chat.lobehub_ops import sync_agents
from ctl.engine.hooks import AppHooks, HookContext, NotYet

SQL = (Path(__file__).resolve().parent / "person_data.sql").read_text()
PSQL = ["psql", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "lobehub", "-At", "-f", "-"]
EXPORT = "lobehub.json"
TIMEOUT = 1800


def _sql(ctx: HookContext, body: str) -> dict[str, str]:
    result = ctx.compose.run_script("postgres", PSQL, SQL + body, ctx.log, timeout=TIMEOUT)
    if not result.ok:
        raise RuntimeError(result.error or "LobeHub's database didn't finish.")
    return result.outputs


def _literal(text: str) -> str:
    """Text as a Postgres literal that nothing inside it can end."""
    mark = "mu3lab"
    while f"${mark}$" in text:
        mark += "x"
    return f"${mark}${text}${mark}$"


def _user(ctx: HookContext, email: str) -> str:
    found = _sql(
        ctx, f"SELECT 'MU3LAB_OUTPUT user=' || id FROM users WHERE lower(email) = lower({_literal(email)}) LIMIT 1;"
    )
    return found.get("user", "")


class Hooks(AppHooks):
    person_data = "Their chats, assistants, topics and settings (not files they uploaded)"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        uid = _user(ctx, person["email"])
        if not uid:
            return "They had no LobeHub account."
        made = _sql(
            ctx,
            "SELECT 'MU3LAB_OUTPUT data=' || translate(encode(convert_to("
            f"pg_temp.mu3lab_export({_literal(uid)})::text, 'UTF8'), 'base64'), E'\\n', '');",
        )
        data = {"user": uid, "tables": json.loads(base64.b64decode(made["data"]))}
        folder.mkdir(parents=True, exist_ok=True)
        (folder / EXPORT).write_text(json.dumps(data))
        rows = sum(len(table["rows"]) for table in data["tables"].values())
        return f"{rows} records (chats, assistants, topics, settings); files they uploaded aren't included."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        uid = _user(ctx, person["email"])
        if not uid:
            return "They had no LobeHub account."
        # Everything of theirs points at their account and goes with it.
        _sql(ctx, f"DELETE FROM users WHERE id = {_literal(uid)};")
        return "Their LobeHub account, chats and assistants are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / EXPORT).is_file():
            return "There was nothing of theirs in LobeHub."
        uid = _user(ctx, person["email"])
        if not uid:
            raise NotYet("They haven't opened LobeHub yet.")
        saved = json.loads((folder / EXPORT).read_text())
        tables = {}
        for name, table in saved["tables"].items():
            rows = [
                {
                    key: uid if key in table["columns"] and value == saved["user"] else value
                    for key, value in row.items()
                }
                for row in table["rows"]
            ]
            tables[name] = {"columns": table["columns"], "rows": rows}
        # A table with one row per person (their settings, keyed by their id) already has the new
        # account's defaults: theirs replace them.
        replace = "".join(
            f"DELETE FROM {json.dumps(name)} WHERE id = {_literal(uid)};"
            for name, table in tables.items()
            if "id" in table["columns"]
        )
        _sql(ctx, f"BEGIN; {replace} SELECT pg_temp.mu3lab_restore({_literal(json.dumps(tables))}::json); COMMIT;")
        rows = sum(len(table["rows"]) for table in tables.values())
        return f"Their {rows} records are back (chats, assistants, topics, settings)."

    def after_healthy(self, ctx: HookContext) -> None:
        ready, detail = sync_agents(ctx.log)
        if not ready:
            ctx.fail("chat_policy", "chat_sync_failed", detail)
