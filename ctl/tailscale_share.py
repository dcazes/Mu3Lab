"""This server's Tailscale share links for outside people, through a limited Tailscale OAuth client.

Someone outside the household reaches this server, and nothing else on the tailnet, through a
Tailscale share of this one machine (``ctl.outside_sharing``). Tailscale's API cannot create a
share link with an OAuth client (a share belongs to a person), so an administrator makes it in
Tailscale's own page: Share, then Copy share link. Mu3Lab then finds that link
(``newest_unclaimed``), shows whether the person accepted it, and withdraws it when their access
ends (``withdraw``), which ends their reach to this server.

The client needs only these scopes: ``device_invites`` (list and withdraw share links),
``policy_file:read`` with the ``devices:core:read`` and ``devices:posture_attributes:read`` it
requires (read the access rules, to check that shared users reach only the ports they need). It never
changes the tailnet's access rules: one bad write there can lock the owner out of their own
tailnet, so ``policy_check`` only reads them and suggests the rule to add.
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import httpx

from ctl.runtime import RuntimePaths
from ctl.store.secrets import SecretStore

API = "https://api.tailscale.com/api/v2"
SCOPE, NAME = "tailscale", "oauth-client"
SCOPES = ("device_invites", "policy_file:read", "devices:core:read", "devices:posture_attributes:read")
CLIENTS_PAGE = "https://login.tailscale.com/admin/settings/trust-credentials"
TIMEOUT = 15
# Tokens last an hour; one is reused until a minute before.
_token: dict[str, Any] = {}
_token_lock = threading.Lock()


class TailscaleError(RuntimeError):
    """A Tailscale step that could not be done, in words the administrator can act on."""


def _credentials(paths: RuntimePaths | None = None) -> dict[str, str]:
    saved = SecretStore(paths or RuntimePaths()).get(SCOPE, NAME)
    return saved if isinstance(saved, dict) and saved.get("client_id") and saved.get("client_secret") else {}


def connected(paths: RuntimePaths | None = None) -> bool:
    return bool(_credentials(paths))


def _fetch_token(client_id: str, client_secret: str) -> dict[str, Any]:
    try:
        response = httpx.post(
            f"{API}/oauth/token",
            data={"client_id": client_id, "client_secret": client_secret, "grant_type": "client_credentials"},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise TailscaleError(f"Tailscale could not be reached: {type(exc).__name__}.") from None
    if response.status_code in {400, 401, 403}:
        raise TailscaleError("Tailscale did not accept this OAuth client. Check its ID and secret.")
    if response.status_code != 200:
        raise TailscaleError(f"Tailscale answered {response.status_code} when signing in.")
    body = response.json()
    if not isinstance(body, dict) or not body.get("access_token"):
        raise TailscaleError("Tailscale's sign-in answer had no access token.")
    return {
        "token": str(body["access_token"]),
        "until": time.time() + float(body.get("expires_in") or 3600) - 60,
        "client_id": client_id,
    }


def _access_token() -> str:
    creds = _credentials()
    if not creds:
        raise TailscaleError("Connect Tailscale first, in Settings, People, Sharing outside the household.")
    with _token_lock:
        if _token.get("client_id") != creds["client_id"] or _token.get("until", 0) <= time.time():
            _token.clear()
            _token.update(_fetch_token(creds["client_id"], creds["client_secret"]))
        return str(_token["token"])


def _request(method: str, path: str, *, token: str = "", accept: str = "application/json") -> httpx.Response:
    try:
        response = httpx.request(
            method,
            f"{API}{path}",
            headers={"Authorization": f"Bearer {token or _access_token()}", "Accept": accept},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise TailscaleError(f"Tailscale could not be reached: {type(exc).__name__}.") from None
    if response.status_code == 403:
        raise TailscaleError(
            "Tailscale refused: the OAuth client is missing a scope. It needs " + ", ".join(SCOPES) + "."
        )
    if response.status_code >= 400 and response.status_code != 404:
        raise TailscaleError(f"Tailscale answered {response.status_code}.")
    return response


def _node() -> str:
    from ctl.service_state import tailnet_node_id

    node = tailnet_node_id()
    if not node:
        raise TailscaleError("This server's Tailscale ID could not be read. Is Tailscale connected?")
    return node


def _invites(token: str = "") -> list[dict[str, Any]]:
    response = _request("GET", f"/device/{_node()}/device-invites", token=token)
    if response.status_code == 404:
        raise TailscaleError("Tailscale does not know this server. Is it signed in to the same tailnet?")
    body = response.json()
    return [item for item in body if isinstance(item, dict)] if isinstance(body, list) else []


def _share(invite: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(invite.get("id") or ""),
        "url": str(invite.get("inviteUrl") or ""),
        "accepted_by": str((invite.get("acceptedBy") or {}).get("loginName") or "") if invite.get("accepted") else "",
        "created": str(invite.get("created") or ""),
    }


def save(client_id: str, client_secret: str, paths: RuntimePaths | None = None) -> None:
    """Keep the OAuth client once it has proved it can read this server's share links."""
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id or not client_secret.startswith("tskey-client-"):
        raise TailscaleError("Paste the OAuth client's ID and its secret (it starts with tskey-client-).")
    token = _fetch_token(client_id, client_secret)
    _invites(token["token"])
    SecretStore(paths or RuntimePaths()).put(SCOPE, NAME, {"client_id": client_id, "client_secret": client_secret})
    with _token_lock:
        _token.clear()
        _token.update(token)


def forget(paths: RuntimePaths | None = None) -> None:
    SecretStore(paths or RuntimePaths()).delete(SCOPE, NAME)
    with _token_lock:
        _token.clear()


def newest_unclaimed(taken: set[str], after: str = "") -> dict[str, Any] | None:
    """The newest share link of this server that no one else holds, made at or after ``after``.

    ``after`` (an ISO time) leaves out links made before the person was added, such as one the
    administrator made by hand for someone else. One not yet accepted comes first.
    """
    found = [_share(item) for item in _invites() if str(item.get("id") or "") not in taken]
    found = [item for item in found if item["id"] and item["url"] and _not_before(item["created"], after)]
    if not found:
        return None
    found.sort(key=lambda item: (not item["accepted_by"], item["created"]), reverse=True)
    return found[0]


def _not_before(created: str, after: str) -> bool:
    if not after:
        return True
    try:
        made = datetime.fromisoformat(created.replace("Z", "+00:00"))
        since = datetime.fromisoformat(after.replace("Z", "+00:00"))
    except ValueError:
        return True  # an unreadable time: let the administrator see it rather than miss it
    # A minute's grace, for a clock on this server a little ahead of Tailscale's.
    return made >= since - timedelta(minutes=1)


def refresh(shares: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Each share as Tailscale has it now, by the key it was given; None for one withdrawn in Tailscale's own page."""
    live = {str(item.get("id") or ""): _share(item) for item in _invites()}
    return {uid: live.get(str(share.get("id") or "")) for uid, share in shares.items()}


def withdraw(invite_id: str) -> None:
    """Withdraw one share link; once accepted, this ends that person's reach to this server."""
    if not invite_id.isdigit():
        raise TailscaleError("That share link's ID is not one Tailscale issues.")
    _request("DELETE", f"/device-invites/{invite_id}")


def machine_page() -> str:
    """This server's page in Tailscale's admin console, where Share makes a link."""
    from ctl.service_state import tailnet_ip

    address = tailnet_ip()
    return (
        f"https://login.tailscale.com/admin/machines/{address}"
        if address
        else "https://login.tailscale.com/admin/machines"
    )


# --- Access rules ---------------------------------------------------------------------------

_EVERYONE = frozenset({"*", "autogroup:shared"})


def _port_spans(text: str) -> list[tuple[int, int]] | None:
    """``*``, ``443``, ``80-443`` or ``443,8476``; None when it cannot be read."""
    spans = []
    for part in text.split(","):
        part = part.strip()
        if part == "*":
            spans.append((0, 65535))
            continue
        low, _, high = part.partition("-")
        if not low.isdigit() or (high and not high.isdigit()):
            return None
        spans.append((int(low), int(high or low)))
    return spans


def _protocols(name: str) -> tuple[str, ...]:
    """Tailscale's protocol words as tcp and udp; others (icmp) reach no port."""
    name = name.lower()
    if name in {"", "*"}:
        return ("tcp", "udp")
    return {"tcp": ("tcp",), "6": ("tcp",), "udp": ("udp",), "17": ("udp",)}.get(name, ())


def _covers(target: str, address: ipaddress.IPv4Address, hosts: dict[str, Any]) -> bool | None:
    """Whether a rule's destination reaches this server; None when Mu3Lab cannot tell (tags, groups)."""
    target = str(hosts.get(target, target))
    if target == "*" or target == "autogroup:member":
        return True
    try:
        return address in ipaddress.ip_network(target, strict=False)
    except ValueError:
        pass
    if target.startswith(("tag:", "group:", "autogroup:")) or "@" in target:
        return None
    return False


def _rules(policy: dict[str, Any]) -> list[tuple[str, list[tuple[str, str]]]]:
    """Rules that reach shared users: (destination, [(protocol, ports)]), from grants and legacy acls."""
    found: list[tuple[str, list[tuple[str, str]]]] = []
    for grant in policy.get("grants") or []:
        if not isinstance(grant, dict) or not _EVERYONE & set(grant.get("src") or []):
            continue
        reach = []
        for item in grant.get("ip") or []:
            proto, _, ports = str(item).rpartition(":") if ":" in str(item) else ("", "", str(item))
            reach.append((proto, ports))
        for target in grant.get("dst") or []:
            found.append((str(target), reach))
    for acl in policy.get("acls") or []:
        if not isinstance(acl, dict) or acl.get("action", "accept") != "accept":
            continue
        if not _EVERYONE & set(acl.get("src") or acl.get("users") or []):
            continue
        for item in acl.get("dst") or acl.get("ports") or []:
            target, _, ports = str(item).rpartition(":")
            found.append((target, [(str(acl.get("proto") or ""), ports)]))
    return found


def evaluate(policy: dict[str, Any], address: str, needed: list[str]) -> dict[str, Any]:
    """Whether shared users reach this server on exactly ``needed`` (``tcp:443``...) and nothing more.

    ``limited``: they reach what they need and no more. ``open``: a rule lets them reach other
    ports too (the default "everyone reaches everything" rule does). ``missing``: some needed
    port is not reached. ``unknown``: a rule names tags or groups Mu3Lab cannot resolve.
    """
    server = ipaddress.IPv4Address(address)
    wanted = {(item.split(":")[0], int(item.split(":")[1])) for item in needed}
    named = policy.get("hosts")
    hosts: dict[str, Any] = named if isinstance(named, dict) else {}
    reached: set[tuple[str, int]] = set()
    extra = unsure = False
    for target, reach in _rules(policy):
        covers = _covers(target, server, hosts)
        if covers is False:
            continue
        for proto, ports in reach:
            spans = _port_spans(ports)
            protocols = _protocols(proto)
            if spans is None:
                unsure = True
                continue
            for name in protocols:
                for low, high in spans:
                    inside = {(name, port) for name_, port in wanted if name_ == name and low <= port <= high}
                    if high - low + 1 > len(inside):
                        if covers:
                            extra = True
                        else:
                            unsure = True
                    if covers:
                        reached |= inside
        if covers is None:
            unsure = True
    missing = sorted(f"{name}:{port}" for name, port in wanted - reached)
    if extra:
        state = "open"
    elif missing and not unsure:
        state = "missing"
    elif unsure:
        state = "unknown"
    else:
        state = "limited"
    return {"state": state, "missing": missing}


def suggested_rule(address: str, needed: list[str]) -> str:
    return json.dumps({"src": ["autogroup:shared"], "dst": [address], "ip": needed})


def policy_check(needed: list[str]) -> dict[str, Any]:
    """Read the tailnet's access rules and say whether shared users reach only ``needed`` on this server."""
    from ctl.service_state import tailnet_ip

    address = tailnet_ip()
    if not address:
        raise TailscaleError("This server's tailnet address could not be read.")
    response = _request("GET", "/tailnet/-/acl")
    try:
        policy = response.json()
    except ValueError:
        raise TailscaleError("Tailscale's access rules could not be read as JSON.") from None
    if not isinstance(policy, dict):
        raise TailscaleError("Tailscale's access rules could not be read.")
    return {**evaluate(policy, address, needed), "address": address, "rule": suggested_rule(address, needed)}
