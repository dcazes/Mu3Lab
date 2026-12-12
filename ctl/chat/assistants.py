"""What chat says about the household's app assistants: their names, and the main assistant's instructions.

``ctl.chat.librechat_ops`` puts these in LibreChat; the voice assistant and the Ask widget use the same
``guide`` to the installed apps.
"""

from __future__ import annotations

from typing import Any

from ctl.ai import agent_context
from ctl.manifest.catalog import cached
from ctl.store.control_state import ControlState

# Our tool connections. Kept short: chat puts the connection's name in every tool's name, and models
# copy long tool names wrong ("Tool not found").
CONNECTION_PREFIX = "m3-"
# What a person's tag keeps in a connection name: enough to tell a household's people apart.
TAG_LENGTH = 6


def connection_id(item_id: str) -> str:
    """The short ID of an assistant's tool connection: ``m3-grocy``, ``m3-immich-b54595`` for one person's."""
    app_id, _, tag = item_id.partition("--")
    return f"{CONNECTION_PREFIX}{app_id}" + (f"-{tag[-TAG_LENGTH:]}" if tag else "")


# How an assistant whose tools are out of reach is marked in the model menu.
MARKS = {"stopped": "stopped", "asleep": "asleep", "gateway_down": "unavailable", "connector_down": "unavailable"}


def menu_name(title: str, status: str) -> str:
    """``Nextcloud (stopped)``; a title with a note of its own keeps one pair: ``qBittorrent (admins, stopped)``."""
    mark = MARKS.get(status)
    if not mark:
        return title
    return f"{title[:-1]}, {mark})" if title.endswith(")") else f"{title} ({mark})"


def _listing(item: dict[str, Any], gateway_down: str) -> str:
    """One app assistant for the main assistant, with whether it can reach its app now."""
    status = str(item.get("status") or "ready")
    line = f"- {menu_name(item['title'], status)}: {item['description']}"
    if status == "ready" or (status == "gateway_down" and gateway_down):
        return line  # ContextForge being down is said once, below the list
    cause, fix = agent_context.out_of_reach(
        str(item.get("app_name") or item["title"]),
        status,
        gateway=gateway_down or "ContextForge",
        connector_state=str(item.get("connector_state") or ""),
        machine=str(item.get("machine") or ""),
    )
    return f"{line} Out of reach right now: {cause}. {fix}"


def main_instructions(
    assistants: list[dict[str, Any]],
    guide: str = "",
    *,
    now: str,
    pick: str,
    calendar_tools: bool = False,
    gateway_down: str = "",
    delegates: bool = False,
) -> str:
    """The main assistant, told which app assistants exist, whether each can reach its app now, and what every
    installed app is for.

    ``guide`` (``agent_context.household_guide``) lets it answer questions about the apps themselves,
    such as what one is for or how to get it on a phone, without sending people elsewhere.
    ``gateway_down`` names ContextForge while it is stopped: then no assistant reaches its app.
    ``now`` and ``pick`` are how the chat app gives the date and offers an assistant.
    ``delegates``: it can hand work to the app assistants itself (LibreChat's subagents), so ``pick``
    says how, and it no longer tells people it has no app tools.
    """
    if assistants:
        listing = "\n".join(_listing(item, gateway_down) for item in assistants)
        offline = (
            f"\n\nRight now {gateway_down}, the part of Mu3Lab that connects chat to the household's apps, is "
            f"stopped, so none of these assistants can reach its app{', and your calendar tools are offline' if calendar_tools else ''}. "
            "Say so plainly whenever someone asks for anything inside an app. "
            f"{agent_context.start_in_dashboard(gateway_down)} {agent_context.who_fixes(None)}"
            if gateway_down
            else ""
        )
        apps = f"These app assistants can read and change data in their app:\n{listing}{offline}\n\n{pick}"
    else:
        apps = (
            "No app assistants are available yet. When someone asks about their apps, explain that an "
            "administrator can install apps from the Mu3Lab dashboard (Apps, then Discover); apps with chat "
            "support then get their own assistant here."
        )
    household = (
        "\n\nThe household's installed apps (all private to this server; reach them on devices connected to the "
        f"household's Tailscale network, signing in with the Mu3Lab account):\n{guide}\n\n"
        "Answer questions about what these apps are for, which to use, or how to open them or get them on a "
        "phone yourself. Anything that needs the person's data in an app goes to that app's assistant. Do not "
        "guess at who else can see something, such as administrators: what an administrator can see differs "
        "by app, and each app's assistant knows."
        if guide
        else ""
    )
    calendar = (
        "\n\nCalendar: you have tools for the person's own Mu3Lab calendar, the same one the Mu3Lab dashboard, "
        "Nextcloud and their phone show. List events before changing one, use the IDs the tools return, give times "
        "in the person's time zone, and ask before moving or deleting an event. If you have no calendar tools in "
        "this chat, they did not connect: say so plainly, and never answer from memory."
        if calendar_tools
        else ""
    )
    return (
        f"{now}\n\n"
        "You are Mu3Lab, this household's general assistant. You can help with general questions, writing and "
        + (
            "planning. You reach the household's apps only through their app assistants: never claim something "
            "was done in an app unless its assistant reported doing it.\n\n"
            if delegates
            else "planning. Apart from the calendar, you have no app tools: you cannot see or change anything "
            "inside the household's apps, so never claim to have done so.\n\n"
        )
        + f"{apps}{household}{calendar}\n\n"
        "People manage Mu3Lab itself (apps, people, AI settings, backups) in the Mu3Lab dashboard."
    )


def guide(with_assistant: set[str]) -> str:
    """The main assistant's guide to every installed app."""
    from ctl.engine.service_state import tailnet_dns_name

    state = ControlState.runtime()
    if state is None:
        return ""
    installed = [
        app
        for app in cached().apps
        if (record := state.app_installation(app.id))
        and record.get("installed_at")
        and record["state"] != "not_installed"
    ]
    return agent_context.household_guide(installed, with_assistant, tailnet_dns_name() or "")
