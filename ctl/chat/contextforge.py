"""ContextForge: the one front door between chat and every app's MCP connector.

Mu3Lab registers each live connector in ContextForge once (a "gateway") and
gives it a virtual server: the set of tools that connector's app assistant
gets. The starting set comes from the connector's review (its reviewed tools
in categories that start on) or, for a connector without a review, every tool
it offers. After that, ContextForge's own screens own the set: Mu3Lab never
changes a virtual server it has already created.

Chat reaches a virtual server at ``/servers/<id>/mcp``:

* Open WebUI and LibreChat pass each person's own Authentik sign-in, which ContextForge
  trusts through the ``mu3lab-chat`` provider below (no keys to keep);
* LobeChat cannot, so Mu3Lab creates a key per person and virtual server.

Mu3Lab acts as ContextForge's built-in administrator, whose password only
Mu3Lab holds; people sign in through Authentik. Keys and API error bodies
never reach logs.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any
from urllib.parse import quote

import httpx

from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App, cached
from ctl.store.env_secrets import read_runtime_env

ADMIN_EMAIL = "mu3lab@contextforge.example.com"
PASSWORD_ENV = "CONTEXTFORGE_ADMIN_PASSWORD"
# How chat apps reach it, on the mu3lab_mcp network.
INTERNAL = "http://contextforge:4444"
# The trusted issuer for sign-ins Open WebUI passes on with tool calls.
CHAT_PROVIDER = "mu3lab-chat"
KEY_DAYS = 90
KEY_PREFIX = "mu3lab-lobechat-"
# ContextForge refuses (HTTP 422) any connector, virtual server or sign-in provider name with other characters.
UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.\- ]+")


# Mu3Lab's administrator sign-in, reused for a while by every client in this process.
SIGN_IN_REUSE_SECONDS = 300
_SIGN_INS: dict[tuple[str, str, str], tuple[str, float]] = {}
_SIGN_IN_LOCK = threading.Lock()


class ContextForgeError(RuntimeError):
    """A safe message for the dashboard or worker; ``status`` is ContextForge's HTTP answer, if any."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def safe_name(text: str) -> str:
    """``text`` as a name ContextForge accepts: "Kopia MCP (read-only)" becomes "Kopia MCP read-only"."""
    return " ".join(UNSAFE_NAME.sub(" ", text).split())


def app() -> App:
    return next(item for item in cached().apps if "tool_gateway" in item.manifest.capabilities)


def endpoint(server_id: str) -> str:
    """A virtual server's MCP address, as chat apps reach it."""
    return f"{INTERNAL}/servers/{server_id}/mcp"


def public_origin() -> str:
    """ContextForge's private address on the tailnet, or "" before Tailscale has joined.

    Reads the name the status reconciler saved, so page loads never run host commands.
    """
    from ctl.store import records

    route = app().manifest.route
    host = str(records.get("status", "network").get("dns_name", ""))
    return f"https://{host}:{route.https_port}" if route and host else ""


def client(paths: RuntimePaths | None = None) -> ContextForge:
    """ContextForge on this server's loopback, signed in as Mu3Lab's administrator."""
    item = app()
    password = read_runtime_env((paths or RuntimePaths()).projects / item.id / ".env").get(PASSWORD_ENV, "")
    if not password:
        raise ContextForgeError("ContextForge's administrator password is missing; retry its setup.")
    return ContextForge(f"http://127.0.0.1:{item.manifest.service.local_port}", ADMIN_EMAIL, password)


def _items(data: Any, key: str) -> list[dict[str, Any]]:
    """List endpoints answer with a bare list, or a page holding one."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return list(data.get(key) or data.get("items") or data.get("data") or [])
    return []


def _field(item: dict[str, Any], snake: str) -> Any:
    """ContextForge answers in camelCase for some models and snake_case for others."""
    if snake in item:
        return item[snake]
    head, *rest = snake.split("_")
    return item.get(head + "".join(part.title() for part in rest))


class ContextForge:
    def __init__(self, origin: str, email: str, password: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self.client = httpx.Client(base_url=origin.rstrip("/"), timeout=60, transport=transport)
        self.email = email
        self.password = password
        self.signed_in = False

    def __enter__(self) -> ContextForge:
        return self

    def __exit__(self, *_args: object) -> None:
        self.client.close()

    def _sign_in(self, *, fresh: bool = False) -> None:
        """Sign in, or reuse this process's recent sign-in (``SIGN_IN_REUSE_SECONDS``).

        ContextForge locks out an account that signs in more than ten times a minute, and one chat
        sync makes many requests; starting several apps at once made several syncs in a row.
        """
        key = (str(self.client.base_url), self.email, hashlib.sha256(self.password.encode()).hexdigest())
        with _SIGN_IN_LOCK:
            token, until = _SIGN_INS.get(key, ("", 0.0))
            if fresh or not token or until <= time.monotonic():
                data = self._send("POST", "/v1/auth/email/login", json={"email": self.email, "password": self.password})
                token = str((data or {}).get("access_token") or "") if isinstance(data, dict) else ""
                if not token:
                    raise ContextForgeError("ContextForge did not sign Mu3Lab in.")
                _SIGN_INS[key] = (token, time.monotonic() + SIGN_IN_REUSE_SECONDS)
        self.client.headers["Authorization"] = f"Bearer {token}"
        self.signed_in = True

    def _send(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.client.request(method, path, **kwargs)
            data = response.json() if response.content else None
        except (httpx.HTTPError, ValueError):
            raise ContextForgeError("ContextForge could not be reached.") from None
        if not response.is_success:
            raise ContextForgeError(
                f"ContextForge did not accept this request (HTTP {response.status_code}).", response.status_code
            )
        return data

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.signed_in:
            self._sign_in()
        try:
            return self._send(method, path, **kwargs)
        except ContextForgeError as exc:
            if exc.status != 401:
                raise
            # A reused sign-in expired (or ContextForge restarted with a new key): sign in once more.
            self._sign_in(fresh=True)
            return self._send(method, path, **kwargs)

    def access_token(self) -> str:
        """Mu3Lab's own short-lived sign-in, which Open WebUI's connection test passes to the virtual servers."""
        if not self.signed_in:
            self._sign_in()
        return str(self.client.headers["Authorization"]).removeprefix("Bearer ")

    # --- Connectors (gateways) and their tools -----------------------------------

    def gateways(self) -> list[dict[str, Any]]:
        return _items(self.request("GET", "/v1/gateways", params={"limit": 0, "include_inactive": True}), "gateways")

    def ensure_gateway(
        self,
        name: str,
        url: str,
        token: str,
        description: str,
        headers: dict[str, str] | None = None,
        *,
        team_id: str = "",
    ) -> dict[str, Any]:
        """Register a connector, or point an existing registration at its current address, key and headers.

        With ``team_id`` only that team (and ContextForge's administrators) can see it and its tools.
        """
        name = safe_name(name)
        body: dict[str, Any] = {
            "name": name,
            "url": url,
            "description": description,
            "transport": "STREAMABLEHTTP",
            "visibility": "team" if team_id else "public",
        }
        if team_id:
            body["team_id"] = team_id
        if headers:
            sent = ([{"key": "Authorization", "value": f"Bearer {token}"}] if token else []) + [
                {"key": key, "value": value} for key, value in headers.items()
            ]
            body |= {"auth_type": "authheaders", "auth_headers": sent}
        elif token:
            body |= {"auth_type": "bearer", "auth_token": token}
        current = next((item for item in self.gateways() if item.get("name") == name), None)
        if current is None:
            return self.request("POST", "/v1/gateways", json=body)  # reads its tools on the way in
        updated = self.request("PUT", f"/v1/gateways/{current['id']}", json=body)
        self.set_gateway_active(str(current["id"]), True)
        # An updated connector may bring new tools; ContextForge no longer looks for them on a timer.
        try:
            self.request("POST", f"/v1/gateways/{current['id']}/tools/refresh")
        except ContextForgeError:
            pass  # the tools it already knows still work; the next start or update asks again
        return updated or current

    def delete_gateway(self, gateway_id: str) -> None:
        self._delete(f"/v1/gateways/{gateway_id}")

    def set_gateway_active(self, gateway_id: str, active: bool) -> None:
        self.request("POST", f"/v1/gateways/{gateway_id}/state", params={"activate": str(active).lower()})

    def tools(self, gateway_id: str) -> list[dict[str, Any]]:
        params = {"gateway_id": gateway_id, "limit": 0, "include_inactive": True}
        return _items(self.request("GET", "/v1/tools", params=params), "tools")

    # --- Virtual servers -----------------------------------------------------------

    def servers(self) -> list[dict[str, Any]]:
        return _items(self.request("GET", "/v1/servers", params={"limit": 0, "include_inactive": True}), "servers")

    def ensure_server(self, name: str, description: str, tool_ids: list[str], *, team_id: str = "") -> dict[str, Any]:
        """Create a virtual server once; an existing one is left exactly as operators made it.

        With ``team_id`` only that team (and ContextForge's administrators) can reach it.
        """
        name = safe_name(name)
        current = next((item for item in self.servers() if item.get("name") == name), None)
        if current is not None:
            return current
        server: dict[str, Any] = {"name": name, "description": description, "associated_tools": tool_ids}
        if team_id:
            server["team_id"] = team_id
            return self.request(
                "POST", "/v1/servers", json={"server": server, "visibility": "team", "team_id": team_id}
            )
        return self.request("POST", "/v1/servers", json={"server": server, "visibility": "public"})

    def server(self, server_id: str) -> dict[str, Any]:
        return self.request("GET", f"/v1/servers/{server_id}")

    def set_server_tools(self, server: dict[str, Any], tool_ids: list[str]) -> None:
        """Give a virtual server exactly these tools (by ContextForge ID)."""
        self.request("PUT", f"/v1/servers/{server['id']}", json={"associated_tools": tool_ids})

    def make_server_public(self, server: dict[str, Any]) -> None:
        """Let everyone in the household reach a virtual server."""
        if _field(server, "visibility") == "public":
            return
        self.request("PUT", f"/v1/servers/{server['id']}", json={"visibility": "public"})

    def keep_server_to_team(self, server: dict[str, Any], team_id: str) -> None:
        """Make a virtual server reachable only by one team (and ContextForge's administrators)."""
        if _field(server, "team_id") == team_id and _field(server, "visibility") == "team":
            return
        self.request("PUT", f"/v1/servers/{server['id']}", json={"team_id": team_id, "visibility": "team"})

    def delete_server(self, server_id: str) -> None:
        self._delete(f"/v1/servers/{server_id}")

    # --- Teams: one per person, for their own app tools -----------------------------

    def _team(self, name: str) -> str:
        """A private team made by Mu3Lab (its account owns it); returns its ID."""
        name = safe_name(name)
        # ContextForge lists at most 500 teams per page, far more than a household has.
        data = self.request("GET", "/v1/teams/", params={"limit": 500})
        team = next((item for item in _items(data, "teams") if item.get("name") == name), None)
        if team is None:
            team = self.request(
                "POST", "/v1/teams/", json={"name": name, "description": "Created by Mu3Lab", "visibility": "private"}
            )
        return str(team["id"])

    def _members(self, team_id: str) -> dict[str, str]:
        """Each member's email and role (Mu3Lab's own account is the team's owner)."""
        members = _items(self.request("GET", f"/v1/teams/{team_id}/members"), "members")
        return {
            str(member.get("user_email") or member.get("email") or "").lower(): str(member.get("role") or "")
            for member in members
        }

    def ensure_team(self, name: str, email: str) -> str:
        """A private team whose only household member is ``email``; returns its ID."""
        team_id = self._team(name)
        if email.lower() not in self._members(team_id):
            self.request("POST", f"/v1/teams/{team_id}/members", json={"email": email, "role": "member"})
        return team_id

    def ensure_team_members(self, name: str, emails: set[str]) -> str:
        """A private team whose household members are exactly ``emails``; returns its ID."""
        team_id = self._team(name)
        wanted = {email.lower() for email in emails if email}
        current = self._members(team_id)
        for email in sorted(wanted - set(current)):
            self.request("POST", f"/v1/teams/{team_id}/members", json={"email": email, "role": "member"})
        for email, role in sorted(current.items()):
            if email and email not in wanted and role != "owner":
                self._delete(f"/v1/teams/{team_id}/members/{quote(email, safe='')}")
        return team_id

    def delete_team(self, team_id: str) -> None:
        self._delete(f"/v1/teams/{team_id}")

    def _delete(self, path: str) -> None:
        """Delete something; one already gone is fine."""
        try:
            self.request("DELETE", path)
        except ContextForgeError as exc:
            if exc.status != 404:
                raise

    def accept_chat_sign_ins(self, server: dict[str, Any], dns_name: str) -> None:
        """Let a virtual server take the Authentik sign-ins chat apps pass on (Open WebUI, LibreChat).

        ContextForge's MCP endpoint takes an outside sign-in only on a virtual server
        with OAuth on and that issuer listed, checked against the audiences in ``resource``
        (each chat app's Authentik client ID; the trusted provider from ``ensure_chat_provider``
        covers its REST API alone). Left empty, ContextForge would keep the first audience it
        saw and refuse the other chat app. The person must already have an account here
        (``contextforge_ops.ensure_accounts``). Mu3Lab's own keys keep working: ContextForge issued them.
        """
        clients = _chat_clients(dns_name)
        issuers, audiences = [issuer for issuer, _ in clients], [client_id for _, client_id in clients]
        wanted = {"authorization_servers": issuers, "client_id": audiences[0], "resource": audiences}
        config = _field(server, "oauth_config") or {}
        if _field(server, "oauth_enabled") and all(config.get(key) == value for key, value in wanted.items()):
            return
        self.request(
            "PUT",
            f"/v1/servers/{server['id']}",
            json={"oauth_enabled": True, "oauth_config": {**config, **wanted}},
        )

    # --- People and their keys (LobeChat) -----------------------------------------

    def ensure_user(self, email: str, full_name: str, password: str) -> None:
        """An account for someone who has not signed in yet; Authentik sign-in links to it by email.

        The password is random and never shown: ContextForge refuses password sign-in to
        anyone but its administrator while Authentik sign-in is on.
        """
        if self.user(email) is not None:
            return
        self.request(
            "POST",
            "/v1/auth/email/admin/users",
            json={"email": email, "password": password, "full_name": full_name, "is_admin": False},
        )

    def user(self, email: str) -> dict[str, Any] | None:
        """Someone's ContextForge account, or ``None`` when there is none; any other failure raises."""
        try:
            data = self.request("GET", f"/v1/auth/email/admin/users/{email}")
        except ContextForgeError as exc:
            if exc.status == 404:
                return None
            raise
        return data if isinstance(data, dict) else {}

    def delete_user(self, email: str) -> bool:
        """Delete someone's ContextForge account; False when they had none."""
        if self.user(email) is None:
            return False
        self.request("DELETE", f"/v1/auth/email/admin/users/{email}")
        return True

    def remove_admin(self, email: str) -> None:
        """Take ContextForge's administrator rights from someone, if they have an account and the rights."""
        current = self.user(email)
        if current is None or not _field(current, "is_admin"):
            return
        self.request("PATCH", f"/v1/auth/email/admin/users/{email}", json={"is_admin": False})

    def keys(self, email: str = "") -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": 1000}
        if email:
            params["user_email"] = email
        return [
            item
            for item in _items(self.request("GET", "/v1/tokens/admin/all", params=params), "tokens")
            if str(item.get("name", "")).startswith(KEY_PREFIX)
        ]

    def create_key(self, email: str, name: str, server_id: str, team_id: str = "") -> tuple[str, str]:
        """A key that acts as ``email`` and reaches only one virtual server: its ID and its text.

        A server kept to a team needs the key made in that team; a key without one is public-only.
        """
        body: dict[str, Any] = {
            "name": name,
            "description": "Created by Mu3Lab for LobeChat",
            "user_email": email,
            "scope": {"server_id": server_id},
            # ContextForge requires an expiry (REQUIRE_TOKEN_EXPIRATION); an expired key is no longer
            # listed as active, so the next sync replaces it (contextforge_ops.person_key).
            "expires_in_days": KEY_DAYS,
        }
        if team_id:
            body["team_id"] = team_id
        data = self.request("POST", "/v1/tokens", json=body) or {}
        token = data.get("access_token") if isinstance(data, dict) else None
        key = data.get("token") if isinstance(data, dict) else None
        if not token or not isinstance(key, dict) or not key.get("id"):
            raise ContextForgeError("ContextForge did not return the new key.")
        return str(key["id"]), str(token)

    def revoke_key(self, key_id: str) -> None:
        self.request("DELETE", f"/v1/tokens/admin/{key_id}")

    # --- Sign-in providers -----------------------------------------------------------

    def ensure_chat_provider(self, dns_name: str) -> None:
        """Trust the Authentik sign-ins Open WebUI passes on with each person's tool calls.

        Only tokens Authentik issued to Open WebUI are accepted (``api_audience``).
        Its sign-in button is not for people: the client secret is not ContextForge's.
        """
        issuer, client_id = _chat_issuer(dns_name)
        base = f"https://{dns_name}/application/o"
        body = {
            "name": CHAT_PROVIDER,
            "display_name": "Mu3Lab chat - used by Open WebUI - not for signing in here",
            "provider_type": "oidc",
            "client_id": client_id,
            "client_secret": "not-used-for-sign-in",
            "authorization_url": f"{base}/authorize/",
            "token_url": f"{base}/token/",
            "userinfo_url": f"{base}/userinfo/",
            "issuer": issuer,
            "jwks_uri": f"{issuer}jwks/",
            "scope": "openid profile email",
            "auto_create_users": True,
            "provider_metadata": {"groups_claim": "groups", "admin_groups": ["mu3lab-operators"]},
            "trusted_for_api_auth": True,
            "api_audience": client_id,
        }
        existing = {str(item.get("id")) for item in _items(self.request("GET", "/v1/auth/sso/admin/providers"), "")}
        if CHAT_PROVIDER in existing:
            self.request("PUT", f"/v1/auth/sso/admin/providers/{CHAT_PROVIDER}", json=body)
        else:
            self.request("POST", "/v1/auth/sso/admin/providers", json={"id": CHAT_PROVIDER, **body})


def _chat_issuer(dns_name: str) -> tuple[str, str]:
    """Open WebUI's Authentik issuer and client ID: who signs the tokens it passes on, and for whom."""
    from ctl.chat.chat_ops import by_workspace

    chat = by_workspace("open_webui")
    oidc = chat.manifest.sign_in.oidc
    if oidc is None:
        raise ContextForgeError("Open WebUI has no Authentik sign-in to trust.")
    # Authentik's per-application issuer (ctl/household/authentik_blueprints.py names the application).
    return f"https://{dns_name}/application/o/mu3lab-{chat.id}/", oidc.client_id


def _chat_clients(dns_name: str) -> list[tuple[str, str]]:
    """Every chat app that passes people's sign-ins on: its Authentik issuer and client ID, Open WebUI first."""
    from ctl.chat.chat_ops import chat_apps

    found = [_chat_issuer(dns_name)]
    for chat in chat_apps():
        oidc = chat.manifest.sign_in.oidc
        if oidc and oidc.forwards_sign_in and oidc.client_id != found[0][1]:
            found.append((f"https://{dns_name}/application/o/mu3lab-{chat.id}/", oidc.client_id))
    return found


def chosen_tools(server: dict[str, Any], tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which of a connector's ``tools`` a virtual server has (ContextForge lists them by ID or by name)."""
    listed = {str(item) for item in (_field(server, "associated_tools") or [])}
    return [tool for tool in tools if str(tool.get("id")) in listed or str(tool.get("name")) in listed]


def own_name(tool: dict[str, Any]) -> str:
    """A tool's name as its connector gives it (ContextForge prefixes its own)."""
    return str(_field(tool, "original_name") or tool.get("name"))


def tool_ids(tools: list[dict[str, Any]], wanted: set[str] | None) -> list[str]:
    """ContextForge IDs of a connector's tools by their own names; ``None`` means all of them."""
    return [str(tool["id"]) for tool in tools if tool.get("id") and (wanted is None or own_name(tool) in wanted)]
