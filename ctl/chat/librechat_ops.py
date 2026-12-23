"""Keep everyone's app assistants in LibreChat, through its admin configuration API.

Nobody connects chat by hand. Mu3Lab's own LibreChat administrator
(``ctl.integrations.librechat``) keeps:

* the Base profile: the household's menu (the main Mu3Lab assistant, one assistant per
  app with a connector, and the second model choice) and those apps' tools;
* each person's own profile, once they have a LibreChat account: their whole menu, now
  with administrators-only assistants for Mu3Lab's administrators, their own assistants
  for private apps, and their calendar tools on the main assistant.

Every app tool passes the signed-in person's own Authentik sign-in on to ContextForge
(``{{LIBRECHAT_OPENID_ACCESS_TOKEN}}``), so ContextForge knows and logs who made every call.
While an app's tools are out of reach its assistant stays in the menu, named for why
(``Nextcloud (stopped)``), with no tools and instructions that say why first.

After every change Mu3Lab reads back what LibreChat serves each person, and asks
ContextForge whether each assistant's tools are switched on; the dashboard shows that.

Two more things follow what runs and who asks:

* web search (SearXNG, with Firecrawl reading the pages) is allowed, and speech (Speaches) is in the
  Base profile, only while their app runs;
* chat shows an approval card before every app tool, except the ones known to only read
  (``_approvals``; the rest of the policy is in ``apps/librechat/librechat.yaml``).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

from ctl.catalog.registry import load as load_registry
from ctl.chat import chat_ops, contextforge, contextforge_ops
from ctl.chat.assistants import connection_id, guide, main_instructions, menu_name
from ctl.chat.contextforge import ContextForgeError
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.host.runtime import RuntimePaths
from ctl.household.people import PeopleError, chat_people
from ctl.integrations.librechat import ADMIN_EMAIL, BASE, PASSWORD_ENV, ChatError, LibreChat
from ctl.manifest.catalog import App, cached
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.env_secrets import read_runtime_env

Log = Callable[[str], None]
SCOPE = "librechat-chat"
RECORD = "household"
# LibreChat's own endpoint for Mu3Lab's models (apps/librechat/librechat.yaml).
ENDPOINT = "Mu3Lab"
BASE_MODEL = "mu3lab-chat"
MAIN = "mu3lab"
SPEC_PREFIX = "mu3lab-"
# LibreChat fills this in, in the person's time zone, with each message; without it a model guesses
# the date, and books "tomorrow" a year early.
NOW = (
    'Now: {{current_datetime}}. Work out "today", "tomorrow" and every other date from this, in this time zone; '
    "never assume another year."
)
PICK = (
    "When a request needs one of these apps, name the assistant to use and tell the person to choose it from the "
    "menu at the top of the chat. When its app is out of reach, say so first, with how to fix it."
)
# The main assistant calls each person's app agents itself (LibreChat subagents).
# Changes wait for the approval card the called assistant's tool shows, so neither asks in words too.
DELEGATE = (
    "When a request needs one of these apps, hand it to that app's assistant with your subagent tool, and tell "
    "the person which app you are using. The assistant cannot see this conversation: give it the whole task with "
    "every detail it needs from the conversation (names, dates, amounts, what was decided). For a request that "
    "spans apps, call each assistant in turn and pass on what the earlier ones found, then answer with the "
    "combined result. If an assistant asks for a missing detail, ask the person, then call it again with their "
    "answer. Chat itself shows the person a card to approve or reject each change an assistant makes, so do not "
    "ask for a yes first; if they reject one, it was not done, so say so and do not try it again. When an app is "
    "out of reach, say so first, with how to fix it. People can also "
    "choose an app's assistant from the menu at the top of the chat to talk to it directly."
)
# LibreChat's name for "every tool on this MCP server" in an agent's tool list.
ALL_TOOLS = "sys__all__sys_mcp_"
# LibreChat's own tools that change nothing in an app; every other tool that is not known to only read asks.
OWN_TOOLS = [
    "subagent",
    "web_search",
    "set_memory",
    "delete_memory",
    "tool_search",
    "file_search",
    "skill",
    "read_file",
    "calculator",
    "lc_transfer_to_*",
]
# Speech needs no key on the private network, but LibreChat wants one written down.
NO_KEY = "not-needed"
MAIN_STARTERS = [
    "What can you help me with?",
    "What's on my calendar this week?",
    "Plan dinners from what we have in stock",
    "Which apps should I use for photos and documents?",
]


def _app() -> App:
    return chat_ops.default_app()


def client(paths: RuntimePaths | None = None) -> LibreChat:
    """LibreChat on this server's loopback, as Mu3Lab's administrator."""
    app = _app()
    password = read_runtime_env((paths or RuntimePaths()).projects / app.id / ".env").get(PASSWORD_ENV, "")
    if not password:
        raise ChatError("LibreChat's administrator password is missing; retry its setup.")
    return LibreChat(f"http://127.0.0.1:{app.manifest.service.local_port}", password)


def sync_agents(log: Log) -> tuple[bool, str]:
    from ctl.host import resource_locks
    from ctl.household import access

    with resource_locks.hold(access.CHAT_LOCK):
        return _sync(log)


def revoke(subject: str) -> None:
    """Take this person's own assistants, app agents and tools out of LibreChat; their conversations stay.

    Their sign-in already ends with their Authentik account, so their tools stop working at once.
    """
    from ctl.host import resource_locks
    from ctl.household import access

    with resource_locks.hold(access.CHAT_LOCK):
        entry = records.get(SCOPE, subject)
        if entry.get("account") or entry.get("agents"):
            with client() as api:
                if entry.get("account"):
                    api.delete_profile("user", str(entry["account"]))
                for agent in (entry.get("agents") or {}).values():
                    api.delete_agent(str(agent["id"]))
        records.delete(SCOPE, subject)


def _tool_title(name: str) -> str:
    """A name LibreChat takes for app tools: letters, digits, spaces, hyphens and apostrophes only."""
    cleaned = " ".join(re.sub(r"[^\w '’-]|_", " ", name).split()).lstrip("'’-")
    return cleaned or "App tools"


def _server(item: dict[str, Any]) -> dict[str, Any]:
    """One assistant's app tools: its ContextForge virtual server, reached with the person's own sign-in."""
    return {
        "type": "streamable-http",
        "url": item["url"],
        "title": _tool_title(str(item.get("app_name") or item["title"])),
        "description": item["description"],
        "headers": {"Authorization": "Bearer {{LIBRECHAT_OPENID_ACCESS_TOKEN}}"},
        # Its sign-in is the header above: no OAuth of its own to look for.
        "requiresOAuth": False,
        # Offered through its assistant, not as a loose tool in every chat.
        "chatMenu": False,
        "startup": False,
    }


def _spec(item: dict[str, Any], agent_id: str = "") -> dict[str, Any]:
    """One app assistant in the menu: the person's own app agent, or (the household's Base menu) a preset."""
    active = bool(item.get("active", True))
    spec: dict[str, Any] = {
        "name": SPEC_PREFIX + str(item["id"]),
        "label": menu_name(item["title"], str(item.get("status") or "ready")),
        "description": item["description"],
        "group": "App assistants",
        **({"conversation_starters": list(item["starters"])} if item.get("starters") else {}),
    }
    if agent_id:
        # The agent carries the instructions and tools, the same one the main assistant calls.
        return spec | {"preset": {"endpoint": "agents", "agent_id": agent_id}}
    return spec | {
        # Out of reach: no tools; the assistant stays and its instructions say why.
        **({"mcpServers": [connection_id(str(item["id"]))]} if active else {}),
        "preset": {
            "endpoint": ENDPOINT,
            "model": BASE_MODEL,
            "modelLabel": item["title"],
            "promptPrefix": item["instructions"],
        },
    }


def _agent_body(item: dict[str, Any]) -> dict[str, Any]:
    """One person's app agent: the app assistant's instructions and, while its app is in reach, its tools."""
    active = bool(item.get("active", True))
    return {
        "name": item["title"],
        "description": item["description"],
        "instructions": item["instructions"],
        "provider": ENDPOINT,
        "model": BASE_MODEL,
        "tools": [ALL_TOOLS + connection_id(str(item["id"]))] if active else [],
        "conversation_starters": list(item.get("starters") or []),
        "category": "general",
    }


def _digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _ensure_agents(
    api: LibreChat,
    account: str,
    items: list[dict[str, Any]],
    known: dict[str, dict[str, Any]],
    agents: dict[str, dict[str, Any]],
) -> None:
    """Each of this person's app assistants as an agent Mu3Lab's administrator owns and shares with them alone.

    ``known`` is what the last sync made: ``{item id: {id, _id, digest}}``. An agent is changed only when its
    assistant changed (LibreChat keeps every version), made again if someone deleted it, and deleted once its
    app has no assistant for this person. ``agents`` fills in as it goes, so a sync that fails partway still
    records every agent it made.
    """
    for item in items:
        if item.get("tools_only"):
            continue
        key, body = str(item["id"]), _agent_body(item)
        digest, record = _digest(body), dict(known.get(str(item["id"])) or {})
        if record and api.agent(str(record["id"])) is None:
            record = {}
        if not record:
            made = api.create_agent(body)
            api.share_agent(str(made["_id"]), [account])
            record = {"id": str(made["id"]), "_id": str(made["_id"])}
        elif record.get("digest") != digest:
            api.update_agent(str(record["id"]), body)
        agents[key] = record | {"digest": digest, "tools": body["tools"]}
    for key, record in known.items():
        if key not in agents:
            api.delete_agent(str(record["id"]))


def _running(capability: str) -> App | None:
    """The app with this capability while it runs on a machine that is awake."""
    state = ControlState.runtime()
    app = next((app for app in cached().apps if capability in app.manifest.capabilities), None)
    record = state.app_installation(app.id) if state and app else None
    if not state or not app or not record or record["state"] not in {"running", "degraded"}:
        return None
    return None if app.id in chat_ops.asleep_apps(state) else app


def _speech() -> dict[str, Any]:
    """LibreChat's dictation and read-aloud settings, only while the speech app runs."""
    from ctl.catalog import service_config

    app = _running("speech")
    if not app:
        return {}
    chosen = {
        str(field["key"]): str(field["value"] or "") for field in service_config.read(load_registry().get(app.id))
    }
    url = str(app.manifest.env["MU3LAB_SPEECH_URL"])
    stt = {"url": f"{url}/audio/transcriptions", "apiKey": NO_KEY, "model": chosen["stt_model"]}
    tts = {
        "url": f"{url}/audio/speech",
        "apiKey": NO_KEY,
        "model": chosen["tts_model"],
        "voices": [chosen["tts_voice"]],
    }
    # LibreChat calls no private address it was not told about.
    allowed = [url.split("//", 1)[1].split("/", 1)[0]]
    return {
        "speech": {
            "stt": {"openai": stt, "allowedAddresses": allowed},
            "tts": {"openai": tts, "allowedAddresses": allowed},
            # Ours instead of the browser's own, which can send what is said to its maker.
            "speechTab": {
                "speechToText": {"engineSTT": "external"},
                "textToSpeech": {"engineTTS": "external", "voice": chosen["tts_voice"]},
            },
        }
    }


def _approvals(items: list[dict[str, Any]], look_ups: dict[str, list[str]]) -> dict[str, Any]:
    """The tools that run without an approval card for one person (or the household's Base menu).

    ``look_ups``: per ContextForge virtual server, its tools known to only read (``_prepare_servers``).
    """
    allow = OWN_TOOLS + [
        f"mcp:{connection_id(str(item['id']))}:{name}"
        for item in items
        if item.get("active", True)
        for name in look_ups.get(_server_id(str(item["url"])), [])
    ]
    return {"endpoints": {"agents": {"toolApproval": {"allow": allow}}}}


def _choices() -> list[dict[str, Any]]:
    """The second-ranked source, offered beside the main assistant."""
    from ctl.ai import local_models

    chosen, local = local_models.settings(), local_models.chat_model()
    specs = []
    if chosen["privacy"] == "local_first":
        specs.append(
            {
                "name": local_models.OUTSIDE_ALIAS,
                "label": "Outside providers",
                "description": "For harder questions: sends your messages to the outside AI providers set up in "
                "Mu3Lab.",
                "group": "Models",
                "preset": {"endpoint": ENDPOINT, "model": local_models.OUTSIDE_ALIAS},
            }
        )
    if local and chosen["sources"][0] == "outside":
        specs.append(
            {
                "name": local_models.LOCAL_ALIAS,
                "label": f"{local.name} (private, on this server)",
                "description": "Answers on this server: nothing you send leaves it. Slower and less capable than "
                "outside providers.",
                "group": "Models",
                "preset": {"endpoint": ENDPOINT, "model": local_models.LOCAL_ALIAS},
            }
        )
    return specs


def _menu(
    items: list[dict[str, Any]],
    apps_guide: str,
    gateway_down: str,
    agents: dict[str, dict[str, Any]] | None = None,
    *,
    search: str = "",
) -> tuple[list[dict], dict[str, dict]]:
    """One person's (or the household's) menu and app tools from ``chat_ops.desired_assistants``.

    ``agents`` (one person's, from ``_ensure_agents``): the app assistants become those agents, and the main
    assistant calls the ones that can reach their app as subagents. ``search``: how far web search reaches
    now ("pages", "previews" or "" for none).
    """
    agents = agents or {}
    servers = {connection_id(str(item["id"])): _server(item) for item in items if item.get("active", True)}
    calendar = [item for item in items if item.get("tools_only") and item.get("active", True)]
    apps = [item for item in items if not item.get("tools_only")]
    # The main assistant names only the household's assistants, each app once (a ready one first).
    listed: dict[str, dict[str, Any]] = {}
    for item in apps:
        if item.get("audience") == "operators":
            continue
        if item["title"] not in listed or item.get("active"):
            listed[item["title"]] = item
    # Only agents that can reach their app; one out of reach is still named in the instructions, with why.
    callable_ids = [
        str(agents[str(item["id"])]["id"]) for item in apps if item.get("active", True) and str(item["id"]) in agents
    ]
    instructions = main_instructions(
        list(listed.values()),
        apps_guide,
        calendar_tools=bool(calendar),
        gateway_down=gateway_down,
        now=NOW,
        pick=DELEGATE if callable_ids else PICK,
        delegates=bool(callable_ids),
        search=search,
    )
    specs = [
        {
            "name": MAIN,
            "label": "Mu3Lab",
            "default": True,
            "description": "General help, your calendar, and every app through its assistant."
            if callable_ids
            else "General help, your calendar, and directions to the right app assistant.",
            "conversation_starters": MAIN_STARTERS,
            "memory": True,
            **({"webSearch": True} if search else {}),
            **({"mcpServers": [connection_id(str(item["id"])) for item in calendar]} if calendar else {}),
            **({"subagents": {"enabled": True, "allowSelf": False, "agent_ids": callable_ids}} if callable_ids else {}),
            "preset": {
                "endpoint": ENDPOINT,
                "model": BASE_MODEL,
                "modelLabel": "Mu3Lab",
                "promptPrefix": instructions,
            },
        },
        *_choices(),
        *(_spec(item, str((agents.get(str(item["id"])) or {}).get("id") or "")) for item in apps),
    ]
    return specs, servers


def _desired(uid: str = "", *, operator: bool = False, gateway: bool) -> list[dict[str, Any]]:
    """The household's assistants (``uid`` empty) or one person's, worded for LibreChat."""
    items = chat_ops.desired_assistants(uid, operator=operator, gateway=gateway, now=NOW, person_view=True, cards=True)
    if uid:
        return items
    # The Base profile: shared assistants only; administrators and private apps come per person.
    return [
        item
        for item in items
        if not item.get("person") and not item.get("tools_only") and item.get("audience") != "operators"
    ]


def _sync(log: Log) -> tuple[bool, str]:
    """Bring LibreChat in step with what is running now; it never needs ContextForge to be up to do that."""
    paths = RuntimePaths()
    gateway, up = chat_ops.gateway_name(), chat_ops.gateway_up()
    gateway_down = "" if up else gateway
    people: dict[str, dict] = {}
    try:
        people = chat_people()
        household = _desired(gateway=up)
        everyone = chat_ops.desired_assistants(gateway=up)
        apps_guide = guide({str(item["id"]).split("--")[0] for item in everyone})
        if any(item["active"] for item in everyone):
            _ensure_accounts(log, people)
        search = ("pages" if _running("web_fetch") else "previews") if _running("web_search") else ""
        base_specs, base_servers = _menu(household, apps_guide, gateway_down, search=search)
        wanted = {_server_id(str(item["url"])): str(item["connector"]) for item in everyone if item.get("url")}
        tools, look_ups = _prepare_servers(log, wanted) if up else ({}, {})
        with client() as api:
            api.save_profile(
                *BASE,
                {
                    "modelSpecs": {"list": base_specs},
                    "mcpServers": base_servers,
                    **_speech(),
                    **_approvals(household, look_ups),
                },
            )
            # Nobody browses or publishes agents: Mu3Lab's assistants are the menu (administrators included).
            # Web search's button shows only while it works; without SearXNG it would ask people for keys.
            for role in ("ADMIN", "USER"):
                api.set_role_permissions(role, {"MARKETPLACE": {"USE": False}, "WEB_SEARCH": {"USE": bool(search)}})
            accounts = {str(user.get("email") or "").lower(): user for user in api.users() if user.get("id")}
            menus = {
                uid: _desired(uid, operator=bool(person.get("operator")), gateway=up) for uid, person in people.items()
            }
            # LibreChat gives an agent an app's tools only when its maker's settings name that app's tool
            # server, so Mu3Lab's administrator carries the name of every server anyone has.
            every_server: dict[str, dict] = {}
            for items in menus.values():
                every_server.update(_menu(items, apps_guide, gateway_down)[1])
            if admin := accounts.get(ADMIN_EMAIL):
                api.save_profile("user", str(admin["id"]), {"mcpServers": every_server})
            failures = []
            for uid, person in people.items():
                email = str(person.get("email") or "").lower()
                account = accounts.get(email)
                items = menus[uid]
                previous = records.get(SCOPE, uid, paths)
                if not account:
                    records.put(SCOPE, uid, {"account": "", "checks": {}, "error": ""}, paths)
                    continue
                agents: dict[str, dict[str, Any]] = {}
                try:
                    _ensure_agents(api, str(account["id"]), items, previous.get("agents") or {}, agents)
                    specs, servers = _menu(items, apps_guide, gateway_down, agents, search=search)
                    own = {name: server for name, server in servers.items() if base_servers.get(name) != server}
                    api.save_profile(
                        "user",
                        str(account["id"]),
                        {"modelSpecs": {"list": specs}, "mcpServers": own, **_approvals(items, look_ups)},
                    )
                    checks = _check(items, api.effective(str(account["id"])), tools, gateway, agents)
                    records.put(
                        SCOPE,
                        uid,
                        {"account": str(account["id"]), "checks": checks, "error": "", "agents": agents},
                        paths,
                    )
                except ChatError as exc:
                    kept = {**(previous.get("agents") or {}), **agents}
                    records.put(
                        SCOPE,
                        uid,
                        {"account": str(account["id"]), "checks": {}, "error": str(exc), "agents": kept},
                        paths,
                    )
                    failures.append(str(exc))
                    continue
                failures.extend(
                    f"{result['title']}: {result['detail']}"
                    for result in checks.values()
                    if result["status"] == "failed"
                )
            # People who left the household keep no assistants of their own here.
            known = {str(person.get("email") or "").lower() for person in people.values()}
            for email, account in accounts.items():
                if email not in known and email != ADMIN_EMAIL:
                    api.delete_profile("user", str(account["id"]))
    except (ChatError, ContextForgeError, PeopleError, OSError, ValueError, KeyError) as exc:
        log(f"LibreChat assistants were not updated: {exc}")
        records.put(SCOPE, RECORD, {"error": str(exc), "gateway_down": not up}, paths)
        return False, str(exc)
    records.put(SCOPE, RECORD, {"error": "", "gateway_down": not up}, paths)
    if failures:
        log("LibreChat's check found assistants that do not work: " + "; ".join(failures))
        return False, failures[0]
    if not up:
        return True, f"{gateway} is stopped, so chat tells everyone their app assistants are out of reach."
    return True, "Your assistants are ready."


def _ensure_accounts(log: Log, people: dict[str, dict]) -> None:
    """A ContextForge account for everyone, so the sign-in LibreChat passes on finds them."""
    try:
        contextforge_ops.ensure_accounts(sorted({p["email"] for p in people.values() if p.get("email")}))
    except ContextForgeError as exc:
        log(f"ContextForge accounts were not checked this time: {exc}")


def _server_id(url: str) -> str:
    return url.split("/servers/", 1)[-1].split("/", 1)[0]


def _prepare_servers(log: Log, wanted: dict[str, str]) -> tuple[dict[str, int], dict[str, list[str]]]:
    """Make sure each assistant's virtual server takes LibreChat's sign-ins, and see which tools it has.

    ``wanted``: each server's ID and its connector's. Servers made while there was another chat app trust its
    sign-ins; this corrects them. Returns, by server ID, how many tools are switched on and the names of those
    known to only read; both empty when ContextForge did not answer.
    """
    from ctl.engine.service_state import tailnet_dns_name

    connectors = {connector.id: connector for connector in load_connectors(load_registry())}

    dns_name = tailnet_dns_name()
    try:
        with contextforge.client() as api:
            counts: dict[str, int] = {}
            look_ups: dict[str, list[str]] = {}
            tools = api.tools()
            for server in api.servers():
                server_id = str(server.get("id"))
                if server_id not in wanted:
                    continue
                if dns_name:
                    api.accept_chat_sign_ins(server, dns_name)
                counts[server_id] = len(contextforge._field(server, "associated_tools") or [])
                chosen = contextforge.chosen_tools(server, tools)
                look_ups[server_id] = _reads(connectors.get(wanted[server_id]), chosen, log)
            return counts, look_ups
    except ContextForgeError as exc:
        log(f"LibreChat's tool check could not reach ContextForge: {exc}")
        return {}, {}


def _reads(connector: Any, tools: list[dict[str, Any]], log: Log) -> list[str]:
    """ContextForge's names for the ``tools`` known to only read; the rest ask in chat (none when in doubt)."""
    from ctl.ai.voice_tools import CALENDAR_READS

    try:
        # Without a connector it is the calendar, whose tools have no review.
        known = contextforge_ops.read_tools(connector, tools) if connector else set(CALENDAR_READS)
    except (OSError, ValueError) as exc:
        log(f"{connector.name}'s tool review could not be read, so chat asks before each of its tools: {exc}")
        return []
    return sorted(str(tool["name"]) for tool in tools if contextforge.own_name(tool) in known)


def _check(
    items: list[dict[str, Any]],
    served: dict[str, Any],
    tools: dict[str, int],
    gateway: str,
    agents: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read back what LibreChat serves one person for each assistant, and whether its tools are switched on.

    An app assistant that is an agent (``agents``) must open that agent and give it the app's tools.
    """
    agents = agents or {}
    from ctl.ai import agent_context

    specs = {str(spec.get("name")): spec for spec in ((served.get("modelSpecs") or {}).get("list") or [])}
    servers = served.get("mcpServers") or served.get("mcpConfig") or {}
    main = specs.get(MAIN) or {}
    results: dict[str, dict[str, Any]] = {}
    for item in items:
        name = connection_id(str(item["id"]))
        active = bool(item.get("active", True))
        spec = main if item.get("tools_only") else specs.get(SPEC_PREFIX + str(item["id"]))
        result: dict[str, Any] = {"status": "failed", "tools": 0, "title": item["title"]}
        agent = agents.get(str(item["id"]))
        if agent and not item.get("tools_only"):
            opens = ((spec or {}).get("preset") or {}).get("agent_id") == agent["id"]
            attached = opens and ALL_TOOLS + name in (agent.get("tools") or [])
        else:
            attached = name in ((spec or {}).get("mcpServers") or [])
        if not spec:
            result["detail"] = "LibreChat does not have this assistant."
        elif not active:
            if attached:
                result["detail"] = "LibreChat still gives this assistant its tools."
            else:
                cause, _fix = agent_context.out_of_reach(
                    str(item.get("app_name") or item["title"]),
                    str(item.get("status") or "stopped"),
                    gateway=gateway,
                    connector_state=str(item.get("connector_state") or ""),
                    machine=str(item.get("machine") or ""),
                )
                result |= {"status": "paused", "detail": f"In chat, marked out of reach: {cause}."}
        elif not attached or (servers.get(name) or {}).get("url") != item["url"]:
            result["detail"] = "LibreChat's assistant does not point at this app's tools."
        elif _server_id(str(item["url"])) not in tools:
            result |= {"status": "pending", "detail": f"Set up in LibreChat; {gateway} did not answer the tool check."}
        elif count := tools[_server_id(str(item["url"]))]:
            result |= {"status": "ready", "tools": count, "detail": f"{count} tools are switched on for it."}
        else:
            result["detail"] = f"Set up in LibreChat, but none of this app's tools are switched on in {gateway}."
        results[str(item["id"])] = result
    return results


def assistant_report(uid: str, *, operator: bool = False) -> list[dict[str, str]]:
    """Why each installed app does or does not have an assistant in this person's LibreChat."""
    from ctl.chat import person_connectors

    state = ControlState.runtime()
    if state is None:
        return []
    household = records.get(SCOPE, RECORD, RuntimePaths())
    entry = records.get(SCOPE, uid, RuntimePaths())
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
        check = (entry.get("checks") or {}).get(app.id) or {}
        if not own:
            status, detail = "needs_review", "This app has no chat connector yet."
        elif app.id in asleep:
            status, detail = "paused", f"Shown in chat as asleep; its tools come back when {asleep[app.id]} wakes."
        elif check.get("status") == "failed":
            status, detail = "failed", str(check["detail"])
        elif not live:
            current = next((runtime["state"] for runtime in runtimes if runtime), "not started")
            if current == "stopped" and check.get("status") == "paused":
                status, detail = "paused", "Shown in chat as stopped; its tools come back when the app starts."
            else:
                status, detail = "connector_down", f"Its chat connector is {current.replace('_', ' ')}."
        elif household.get("gateway_down"):
            gateway = chat_ops.gateway_name()
            status, detail = (
                "connector_down",
                f"{gateway} is stopped, so chat can't reach this app. Start {gateway} under Apps.",
            )
        elif check.get("status") == "ready":
            status, detail = "ready", f"Available in chat. {check['detail']}"
        elif check.get("status") == "pending":
            status, detail = "pending", str(check["detail"])
        elif entry and not entry.get("account"):
            status, detail = "pending", "Added once you have opened LibreChat."
        elif entry.get("error") or household.get("error"):
            status, detail = "failed", str(entry.get("error") or household["error"])
        elif any(connector.per_person for connector in own):
            record = next(
                (
                    records.get(person_connectors.SCOPE, f"{connector.id}:{uid}")
                    for connector in own
                    if connector.per_person
                ),
                {},
            )
            status, detail = (
                "pending",
                str(record.get("error") or "Your own copy of this app's tools is being prepared."),
            )
        else:
            status, detail = "pending", "Adding to chat and checking it within five minutes."
        report.append({"id": app.id, "name": app.manifest.name, "status": status, "detail": detail})
    return report
