"""Beaver Habits' steps for leaving for good (ctl/household/departures.py).

Beaver trusts Mu3Lab's sign-in header on its loopback port, so each step acts as the person through
Beaver's own API: its export (every habit with its ticks), its account deletion, and habits and
ticks added back one by one (Beaver keeps a signed-in person's habits in memory, so nothing is
written behind its back).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ctl.engine.hooks import AppHooks, HookContext, NotYet

EXPORT = "habits.json"
HEADER = "X-Mu3lab-Email"  # TRUSTED_EMAIL_HEADER in docker-compose.yml


class _NoAccount(Exception):
    pass


def _call(ctx: HookContext, email: str, path: str, method: str = "GET", data: Any = None) -> Any:
    request = urllib.request.Request(
        f"http://127.0.0.1:{ctx.app.manifest.service.local_port}/api/v1{path}",
        data=json.dumps(data).encode() if data is not None else None,
        method=method,
        headers={HEADER: email, "Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            out = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 401:  # "Trusted email user not found"
            raise _NoAccount from exc
        raise RuntimeError(f"Beaver Habits refused {method} {path}: {exc}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f"Beaver Habits didn't answer: {exc}") from exc
    return json.loads(out) if out else None


class Hooks(AppHooks):
    person_data = "Habits and every day they ticked"

    def export_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        try:
            data = _call(ctx, person["email"], "/habits/export") or {"habits": []}
        except _NoAccount:
            return "They never opened Beaver Habits, so there were no habits."
        folder.mkdir(parents=True, exist_ok=True)
        (folder / EXPORT).write_text(json.dumps(data, indent=2))
        return f"{len(data.get('habits') or [])} habits."

    def delete_person(self, ctx: HookContext, person: dict[str, str]) -> str:
        try:
            _call(ctx, person["email"], "/account", method="DELETE")
        except _NoAccount:
            return "They had no Beaver Habits account."
        return "Their Beaver Habits account and habits are deleted."

    def restore_person(self, ctx: HookContext, person: dict[str, str], folder: Path) -> str:
        if not (folder / EXPORT).is_file():
            return "There were no habits of theirs."
        email = person["email"]
        habits = json.loads((folder / EXPORT).read_text()).get("habits") or []
        try:
            listed = (_call(ctx, email, "/habits/export") or {}).get("habits") or []
            have = {item["name"]: item["id"] for item in listed}
        except _NoAccount as exc:
            raise NotYet("They haven't opened Beaver Habits yet.") from exc
        for habit in habits:
            # A habit already there by name (an earlier try) gets its ticks again, which changes nothing.
            habit_id = have.get(habit["name"]) or _call(ctx, email, "/habits", "POST", {"name": habit["name"]})["id"]
            have[habit["name"]] = habit_id
            change: dict[str, Any] = {
                key: habit[key] for key in ("star", "status", "tags") if habit.get(key) is not None
            }
            if habit.get("period"):
                change["period"] = habit["period"]
            if change:
                _call(ctx, email, f"/habits/{urllib.parse.quote(str(habit_id))}", "PUT", change)
            for record in habit.get("records") or []:
                tick = {"done": bool(record.get("done")), "date": record["day"], "date_fmt": "%Y-%m-%d"}
                if record.get("text"):
                    tick["text"] = record["text"]
                _call(ctx, email, f"/habits/{urllib.parse.quote(str(habit_id))}/completions", "POST", tick)
        return f"{len(habits)} habits are back, with their ticks."
