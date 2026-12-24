"""The stand-in machine's own page (docs/multi-machine-plan.md, 16.7): serve Mu3Lab while the home is off.

The agent answers it at ``http://<this machine's tailnet address>:7731/stand-in``, with no sign-in (the
home's sign-in is what is missing) but behind the takeover passphrase, and only for addresses on the
tailnet. It offers the button only when this machine holds a copy and a passphrase hash, and the home
has said nothing to this agent for the chosen time; when the home still answers on the network, the
button needs a second confirmation. With automatic standing in on, the page is only the fallback.
Standard library only, like the agent.
"""

from __future__ import annotations

import html
import ipaddress
import json
import socket
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

TRIES = 5  # wrong passphrases before a pause
PAUSE_SECONDS = 15 * 60
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def on_tailnet(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in _TAILNET)


def answers(host: str, port: int, seconds: float = 2.0) -> bool:
    """Whether something accepts a connection there (the home, still on the network)."""
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=seconds):
            return True
    except OSError:
        return False


def power_status(dns_name: str, seconds: float = 5.0) -> dict[str, Any]:
    """What the wake page or the dashboard at that name says about Mu3Lab being on or off; {} when neither answers."""
    from ctl.machines.home_address import dashboard_url

    try:
        with urllib.request.urlopen(f"{dashboard_url(dns_name)}/api/v1/power", timeout=seconds) as answer:
            said = json.loads(answer.read(4096))
    except (OSError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}


def turned_off(dns_name: str) -> bool:
    """Whether the home's wake page answers and says Mu3Lab was turned off there and may be served elsewhere."""
    said = power_status(dns_name)
    return (said.get("state"), said.get("wake"), said.get("replaceable")) == ("off", True, True)


@dataclass
class Guard:
    """Wrong passphrases: after ``TRIES`` the page waits ``PAUSE_SECONDS`` (kept in memory)."""

    failures: int = 0
    paused_until: float = 0.0
    clock: Any = field(default=time.monotonic)

    def paused(self) -> int:
        """Seconds left of the pause; 0 when the passphrase may be tried."""
        return max(0, int(self.paused_until - self.clock()))

    def failed(self) -> None:
        self.failures += 1
        if self.failures >= TRIES:
            self.failures, self.paused_until = 0, self.clock() + PAUSE_SECONDS

    def succeeded(self) -> None:
        self.failures = 0


def offer(facts: dict[str, Any], silent_seconds: float, has_hash: bool, busy: str) -> str:
    """Why the button isn't offered, as a sentence; "" when it is. Pure."""
    if busy:
        return busy
    if not facts or not has_hash:
        return "This machine isn't set up to stand in for the home machine."
    wait = int(facts.get("silent_minutes") or 30) * 60
    if silent_seconds < wait:
        left = max(1, int((wait - silent_seconds + 59) // 60))
        name = facts.get("home_name") or "The home machine"
        then = "this machine takes over by itself" if facts.get("automatic") else "this page offers to stand in"
        return f"{name} was heard from recently. If it stays silent, {then} in {left} minute{'s' if left != 1 else ''}."
    return ""


def _when(epoch: float | None) -> str:
    if epoch is None:
        return "an unknown time"
    return datetime.fromtimestamp(epoch, UTC).astimezone().strftime("%a %d %b, %H:%M")


_STYLE = """
body{margin:0;font:16px/1.5 system-ui,sans-serif;background:#0e0f13;color:#e8e9ee;display:grid;place-items:center;min-height:100vh}
main{max-width:30rem;padding:2rem;border-radius:14px;background:#17181d;border:1px solid #2a2c33}
h1{font-size:1.35rem;margin:0 0 .75rem}p{color:#b7b9c2}.warn{color:#f0c36b}.bad{color:#ff8a8a}a{color:#e58fb0}
input[type=password]{width:100%;box-sizing:border-box;padding:.6rem;border-radius:8px;border:1px solid #3a3d46;background:#0e0f13;color:inherit;font:inherit}
label{display:block;margin:.75rem 0}button{margin-top:.5rem;padding:.6rem 1.1rem;border:0;border-radius:8px;background:#c4547e;color:#fff;font:inherit;cursor:pointer}
"""


def page(
    facts: dict[str, Any],
    *,
    reason: str,
    copy_at: float | None,
    home_on_network: bool,
    message: str = "",
    paused: int = 0,
) -> str:
    """The page as HTML: why it can't stand in, or the form."""
    name = html.escape(str(facts.get("home_name") or "the home machine"))
    parts = [f"<h1>Serve Mu3Lab here while {name} is off</h1>"]
    if message:
        parts.append(f'<p class="bad">{html.escape(message)}</p>')
    if reason:
        parts.append(f"<p>{html.escape(reason)}</p>")
    elif paused:
        parts.append(f'<p class="bad">Too many wrong passphrases. Try again in {max(1, paused // 60)} minutes.</p>')
    else:
        parts.append(
            f"<p>This machine starts sign-in, the vault and the dashboard from its copy from {_when(copy_at)}. "
            "Changes made after that aren't in it: vault saves, new people, password changes, settings and board "
            "changes, and apps installed or moved since. App data (photos, files) isn't affected.</p>"
            f"<p>When {name} is back, what changes here goes back to it.</p>"
        )
        confirm = ""
        if home_on_network:
            parts.append(
                f'<p class="warn">{name} is on but not answering properly. Fix or restart it instead if you can: '
                "two machines serving Mu3Lab at once would split its sign-in and settings.</p>"
            )
            confirm = (
                '<label><input type="checkbox" name="confirm" value="yes" required> '
                f"I understand: serve here anyway, and {name} steps down when it is fixed.</label>"
            )
        parts.append(
            '<form method="post" action="/stand-in">'
            '<label>Takeover passphrase <input type="password" name="passphrase" autocomplete="current-password" '
            "required autofocus></label>"
            f"{confirm}<button>Serve Mu3Lab here</button></form>"
        )
    return _document("".join(parts))


def progress_page(address: str) -> str:
    """While standing in starts: follows ``/stand-in/status``, then opens the dashboard."""
    # The dashboard opens only when this start is done. ``taking_over`` false without that means the program
    # ended; asked twice, since it may have ended just before it wrote its last word. No answer at all can be
    # a finished start this page slept through (the agent stops then), so it offers the address.
    script = (
        "let go=" + json.dumps(address) + ",ended=0,silent=0;const el=id=>document.getElementById(id);"
        "const show=(id,text)=>el(id).textContent=text||'';"
        "function stop(why){show('t','Mu3Lab didn’t start here');show('e',why||'It stopped.');"
        "show('n','Turn the home machine on again. Once it has sent a new copy, this can be tried again.')}"
        "async function tick(){try{const r=await fetch('/stand-in/status',{cache:'no-store'});const s=await r.json();"
        "silent=0;el('a').hidden=true;show('d',s.detail);if(s.address)go=s.address;"
        "if(s.action==='start'&&s.state==='done'){if(go)location.href=go;return}"
        "if(s.action==='abort'&&s.state==='done'){stop(s.cause);return}"
        "ended=s.taking_over?0:ended+1;if(ended>1){stop(s.error||s.cause);return}"
        "show('e',s.error||s.cause)"
        "}catch(e){if(++silent>4&&go){el('a').href=go;el('a').hidden=false}}setTimeout(tick,3000)}tick();"
    )
    body = (
        '<h1 id="t">Starting Mu3Lab here…</h1>'
        '<p id="n">This takes a few minutes. The dashboard opens by itself: wait for it here.</p>'
        '<p id="d"></p><p class="bad" id="e"></p><p><a id="a" hidden>No answer for a while. Open Mu3Lab</a></p>'
        f"<script>{script}</script>"
    )
    return _document(body)


def _document(body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Mu3Lab: stand in</title><style>{_STYLE}</style></head><body><main>{body}</main></body></html>"
    )
