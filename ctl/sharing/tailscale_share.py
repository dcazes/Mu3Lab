"""This server's Tailscale share links for outside people, through a limited Tailscale OAuth client.

Someone outside the household reaches this server, and nothing else on the tailnet, through a
Tailscale share of this one machine (``ctl.sharing.outside_sharing``). Tailscale's API cannot create a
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
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import httpx

from ctl.host.runtime import RuntimePaths
from ctl.store.secrets import SecretStore

API = "https://api.tailscale.com/api/v2"
SCOPE, NAME = "tailscale", "oauth-client"
SCOPES = ("device_invites", "policy_file:read", "devices:core:read", "devices:posture_attributes:read")
# The same scopes as Tailscale's trust credentials page names them.
SCOPE_LABELS = (
    "Device Invites: Write",
    "Policy File: Read",
    "Devices, Core: Read",
    "Devices, Posture Attributes: Read",
)
CLIENTS_PAGE = "https://login.tailscale.com/admin/settings/trust-credentials"
RENAME_LABEL = "Devices, Core: Write"  # to rename machines when the home machine moves
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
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


def _refused(response: httpx.Response) -> str:
    """Why Tailscale refused the credential, in its own words too. Never repeats the secret."""
    try:
        said = str(response.json().get("message") or "").strip()
    except (ValueError, AttributeError):
        said = ""
    said = f" (Tailscale said: {said[:120]})" if said else ""
    return (
        "Tailscale didn't accept this credential. Check you copied the whole client secret from the "
        "Credential created page; if it's lost or the credential was deleted, make a new one." + said
    )


def _direct(client_secret: str) -> bool:
    """A trust credential secret used as the API key itself (Tailscale's current form, tskey-api-...).

    Older OAuth clients (tskey-client-...) are exchanged for an hour-long token instead.
    """
    return not client_secret.startswith("tskey-client-")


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
        raise TailscaleError(_refused(response))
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


def _access_token(paths: RuntimePaths | None = None) -> str:
    creds = _credentials(paths)
    if not creds:
        raise TailscaleError("Connect Tailscale first, in Settings, People, Sharing outside the household.")
    if _direct(creds["client_secret"]):
        return creds["client_secret"]
    with _token_lock:
        if _token.get("client_id") != creds["client_id"] or _token.get("until", 0) <= time.time():
            _token.clear()
            _token.update(_fetch_token(creds["client_id"], creds["client_secret"]))
        return str(_token["token"])


def _request(
    method: str,
    path: str,
    *,
    token: str = "",
    accept: str = "application/json",
    body: dict[str, Any] | None = None,
    needs: tuple[str, ...] = SCOPE_LABELS,
) -> httpx.Response:
    try:
        response = httpx.request(
            method,
            f"{API}{path}",
            headers={"Authorization": f"Bearer {token or _access_token()}", "Accept": accept},
            json=body,
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise TailscaleError(f"Tailscale could not be reached: {type(exc).__name__}.") from None
    if response.status_code == 401:
        raise TailscaleError(_refused(response))
    if response.status_code == 403:
        raise TailscaleError(
            "Tailscale refused: the credential is missing a permission. It needs " + "; ".join(needs) + "."
        )
    if response.status_code >= 400 and response.status_code != 404:
        raise TailscaleError(f"Tailscale answered {response.status_code}.")
    return response


def _full_power(key: str) -> bool:
    """Whether a key can list the tailnet's keys: a personal access key can, a limited credential cannot."""
    try:
        response = httpx.get(f"{API}/tailnet/-/keys", headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        raise TailscaleError(f"Tailscale could not be reached: {type(exc).__name__}.") from None
    if response.status_code == 401:
        raise TailscaleError(_refused(response))
    return response.status_code == 200


def _node() -> str:
    from ctl.engine.service_state import tailnet_node_id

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


def devices_by_person() -> dict[str, int]:
    """How many devices each Tailscale login has on the tailnet, by email (lowercase).

    For the People page, so an administrator sees a new member's devices arrive. Shared-in
    devices (outside people) are not the tailnet's own and are left out.
    """
    response = _request("GET", "/tailnet/-/devices")
    body = response.json() if response.status_code == 200 else {}
    found: dict[str, int] = {}
    for device in body.get("devices") or [] if isinstance(body, dict) else []:
        if not isinstance(device, dict) or device.get("isExternal"):
            continue
        login = str(device.get("user") or "").strip().lower()
        if login:
            found[login] = found.get(login, 0) + 1
    return found


def _share(invite: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(invite.get("id") or ""),
        "url": str(invite.get("inviteUrl") or ""),
        "accepted_by": str((invite.get("acceptedBy") or {}).get("loginName") or "") if invite.get("accepted") else "",
        "created": str(invite.get("created") or ""),
    }


def save(client_id: str, client_secret: str, paths: RuntimePaths | None = None) -> None:
    """Keep the trust credential once it has proved it reads this server's share links, and no more.

    Tailscale's Trust credentials page now gives a secret that is itself a scoped API key
    (tskey-api-<client ID>-...); older OAuth clients gave tskey-client-... for the token exchange.
    A personal API access token looks the same as the first, but carries its owner's full power,
    so it is refused: it can list the tailnet's keys, which a limited credential cannot.
    """
    # Whitespace anywhere is a copying slip: neither ever contains any.
    client_id, client_secret = "".join(client_id.split()), "".join(client_secret.split())
    if not client_secret:
        raise TailscaleError("Paste the client secret from Tailscale's Credential created page.")
    if not client_id:
        # The secret names its own client: tskey-api-<client ID>-...
        parts = client_secret.split("-")
        client_id = parts[2] if len(parts) > 3 else ""
    if not client_id or client_id not in client_secret:
        raise TailscaleError("The client ID and secret come from different credentials. Paste both from the same one.")
    if _direct(client_secret):
        token: dict[str, Any] = {"token": client_secret, "until": float("inf"), "client_id": client_id}
        if _full_power(client_secret):
            raise TailscaleError(
                "That is a personal API access key with your full power over the tailnet, not a limited "
                "credential. Make one under Settings, Trust credentials instead, and delete this key under "
                "Settings, Keys."
            )
    else:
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


def can_rename_devices(paths: RuntimePaths | None = None) -> bool:
    """Whether the saved credential is known to rename devices (``allow_rename`` proved it once).

    Tailscale can't be asked which permissions a credential holds, so anything not proved is "no"
    and renaming falls back to steps the administrator does by hand.
    """
    return may_rename(_credentials(paths))


def may_rename(saved: Any) -> bool:
    """Whether a saved credential has proved it may rename devices.

    Not the older ``rename`` mark: it was set although Tailscale had refused (a 404, see ``rename_device``).
    """
    return isinstance(saved, dict) and saved.get("renames") is True


def rename_device(node_id: str, name: str, paths: RuntimePaths | None = None) -> None:
    """Give a device (by its Tailscale ID) a new machine name; its private address changes with it.

    ``paths`` is where the credential is, when that isn't this machine's own state (a stand-in's copy).
    """
    if not re.fullmatch(r"[A-Za-z0-9]+", node_id) or not _LABEL.fullmatch(name):
        raise TailscaleError("That isn't a name Tailscale accepts for a machine.")
    token = _access_token(paths) if paths else ""
    response = _request("POST", f"/device/{node_id}/name", token=token, body={"name": name}, needs=(RENAME_LABEL,))
    if response.status_code == 404:
        # What Tailscale answers, rather than 403, when the credential may not see the device.
        raise TailscaleError(f"the saved Tailscale key may not rename machines. It needs {RENAME_LABEL}.")


def allow_rename(node_id: str, name: str, paths: RuntimePaths | None = None) -> None:
    """Prove the saved credential may rename devices, by giving this server the name it already has, and remember it."""
    rename_device(node_id, name)
    creds = _credentials(paths)
    SecretStore(paths or RuntimePaths()).put(SCOPE, NAME, {**creds, "renames": True})


def machine_page() -> str:
    """This server's page in Tailscale's admin console, where Share makes a link."""
    from ctl.engine.service_state import tailnet_ip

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
    from ctl.engine.service_state import tailnet_ip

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
