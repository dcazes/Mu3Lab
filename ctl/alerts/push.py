"""Send alerts to people's phones and computers with Web Push (RFC 8030, 8291, 8292).

Each browser that turned notifications on gave Mu3Lab its push address and keys. A message is
encrypted for that one browser and handed to its maker's push service (Apple, Google, Mozilla),
which only forwards it: it cannot read it. This server signs each request with its own key pair
(VAPID), made on first use and kept in Mu3Lab's encrypted secret store.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from ctl.alerts import store
from ctl.host.runtime import RuntimePaths
from ctl.household import people
from ctl.store import records
from ctl.store.secrets import SecretStore

try:  # Installed by ./install.sh; until it has run, phone notifications report themselves as unavailable.
    from py_vapid import Vapid02
    from pywebpush import WebPushException, webpush
except ImportError:  # pragma: no cover - depends on the install
    webpush = None

log = logging.getLogger(__name__)
SCOPE, NAME = "alerts", "vapid"
TIMEOUT = 10
# How long a push service keeps trying to reach a phone that is off.
TTL = 24 * 3600
# A push address that failed this often in a row (the browser forgot it) is dropped.
MAX_FAILURES = 5
GONE = {404, 410}
# The browsers' own push services. Mu3Lab sends only to these, so a push address can never point
# the server at something else (an app on this machine, say).
PUSH_SERVICES = (
    "fcm.googleapis.com",
    "android.googleapis.com",
    "updates.push.services.mozilla.com",
    "web.push.apple.com",
    "notify.windows.com",
)


def known_service(endpoint: str) -> bool:
    """Whether ``endpoint`` is an https address at one of the browsers' push services."""
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    return (
        parts.scheme == "https"
        and parts.port in (None, 443)
        and not parts.username
        and any(host == service or host.endswith("." + service) for service in PUSH_SERVICES)
    )


def available() -> bool:
    return webpush is not None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _private_pem(paths: RuntimePaths) -> str:
    secrets = SecretStore(paths)
    saved = secrets.get(SCOPE, NAME)
    if isinstance(saved, dict) and saved.get("private_pem"):
        return str(saved["private_pem"])
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    secrets.put(SCOPE, NAME, {"private_pem": pem})
    return pem


def public_key(paths: RuntimePaths | None = None) -> str:
    """The server's push key as browsers want it (uncompressed P-256 point, base64url)."""
    pem = _private_pem(paths or RuntimePaths())
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    point = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64(point)


def _contact(paths: RuntimePaths) -> str:
    """Who push services may contact about these messages: this server's private dashboard address."""
    host = str(records.get("status", "network", paths).get("dns_name") or "").strip(".")
    return f"https://{host}" if host else "https://mu3lab.invalid"


def recipients(audience: str, kind: str, paths: RuntimePaths | None = None) -> set[str]:
    """Whose devices hear of an alert: its audience, less anyone who muted its kind."""
    paths = paths or RuntimePaths()
    if audience == store.ADMINS:
        try:
            subjects = people.operator_subjects()
        except people.PeopleError as exc:
            log.warning(f"Mu3Lab could not tell who the administrators are, so no phone was told: {exc}")
            return set()
    elif audience.startswith("person:"):
        subjects = {audience.removeprefix("person:")}
    else:
        return set()
    return {subject for subject in subjects if kind not in store.muted(subject, paths)}


Sender = Callable[..., Any]


def send(
    subjects: Iterable[str], payload: dict[str, Any], paths: RuntimePaths | None = None, *, sender: Sender | None = None
) -> int:
    """Push ``payload`` to every device of these people; returns how many took it."""
    paths = paths or RuntimePaths()
    sender = sender or webpush
    if sender is None:
        return 0
    targets = store.devices(subjects, paths)
    if not targets:
        return 0
    vapid = Vapid02.from_pem(_private_pem(paths).encode())
    claims = {"sub": _contact(paths)}
    data = json.dumps(payload)
    delivered = 0
    for device in targets:
        if not known_service(device["endpoint"]):
            store.unsubscribe(device["endpoint"], paths=paths)
            continue
        info = {"endpoint": device["endpoint"], "keys": {"p256dh": device["p256dh"], "auth": device["auth"]}}
        try:
            sender(
                subscription_info=info,
                data=data,
                vapid_private_key=vapid,
                vapid_claims=dict(claims),
                ttl=TTL,
                timeout=TIMEOUT,
            )
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", 0)
            if status in GONE or device["failures"] + 1 >= MAX_FAILURES:
                store.unsubscribe(device["endpoint"], paths=paths)
            else:
                store.record_delivery(device["endpoint"], False, paths)
            log.info(f"A push service refused a notification ({status or 'no answer'}).")
            continue
        except Exception as exc:  # the push service is unreachable: try again next alert
            store.record_delivery(device["endpoint"], False, paths)
            log.info(f"A notification could not be sent: {type(exc).__name__}")
            continue
        store.record_delivery(device["endpoint"], True, paths)
        delivered += 1
    return delivered


def deliver(alerts: Iterable[store.Alert], paths: RuntimePaths | None = None, *, sender: Sender | None = None) -> None:
    """Tell the right devices about alerts that just opened."""
    paths = paths or RuntimePaths()
    for alert in alerts:
        subjects = recipients(alert.audience, alert.category, paths)
        payload = {"title": alert.title, "body": alert.body, "url": alert.link or "/", "tag": alert.key}
        if subjects and send(subjects, payload, paths, sender=sender):
            store.mark_pushed(alert.key, paths)
