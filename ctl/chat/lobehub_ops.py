"""Synchronize connected people's assistants through the supported chat API."""

from __future__ import annotations

from typing import Any

from ctl.catalog.registry import load as load_registry
from ctl.chat import chat_connections, chat_ops
from ctl.chat.contextforge import ContextForgeError
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.host.runtime import RuntimePaths
from ctl.household.people import PeopleError, chat_people
from ctl.integrations.lobehub import AssistantSyncError, ChatError, LobeHub
from ctl.manifest.catalog import cached
from ctl.store.control_state import ControlState

# The main assistant, everyone's first chat: general help, their calendar, and the way to each app's.
MAIN = "main"
# LobeChat fills these in from the person's browser with each message; without them a model guesses
# the date, and books "tomorrow" a year early.
NOW = (
    'Now: {{weekday}}, {{date}}, {{time}} ({{timezone}}). Work out "today", "tomorrow" and every other date from '
    "this, in this time zone; never assume another year."
)
PICK = (
    "When a request needs one of these apps, name the assistant to use and tell the person to open it from the "
    "list of assistants in chat. When its app is out of reach, say so first, with how to fix it."
)


def with_main(desired: list[dict[str, Any]], guide: str, gateway_down: str) -> list[dict[str, Any]]:
    """One person's assistants with the main one first, carrying their calendar tools (as in Open WebUI)."""
    from ctl.integrations.openwebui import main_model

    calendar = [item for item in desired if item.get("tools_only")]
    apps = [item for item in desired if not item.get("tools_only")]
    listed: dict[str, dict[str, Any]] = {}
    for item in apps:
        if item.get("audience") == "operators":
            continue
        if item["title"] not in listed or item.get("active"):
            listed[item["title"]] = item
    tools = [item for item in calendar if item.get("active") and item.get("token")]
    main = main_model(
        list(listed.values()),
        guide,
        tool_ids=[MAIN] if calendar else None,
        gateway_down=gateway_down,
        now=NOW,
        pick=PICK,
    )
    first: dict[str, Any] = {
        "id": MAIN,
        "title": "Mu3Lab",
        "description": main["meta"]["description"],
        "instructions": main["params"]["system"],
        "active": True,
        "audience": "household",
    }
    if tools:
        first |= {"url": tools[0]["url"], "token": tools[0]["token"]}
    return [first, *apps]


def origin() -> str:
    try:
        return chat_ops.origin(chat_ops.by_workspace("lobe"))
    except chat_ops.ChatError as exc:
        raise ChatError(str(exc)) from None


def assistant_report(uid: str, *, operator: bool = False) -> list[dict[str, str]]:
    """Why each installed app does or does not have an assistant in this person's chat."""
    state = ControlState.runtime()
    if state is None:
        return []
    record = chat_connections.records().get(uid, {})
    connectors = load_connectors(load_registry())
    asleep = chat_ops.asleep_apps(state)
    report = []
    for app in cached().apps:
        installation = state.app_installation(app.id)
        assistant = app.manifest.chat.assistant
        if not assistant or not installation or installation["state"] == "not_installed":
            continue
        if assistant.audience == "operators" and not operator:
            continue
        own = [connector for connector in connectors if connector.service_id == app.id]
        runtimes = [state.mcp_server(connector.id) for connector in own]
        live = any(runtime and runtime["enabled"] and runtime["state"] == "live" for runtime in runtimes)
        # LobeChat's own answer from the last sync, made with this person's key.
        check = (record.get("managed", {}).get(app.id) or {}).get("check") or {}
        if not own:
            status, detail = "needs_review", "This app has no chat connector yet."
        elif app.id in asleep:
            status, detail = (
                "paused",
                f"Switched off while {asleep[app.id]} is asleep; it comes back when {asleep[app.id]} wakes.",
            )
        elif not live:
            current = next((runtime["state"] for runtime in runtimes if runtime), "not started")
            if current == "stopped" and check.get("status") == "paused":
                status, detail = "paused", "Switched off while the app is stopped; it comes back when the app starts."
            else:
                status, detail = "connector_down", f"Its chat connector is {current.replace('_', ' ')}."
        elif not record.get("key"):
            status, detail = "not_connected", "Waiting for your one-time approval on the Chat page."
        elif check.get("status") == "failed":
            status, detail = "failed", str(check["detail"])
        elif check.get("status") == "ready":
            status, detail = "ready", f"Available in chat. {check['detail']}"
        elif record.get("error"):
            status, detail = "failed", record["error"]
        else:
            status, detail = "pending", "Adding to chat and checking it within five minutes."
        report.append({"id": app.id, "name": app.manifest.name, "status": status, "detail": detail})
    return report


def sync_agents(log) -> tuple[bool, str]:
    from ctl.host import resource_locks
    from ctl.household import access

    # Revocation rewrites the same per-person records; never interleave with it.
    with resource_locks.hold(access.CHAT_LOCK):
        return _sync_agents(log)


def _sync_agents(log) -> tuple[bool, str]:
    paths = RuntimePaths()
    records = chat_connections.records(paths)
    if not any(record.get("key") for record in records.values()):
        return True, "Assistants will be prepared when each person connects chat."
    try:
        people = chat_people()
        state = ControlState.runtime()
        if state is None:
            return True, "Chat synchronization waits for application state."
        installed = {
            app.id
            for app in cached().apps
            if (record := state.app_installation(app.id))
            and record.get("installed_at")
            and record["state"] != "not_installed"
        }
        address = origin()
        gateway_down = "" if chat_ops.gateway_up() else chat_ops.gateway_name()
    except (ChatError, PeopleError, OSError, ValueError) as exc:
        log(str(exc))
        return False, str(exc)
    failures = []
    for uid, record in records.items():
        if not record.get("key"):
            continue
        # One person's revoked key or failed request must not stop everyone else's assistants.
        try:
            person = people.get(uid)
            desired = (
                chat_ops.desired_assistants(
                    uid, person["email"], operator=bool(person.get("operator")), gateway=not gateway_down, now=NOW
                )
                if person and person["email"]
                else []
            )
            if person and person["email"]:
                from ctl.chat.openwebui_ops import _guide

                desired = with_main(desired, _guide({str(item["id"]) for item in desired}), gateway_down)
            with LobeHub(address, record["key"]) as client:
                managed = client.ensure_assistants(desired, record.get("managed", {}), installed=installed)
            chat_connections.save(uid, {**record, "managed": managed, "error": ""}, paths)
        except AssistantSyncError as exc:
            chat_connections.save(uid, {**record, "managed": exc.managed, "error": str(exc)}, paths)
            failures.append(str(exc))
        except (ChatError, ContextForgeError, OSError, ValueError) as exc:
            # Keep the reason with the person so the dashboard can show it, not just the worker log.
            chat_connections.save(uid, {**record, "error": str(exc)}, paths)
            failures.append(str(exc))
    if failures:
        detail = failures[0] if len(failures) == 1 else f"{len(failures)} people's assistants were not updated."
        log(detail)
        return False, detail
    return True, "Your assistants are ready."


def revoke(subject: str) -> None:
    """Detach every Mu3Lab assistant's tools from this person's LobeChat; conversations and agents stay."""
    from ctl.host import resource_locks
    from ctl.household import access

    # Chat synchronization rewrites the same records; never interleave with it.
    with resource_locks.hold(access.CHAT_LOCK):
        entry = chat_connections.records().get(subject) or {}
        managed = entry.get("managed") or {}
        if not entry.get("key") or not managed:
            return
        with LobeHub(origin(), entry["key"]) as client:
            managed = client.ensure_assistants([], managed, installed=set(managed))
        chat_connections.save(subject, {**entry, "managed": managed, "error": ""})
