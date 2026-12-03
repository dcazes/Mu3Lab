"""The page someone sees when an app on another machine doesn't answer (docs/multi-machine-plan.md, 12.3).

Caddy's ``handle_errors`` asks for it (``ctl/engine/routes.py``). It names the app and the machine, and
its one button opens the dashboard's wake page. It holds no household data and takes no address on
trust: ``return`` is rebuilt from an https address on Mu3Lab's own name or left out.
"""

from __future__ import annotations

import html
from urllib.parse import urlencode, urlsplit

from ctl import power_wake
from ctl.engine.routes import DASHBOARD_PORT

# The wake page's own look (same variables, same card), without its script.
STYLE = power_wake.PAGE.split('<style nonce="{nonce}">', 1)[1].split("</style>", 1)[0] + (
    "a.button { display: block; margin-top: 22px; height: 40px; line-height: 40px; border-radius: 8px;"
    " text-align: center; text-decoration: none; background: var(--accent); color: var(--on-accent); font-weight: 500; }"
    "a.button:hover { background: var(--accent-hover); }"
)
POLICY = "default-src 'none'; style-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
UNAVAILABLE = "This app isn't available right now."


def safe_return(raw: str, host: str) -> str:
    """``raw`` rebuilt as an https address on ``host`` (any port), or "" for anything else."""
    if not host or not raw or any(ord(char) < 33 or char in "\\" for char in raw):
        return ""
    try:
        parts = urlsplit(raw)
        parts.port  # noqa: B018 - raises for a port that isn't a number
    except ValueError:
        return ""
    if parts.scheme != "https" or (parts.hostname or "").lower() != host.lower() or "@" in parts.netloc:
        return ""
    if parts.path and not parts.path.startswith("/"):
        return ""
    return f"https://{parts.netloc.lower()}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def wake_link(host: str, machine_id: str, app_id: str, original: str) -> str:
    """The dashboard's page for waking the machine, which sends the person back to ``original`` when done."""
    if not host:
        return ""
    query = {"app": app_id, **({"return": back} if (back := safe_return(original, host)) else {})}
    return f"https://{host}:{DASHBOARD_PORT}/asleep/{machine_id}?{urlencode(query)}"


def render(nonce: str, title: str, text: str, link: str = "") -> str:
    button = f'<a class="button" href="{html.escape(link, quote=True)}">Open Mu3Lab to wake it</a>' if link else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        f"<title>{html.escape(title)}</title>"
        f'<style nonce="{nonce}">{STYLE}</style></head><body><main>'
        '<div class="mark"><span class="dot"></span>Mu3Lab</div>'
        f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p>{button}</main></body></html>"
    )
