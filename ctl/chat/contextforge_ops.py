"""Keep ContextForge in step with Mu3Lab's connectors and people.

A connector that goes live is registered (or switched back on) and gets its
virtual server the first time; one that stops is switched off, so its tools
disappear from chat until it is back. Virtual servers and their tools are
then the operators' to change in ContextForge's screens.
"""

from __future__ import annotations

import secrets
import shutil
import time
from collections.abc import Callable

from ctl.chat import person_connectors
from ctl.chat.contextforge import KEY_PREFIX, ContextForge, ContextForgeError, client, safe_name, tool_ids
from ctl.chat.mcp_registry import credential_path
from ctl.host.runtime import RuntimePaths
from ctl.manifest.mcp_review import load as load_review
from ctl.store import records
from ctl.store.env_secrets import read_runtime_env
from ctl.store.secrets import SecretStore

Log = Callable[[str], None]
# Per connector: its gateway and virtual server IDs in ContextForge.
SCOPE = "tool-gateway"
# Per person and connector: the LobeChat key (secret store).
KEY_SCOPE = "contextforge-key"


def starting_tools(server) -> set[str] | None:
    """The tools a new virtual server starts with: the review's, or all when there is none."""
    if not server.review:
        return None
    review = load_review(server.id, server.review)
    on = {category.id for category in review.categories if category.default_on}
    return {tool.name for tool in review.tools.values() if tool.category in on}


def server_name(app_name: str, server) -> str:
    return safe_name(f"{app_name} - {server.name}")


def connect(server, app_name: str, log: Log) -> tuple[bool, str]:
    """Register a live connector and make sure it has its virtual server."""
    from ctl.engine.service_state import tailnet_dns_name

    token = read_runtime_env(credential_path(server.id)).get("MCP_AUTH_TOKEN", "")
    try:
        wanted = starting_tools(server)
    except (OSError, ValueError) as exc:
        return False, f"{server.name}'s tool review could not be read: {exc}"
    try:
        with client() as api:
            dns_name = tailnet_dns_name()
            if dns_name:
                api.ensure_chat_provider(dns_name)
            # A private app's own connector holds the owner's key, so only the owner may reach it;
            # everyone else gets their own copy (ctl/chat/person_connectors.py).
            team_id = person_connectors.owner_team(api, server.service_id) if server.per_person else ""
            if server.per_person and not team_id:
                return False, f"{app_name}'s owner is not in the household, so nobody may use its tools."
            gateway = api.ensure_gateway(
                server.id,
                server.endpoint,
                token,
                f"{app_name}: {server.name}",
                dict(getattr(server, "headers", ())),
                team_id=team_id,
            )
            tools = api.tools(str(gateway["id"]))
            if not tools:
                return False, f"ContextForge found no tools on {server.name}."
            virtual = api.ensure_server(
                server_name(app_name, server),
                f"The tools {app_name}'s assistant can use.",
                tool_ids(tools, wanted),
                team_id=team_id,
            )
            if team_id:
                api.keep_server_to_team(virtual, team_id)
            if dns_name:
                api.accept_chat_sign_ins(virtual, dns_name)
    except ContextForgeError as exc:
        log(f"{server.name} was not registered in ContextForge: {exc}")
        return False, str(exc)
    records.put(
        SCOPE, server.id, {"gateway_id": str(gateway["id"]), "server_id": str(virtual["id"]), "team_id": team_id}
    )
    return True, f"{server.name} is connected through ContextForge."


def disconnect(server, log: Log) -> tuple[bool, str]:
    """Switch a stopped connector off; its virtual server and the operators' choices stay."""
    record = records.get(SCOPE, server.id)
    if not record.get("gateway_id"):
        return True, f"{server.name} was not registered in ContextForge."
    try:
        with client() as api:
            api.set_gateway_active(record["gateway_id"], False)
    except ContextForgeError as exc:
        log(f"{server.name} was not switched off in ContextForge: {exc}")
        return False, str(exc)
    return True, f"{server.name} is switched off in ContextForge."


def virtual_server(connector_id: str) -> str:
    return str(records.get(SCOPE, connector_id).get("server_id") or "")


def server_team(connector_id: str) -> str:
    """The team an app's own virtual server is kept to ("" when everyone may use it)."""
    return str(records.get(SCOPE, connector_id).get("team_id") or "")


def ensure_accounts(emails: list[str]) -> None:
    """A ContextForge account for each person, so the sign-in Open WebUI passes on finds them.

    ContextForge does not create accounts for sign-ins reaching its MCP endpoint.
    """
    with client() as api:
        for email in emails:
            api.ensure_user(email, email.split("@")[0], secrets.token_urlsafe(32))


# Which of a person's keys ContextForge lists as active, shared by every key check for a minute.
# ContextForge allows 30 requests a minute on its key routes and then locks Mu3Lab out, and one
# sync checks every connector's key for everyone.
ACTIVE_KEYS_SECONDS = 60
_ACTIVE_KEYS: dict[str, tuple[set[str], float]] = {}


def _active_keys(api: ContextForge, email: str) -> set[str]:
    ids, until = _ACTIVE_KEYS.get(email, (set(), 0.0))
    if until <= time.monotonic():
        ids = {str(key.get("id")) for key in api.keys(email) if key.get("is_active", True)}
        _ACTIVE_KEYS[email] = (ids, time.monotonic() + ACTIVE_KEYS_SECONDS)
    return ids


def person_key(
    uid: str, email: str, connector_id: str, server_id: str, paths: RuntimePaths | None = None, *, team_id: str = ""
) -> str:
    """This person's LobeChat key for one virtual server, created the first time.

    A saved key is reused only while ContextForge still lists it as active, so a key
    an operator revoked in ContextForge's screens is replaced on the next sync.
    """
    store = SecretStore(paths or RuntimePaths())
    name = f"{uid}:{connector_id}"
    saved = store.get(KEY_SCOPE, name)
    label = f"{KEY_PREFIX}{connector_id}"
    with client(paths) as api:
        same = isinstance(saved, dict) and saved.get("server_id") == server_id and saved.get("team_id", "") == team_id
        if same and saved.get("token"):
            try:
                live = _active_keys(api, email)
            except ContextForgeError:
                # ContextForge is down: keep the saved key rather than fail the whole sync.
                return str(saved["token"])
            if saved.get("key_id") and str(saved["key_id"]) in live:
                return str(saved["token"])
        _ACTIVE_KEYS.pop(email, None)
        api.ensure_user(email, email.split("@")[0], secrets.token_urlsafe(32))
        # A key whose text Mu3Lab no longer holds (or for another server) cannot be shown again; replace it.
        for key in api.keys(email):
            if key.get("name") == label or str(key.get("name", "")).startswith(f"{label}-"):
                api.revoke_key(str(key["id"]))
        # Revoked keys keep their names in ContextForge, so each new one gets its own.
        key_id, token = api.create_key(email, f"{label}-{secrets.token_hex(3)}", server_id, team_id)
    store.put(
        KEY_SCOPE,
        name,
        {"server_id": server_id, "team_id": team_id, "key_id": key_id, "email": email, "token": token},
    )
    return token


def revoke_person(uid: str, email: str, paths: RuntimePaths | None = None) -> None:
    """Withdraw every LobeChat key Mu3Lab made for this person.

    Raises when keys were saved for them but no email is known to find those keys by,
    so the revocation stays pending instead of leaving the keys working.
    """
    store = SecretStore(paths or RuntimePaths())
    names = [f"{uid}:{connector}" for connector in records.names(SCOPE, paths or RuntimePaths())]
    saved = [item for item in (store.get(KEY_SCOPE, name) for name in names) if isinstance(item, dict)]
    emails = {email} if email else set()
    emails |= {str(item["email"]) for item in saved if item.get("email")}
    if saved and not emails:
        raise ContextForgeError("This person's email is unknown, so their ContextForge keys could not be found.")
    if emails:
        with client(paths) as api:
            for address in sorted(emails):
                _ACTIVE_KEYS.pop(address, None)
                for key in api.keys(address):
                    api.revoke_key(str(key["id"]))
    for name in names:
        store.delete(KEY_SCOPE, name)


def remove_admin(email: str, paths: RuntimePaths | None = None) -> None:
    """Take ContextForge administrator rights at once; ContextForge would only do it at their next sign-in."""
    with client(paths) as api:
        api.remove_admin(email)


def retire_old_gateway(log: Log, paths: RuntimePaths | None = None) -> None:
    """Remove the tool gateway ContextForge replaced, on computers installed before it."""
    from ctl.host import actions

    project = (paths or RuntimePaths()).projects / "mcp-gateway"
    if not (project / "docker-compose.yml").is_file():
        return
    rc, output = actions.compose_down(project, log)
    if rc == 0:
        shutil.rmtree(project, ignore_errors=True)
        log("The old tool gateway was removed; ContextForge serves app tools now.")
    else:
        log(f"The old tool gateway could not be removed yet: {output[-300:]}")
