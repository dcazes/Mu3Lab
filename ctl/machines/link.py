"""machine-link on the home machine: the control port new computers join through
(docs/multi-machine-plan.md, 8.5; Phase 3 builds the app links on top of this).

One Caddy container (``platform/machine-link``, Docker project ``mu3lab-link``) listens on the home
machine's tailnet address, port 7732. It forwards a single request, ``POST /api/v1/machines/join``,
to the dashboard's API with the key the API trusts from the ingress, and answers 404 to everything
else. The join code is what lets a computer in.

The port is open only while it is needed: while a join code is open (or was just used, so the
answer to that computer isn't cut off) and while any computer has finished joining. ``refresh`` makes
it so; ``join.create`` and ``join.cancel`` call it, and so does the worker's upkeep loop, which is
what closes it after a code expires.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import LINK_CONTROL_PORT, registry
from ctl.store import env_secrets
from ctl.store.control_state import ControlState

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "platform" / "machine-link"
PROJECT = "mu3lab-link"
API = "127.0.0.1:8787"
JOIN_PATH = "/api/v1/machines/join"
# A code used this recently keeps the port open, so the answer to that computer gets through.
LINGER = timedelta(minutes=2)
Log = Callable[[str], None]


class LinkError(RuntimeError):
    """The link couldn't be started or stopped; the message is safe to show."""


def project_dir(paths: RuntimePaths = RuntimePaths()) -> Path:
    return paths.projects / PROJECT


def caddyfile_path(paths: RuntimePaths = RuntimePaths()) -> Path:
    return project_dir(paths) / "Caddyfile"


def render(tailnet_ip: str) -> str:
    """The control port's Caddyfile: the join request goes to the API, everything else is 404.

    The key goes in from Caddy's environment (``MU3LAB_INGRESS_TOKEN``), never into this text, so
    the file holds nothing private. Client-supplied identity and key headers are dropped first, and
    the source address is the connection's own, which the API's rate limit reads.
    """
    return f"""# Written by Mu3Lab (ctl/machines/link.py); changes are replaced.
{{
	auto_https off
	admin off
}}

http://{tailnet_ip}:{LINK_CONTROL_PORT} {{
	bind {tailnet_ip}
	@join {{
		method POST
		path {JOIN_PATH}
	}}
	handle @join {{
		request_body {{
			max_size 64KB
		}}
		route {{
			request_header -X-Authentik-*
			request_header -X-Mu3Lab-Proxy-Token
			reverse_proxy {API} {{
				header_up X-Mu3Lab-Proxy-Token {{env.MU3LAB_INGRESS_TOKEN}}
				header_up X-Forwarded-For {{http.request.remote.host}}
			}}
		}}
	}}
	handle {{
		respond 404
	}}
}}
"""


def _env(caddyfile: Path) -> dict[str, str]:
    token = env_secrets.platform_values().get("MU3LAB_INGRESS_TOKEN", "")
    if not token:
        raise LinkError("Mu3Lab's private key for its own front door is missing.")
    return {"MU3LAB_LINK_CADDYFILE": str(caddyfile), "MU3LAB_INGRESS_TOKEN": token}


def wanted(paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> bool:
    """Whether the control port should be open: a code is open or was just used, or a computer has joined.

    A computer still ``joining`` doesn't count: it already has its answer, and a new join brings a
    new code, which opens the port again.
    """
    state = ControlState.runtime(paths)
    if state is None:
        return False
    moment = now or datetime.now(UTC)
    stamp = moment.isoformat(timespec="seconds")
    since = (moment - LINGER).isoformat(timespec="seconds")
    if state.open_joins(stamp) or state.joins_used_since(since):
        return True
    return any(row["role"] != "home" and row["state"] != "joining" for row in state.machines())


def is_open(paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether Mu3Lab has opened the port (its Caddyfile exists); ``stop`` removes the file."""
    return caddyfile_path(paths).is_file()


def apply(log: Log, paths: RuntimePaths = RuntimePaths()) -> None:
    """Write the Caddyfile for home's current tailnet address and start (or restart) the link."""
    try:
        ip = registry.home(paths).tailnet_ip
    except LookupError as exc:
        raise LinkError("Mu3Lab isn't set up on this computer yet.") from exc
    if not ip:
        raise LinkError("This computer doesn't know its private network address yet.")
    target = caddyfile_path(paths)
    text = render(ip)
    changed = not target.is_file() or target.read_text(encoding="utf-8") != text
    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(0o644)  # read by Caddy inside the container; holds no secrets
    os.replace(temporary, target)
    code, output = actions.compose_up(SOURCE, log, timeout=300, env=_env(target), recreate=changed)
    if code != 0:
        raise LinkError(f"The joining port couldn't be opened: {output.strip()[-200:]}")


def stop(log: Log, paths: RuntimePaths = RuntimePaths()) -> None:
    """Stop the link and remove its Caddyfile. Safe to run when it is already stopped."""
    target = caddyfile_path(paths)
    try:
        env = _env(target)
    except LinkError:
        env = {"MU3LAB_LINK_CADDYFILE": str(target), "MU3LAB_INGRESS_TOKEN": "unused"}
    code, output = actions.compose_down(SOURCE, log, env=env)
    if code != 0:
        raise LinkError(f"The joining port couldn't be closed: {output.strip()[-200:]}")
    target.unlink(missing_ok=True)


def refresh(log: Log = lambda _line: None, paths: RuntimePaths = RuntimePaths()) -> str:
    """Open, update or close the port as needed; returns "opened", "closed" or "unchanged"."""
    if wanted(paths):
        try:
            current = target_is_current(paths)
        except LookupError:
            current = False
        if is_open(paths) and current:
            return "unchanged"
        apply(log, paths)
        return "opened"
    if is_open(paths):
        stop(log, paths)
        return "closed"
    return "unchanged"


def target_is_current(paths: RuntimePaths = RuntimePaths()) -> bool:
    """Whether the Caddyfile on disk matches home's current tailnet address."""
    ip = registry.home(paths).tailnet_ip
    try:
        return bool(ip) and caddyfile_path(paths).read_text(encoding="utf-8") == render(ip)
    except OSError:
        return False
