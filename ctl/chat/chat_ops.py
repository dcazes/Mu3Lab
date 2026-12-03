"""The household chat app and the app assistants inside it.

Three chat apps can be installed (capability ``chat``): Open WebUI, which the
installer sets up and is the default, and LobeChat and LibreChat, optional apps.
The owner picks the household one in Settings > AI; the dashboard's Chat page
shows it. Each installed chat app keeps its own assistants in step, through
its backend: ``ctl.chat.openwebui_ops``, ``ctl.chat.lobehub_ops`` or ``ctl.chat.librechat_ops``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import ModuleType
from typing import Any
from urllib.parse import quote

from ctl.engine.service_state import tailnet_dns_name
from ctl.manifest.catalog import App, Catalog, cached
from ctl.store.control_state import ControlState

CAPABILITY = "chat"
Log = Callable[[str], None]


class ChatError(RuntimeError):
    """A safe message for the dashboard or worker."""


def chat_apps(catalog: Catalog | None = None) -> list[App]:
    return [app for app in (catalog or cached()).apps if CAPABILITY in app.manifest.capabilities]


def by_workspace(workspace: str, catalog: Catalog | None = None) -> App:
    return next(app for app in chat_apps(catalog) if app.manifest.chat.workspace == workspace)


def default_app(catalog: Catalog | None = None) -> App:
    """The chat app the installer sets up (the core one)."""
    return next(app for app in chat_apps(catalog) if app.manifest.tier == "core")


def installed(app_id: str, state: ControlState | None = None) -> bool:
    state = state or ControlState.runtime()
    record = state.installation(app_id) if state else None
    return bool(record and record["state"] != "not_installed")


def stopped(app_id: str, state: ControlState | None = None) -> bool:
    """Whether the household stopped the app (it stays stopped until someone starts it)."""
    state = state or ControlState.runtime()
    record = state.installation(app_id) if state else None
    return bool(record and record["state"] == "stopped")


def selected(catalog: Catalog | None = None) -> App:
    """The owner's choice while it is installed, else the default."""
    state = ControlState.runtime()
    chosen = state.chat_app() if state else ""
    for app in chat_apps(catalog):
        if app.id == chosen and installed(app.id, state):
            return app
    return default_app(catalog)


def choose(app_id: str, actor: str) -> App:
    app = next((item for item in chat_apps() if item.id == app_id), None)
    if app is None:
        raise ChatError("That is not a chat app.")
    if not installed(app.id):
        raise ChatError(f"Install {app.manifest.name} from Apps first.")
    state = ControlState.runtime()
    if state is None:
        raise ChatError("Mu3Lab's settings are not available yet.")
    state.set_chat_app(app.id, actor)
    return app


def origin(app: App) -> str:
    route = app.manifest.route
    host = tailnet_dns_name()
    if not route or not host:
        raise ChatError(f"{app.manifest.name}'s private address is not available yet.")
    return f"https://{host}:{route.https_port}"


def backend(app: App) -> ModuleType:
    if app.manifest.chat.workspace == "lobe":
        from ctl.chat import lobehub_ops

        return lobehub_ops
    if app.manifest.chat.workspace == "libre":
        from ctl.chat import librechat_ops

        return librechat_ops
    from ctl.chat import openwebui_ops

    return openwebui_ops


def needs_connect(app: App) -> bool:
    """LobeChat asks each person for a one-time approval; Mu3Lab manages Open WebUI and LibreChat itself."""
    return app.manifest.chat.workspace == "lobe"


def prompt_path(app: App, uid: str = "") -> str:
    """The path that opens the chat app with a question typed in, or "".

    ``{question}`` marks where the question goes, encoded once; ``{question2}`` where it goes
    encoded twice (inside another address's query).

    Open WebUI fills its message box from ``/?q=``; going through ``/auth?redirect=`` keeps the
    question when the person has to sign in first (it signs in by itself, then goes on there).
    LibreChat fills a new chat's message box from ``prompt``, without sending it. LobeChat sends
    ``message`` to an assistant straight away: this person's main Mu3Lab assistant, once they
    have connected chat.
    """
    workspace = app.manifest.chat.workspace
    if workspace == "open_webui":
        return "/auth?redirect=%2F%3Fq%3D{question2}"
    if workspace == "libre":
        return "/c/new?prompt={question}"
    if workspace == "lobe" and uid:
        from ctl.chat import chat_connections
        from ctl.chat.lobehub_ops import MAIN

        managed = (chat_connections.records().get(uid) or {}).get("managed") or {}
        agent = str((managed.get(MAIN) or {}).get("agent_id") or "")
        if agent:
            return f"/agent/{quote(agent, safe='')}?message={{question}}"
    return ""


GATEWAY = "tool_gateway"


def gateway_name() -> str:
    from ctl.catalog.platform_apps import by_capability

    return by_capability(GATEWAY).manifest.name


def gateway_up() -> bool:
    """Whether ContextForge, which connects chat to every app's tools, answers now."""
    from ctl.catalog.platform_apps import by_capability
    from ctl.catalog.registry import load as load_registry
    from ctl.engine.service_state import _healthy

    try:
        return _healthy(load_registry().get(by_capability(GATEWAY).id))[0]
    except (KeyError, ValueError, OSError):
        return False


def asleep_apps(state: ControlState) -> dict[str, str]:
    """Apps placed on a machine that is asleep, with that machine's name: chat says "(asleep)" for them."""
    names = {
        str(row["id"]): str(row["name"]) for row in state.machines() if row["state"] in {"asleep", "going_to_sleep"}
    }
    if not names:
        return {}
    return {app: names[machine] for app, machine in state.placements().items() if machine in names}


def _status(installation: str, connector: str, gateway: bool, *, asleep: bool = False) -> str:
    """Whether an assistant's tools are in reach: ready, stopped, asleep (its machine), gateway_down or connector_down."""
    if installation == "stopped" or connector == "stopped":
        return "stopped"
    if asleep:
        return "asleep"
    if not gateway:
        return "gateway_down"
    return "ready" if connector == "live" else "connector_down"


def desired_assistants(
    uid: str = "",
    email: str = "",
    *,
    operator: bool = False,
    gateway: bool | None = None,
    now: str | None = None,
    person_view: bool = False,
) -> list[dict[str, Any]]:
    """Everyone's assistants: one per installed app whose connector is switched on and has a ContextForge virtual server.

    Each carries its ``status`` (``_status``) and is ``active`` only while that is ready: its app
    runs, its connector is live and ContextForge (``gateway``, checked when not given) answers.
    One that is not stays, and its instructions say first why and how to fix it.
    Each names its ``audience``: the household, or administrators only.

    With ``uid`` and ``email`` (LobeChat), each carries that person's own ContextForge key, and
    administrators-only assistants are left out unless ``operator``; Open WebUI passes each
    person's Authentik sign-in instead and keeps those assistants to its administrators.

    A private app (``per_person`` connector) has one assistant per person instead, pointing at
    their own virtual server (``ctl.chat.person_connectors``): for LobeChat only that person's, and for
    Open WebUI everyone's, each with ``person`` (whose it is) and an ID of its own.

    LibreChat words its instructions its own way: ``now`` is how it gives the date and time, and
    ``person_view`` says who the instructions serve (``operator``) even for the household's.
    """
    from ctl.catalog.registry import load as load_registry
    from ctl.chat import chat_rights, contextforge, contextforge_ops, person_connectors
    from ctl.chat.mcp_catalog import load as load_connectors
    from ctl.household.people import chat_people

    state = ControlState.runtime()
    if state is None:
        return []
    # Per app: its switched-on connector, a live one first, and that one's state.
    live: dict[str, str] = {}
    connector_state: dict[str, str] = {}
    connectors = {connector.id: connector for connector in load_connectors(load_registry())}
    for connector in connectors.values():
        runtime = state.mcp_server(connector.id)
        if not runtime or not runtime["enabled"] or not contextforge_ops.virtual_server(connector.id):
            continue
        if connector_state.get(connector.service_id) != "live":
            live[connector.service_id] = connector.id
            connector_state[connector.service_id] = str(runtime["state"])
    from ctl.ai import agent_context
    from ctl.manifest.mcp_review import load as load_review

    gateway = gateway_up() if gateway is None else gateway
    gateway_title = gateway_name()
    asleep = asleep_apps(state)
    dns_name = tailnet_dns_name() or ""
    # Every assistant names the others, so it can send people to the right one.
    titles = {
        app.id: app.manifest.chat.assistant.title
        for app in cached().apps
        if app.manifest.chat.assistant and app.id in live and app.manifest.chat.assistant.audience == "household"
    }
    result = []
    for app in cached().apps:
        assistant = app.manifest.chat.assistant
        installation = state.app_installation(app.id)
        if (
            not assistant
            or app.id not in live
            or not installation
            or installation["state"] not in {"running", "stopped", "degraded"}
        ):
            continue
        connector_id = live[app.id]
        connector = connectors[connector_id]
        try:
            review = load_review(connector.id, connector.review) if connector.review else None
        except (OSError, ValueError):
            review = None
        machine = asleep.get(app.id, "")
        status = _status(str(installation["state"]), connector_state[app.id], gateway, asleep=bool(machine))

        def instructions_for(
            changes: bool = True, *, app=app, connector=connector, review=review, status=status, machine=machine
        ) -> str:
            return agent_context.app_instructions(
                app,
                per_person=connector.per_person,
                review=review,
                dns_name=dns_name,
                others=[title for other, title in titles.items() if other != app.id],
                status=status,
                gateway=gateway_title,
                connector_state=connector_state[app.id],
                # One person's assistants (LobeChat) know who they serve; Open WebUI fills in each person's
                # role, and the date and time from their browser.
                operator=operator if uid or person_view else None,
                now=now if now is not None else "" if uid else agent_context.NOW,
                changes=changes,
                machine=machine,
            )

        instructions = instructions_for()
        item = {
            "id": app.id,
            "title": assistant.title,
            "app_name": app.manifest.name,
            "description": assistant.description,
            "instructions": instructions,
            "status": status,
            "machine": machine,
            "connector_state": connector_state[app.id],
            "active": status == "ready",
            "audience": assistant.audience,
            "starters": list(assistant.starters),
        }
        if uid and assistant.audience == "operators" and not operator:
            continue
        if connector.per_person:
            for person_uid, person_email, server_id, team_id in _personal_servers(app.id, connector_id):
                if uid and person_uid != uid:
                    continue
                own = item | {"url": contextforge.endpoint(server_id), "person": person_email}
                if not uid:
                    own["id"] = f"{app.id}--{person_connectors.tag(person_uid)}"
                if uid and email and own["active"]:
                    own["token"] = contextforge_ops.person_key(uid, email, connector_id, server_id, team_id=team_id)
                result.append(own)
            continue
        server_id = contextforge_ops.virtual_server(connector_id)
        look_up = contextforge_ops.read_server(connector_id)
        if assistant.audience == "operators" or not look_up:
            # Administrators-only, or not yet split into "look up" and changes: the one server, as before.
            item["url"] = contextforge.endpoint(server_id)
            if uid and email and item["active"]:
                item["token"] = contextforge_ops.person_key(uid, email, connector_id, server_id)
            result.append(item)
            continue
        # A shared app: each person's assistant reaches the full server only if they may change things
        # (``ctl.chat.chat_rights``); everyone else's looks things up. ContextForge enforces it.
        team = contextforge_ops.changes_team(connector_id)
        rights = chat_rights.everyone()
        people = (
            {uid: {"email": email, "operator": operator}}
            if uid
            else {person: info for person, info in chat_people().items() if info["email"]}
        )
        readable = contextforge_ops.look_up_tools(connector_id)
        for person_uid, person in people.items():
            changes = bool(person["operator"]) or app.id in rights.get(person_uid, set())
            if not changes and not readable:
                continue  # nothing here is known to only read, so this person's chat has no tools for it
            chosen = server_id if changes else look_up
            own = item | {
                "url": contextforge.endpoint(chosen),
                "instructions": instructions_for(changes),
                "changes": changes,
            }
            if not uid:
                own |= {"id": f"{app.id}--{person_connectors.tag(person_uid)}", "person": person["email"]}
            if uid and email and own["active"]:
                own["token"] = contextforge_ops.person_key(
                    uid, email, connector_id, chosen, team_id=team if changes else ""
                )
            result.append(own)
    # Everyone's own calendar tools (ctl/calendars/calendar_tools.py).
    from ctl.calendars import calendar_tools

    for item in calendar_tools.assistants(uid):
        # Calendar tools reach the calendar through ContextForge too.
        item |= {"status": "ready" if gateway else "gateway_down", "active": gateway, "app_name": "your calendar"}
        if uid and email and item["active"]:
            item["token"] = contextforge_ops.person_key(
                uid, email, "calendar", str(item["server_id"]), team_id=str(item["team_id"])
            )
        result.append(item)
    return result


def _personal_servers(app_id: str, connector_id: str) -> list[tuple[str, str, str, str]]:
    """Each person's own server for a private app: (uid, email, server ID, team ID).

    The owner's is the app's own connector; everyone else's is their copy, once it is live.
    """
    from ctl.chat import contextforge_ops, person_connectors
    from ctl.household.people import PeopleError

    try:
        people = person_connectors.household()
    except PeopleError:
        return []
    owner = person_connectors.owner_email(app_id)
    found = []
    for person in people:
        if person["email"] == owner:
            server_id, team_id = (
                contextforge_ops.virtual_server(connector_id),
                contextforge_ops.server_team(connector_id),
            )
        else:
            record = person_connectors.servers(person["uid"]).get(connector_id) or {}
            server_id, team_id = str(record.get("server_id") or ""), str(record.get("team_id") or "")
        if server_id and team_id:
            found.append((person["uid"], person["email"], server_id, team_id))
    return found


_deferring = threading.local()
_pending = threading.Event()


@contextmanager
def deferred_sync() -> Iterator[None]:
    """Within this block (on this thread), ``sync_agents`` only notes that chat needs bringing in step.

    App updates run inside it: every app's stop and start would otherwise sync every chat app,
    twice per app. The worker syncs once when no update is left (``sync_pending``).
    """
    _deferring.depth = getattr(_deferring, "depth", 0) + 1
    try:
        yield
    finally:
        _deferring.depth -= 1


def sync_pending() -> bool:
    """Whether a deferred sync is still owed."""
    return _pending.is_set()


def sync_agents(log: Log) -> tuple[bool, str]:
    """Keep every installed chat app's assistants in step; the household one decides the answer."""
    if getattr(_deferring, "depth", 0):
        _pending.set()
        return True, "Chat assistants are brought in step once the updates finish."
    _pending.clear()
    from ctl.calendars import calendar_tools

    calendar_tools.sync(log)
    household = selected()
    result = (True, "Assistants are prepared when chat is installed.")
    state = ControlState.runtime()
    for app in chat_apps():
        if not installed(app.id, state):
            continue
        if stopped(app.id, state):
            # Nothing answers while it's stopped; starting it brings it in step (``app_control.refresh_chat``).
            if app.id == household.id:
                result = (True, f"{app.manifest.name} is stopped; its assistants are set up when it starts.")
            continue
        ok, detail = backend(app).sync_agents(log)
        if app.id == household.id:
            result = (ok, detail)
    # The voice assistant hands the same tools to whoever is talking.
    from ctl.ai import voice_tools

    voice_tools.sync(log)
    return result


def assistant_report(uid: str, *, operator: bool = False) -> list[dict[str, str]]:
    return backend(selected()).assistant_report(uid, operator=operator)


def revoke(subject: str) -> None:
    """Take a person's app tools out of every installed chat app, and remove their own copies of private apps' tools."""
    import logging

    from ctl.calendars import calendar_tools
    from ctl.chat import person_connectors

    for app in chat_apps():
        if installed(app.id):
            backend(app).revoke(subject)
    log = logging.getLogger("mu3lab.access").info
    person_connectors.forget(subject, log)
    calendar_tools.forget(subject, log)
    # Their voice tools go with the file rewritten without them.
    from ctl.ai import voice_tools

    voice_tools.sync(log)
