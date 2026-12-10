"""Apps follow the home's address when it changes (docs/multi-machine-plan.md, 16.8).

Without permission to rename machines in Tailscale, a new home (a Move home, or a machine standing
in) serves at its own name, and apps whose settings name the address (their sign-in, their own links)
must be rendered for it; moving home back renders them for the old one again. Sign-in itself follows
by the dashboard's start-up sync (its blueprints name the address).

``due`` compares the address the apps were last rendered for (``records`` ``machines/rendered-address``)
with this home's; the machine upkeep queues a ``readdress`` job when they differ. The first look only
records the address: nothing was rendered for another one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from ctl.host.runtime import RuntimePaths
from ctl.store import records

Log = Callable[[str], None]
RENDERED = ("machines", "rendered-address")


def _current() -> str:
    from ctl.engine.service_state import tailnet_dns_name

    try:
        return tailnet_dns_name().rstrip(".")
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def due(paths: RuntimePaths = RuntimePaths(), *, current: Callable[[], str] = _current) -> bool:
    """Whether the apps were rendered for another address than the one this home serves at now."""
    name = current()
    if not name:
        return False
    saved = str(records.get(*RENDERED, paths).get("address") or "")
    if not saved:
        records.put(*RENDERED, {"address": name}, paths)
        return False
    return saved != name


def _fingerprint(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")) if folder.is_dir() else []:
        if path.is_file():
            digest.update(str(path.relative_to(folder)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def run(
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    render: Callable[..., object] | None = None,
    start: Callable[..., tuple[bool, str]] | None = None,
    current: Callable[[], str] = _current,
) -> list[str]:
    """Render every installed app on a machine that is on for this address; restart those that changed.

    The core was rendered by the move itself. Returns the ids restarted. Apps on a machine that is
    off are rendered when it is back (the next look finds the address still different only if
    nothing here ran; an app's own start renders it anyway).
    """
    from ctl.catalog.registry import ROOT, load
    from ctl.engine import machine_layout
    from ctl.engine import project as project_module
    from ctl.lifecycle import app_control

    render = render or project_module.render
    start = start or app_control.start
    name = current()
    if not name:
        return []
    found = load()
    layout = machine_layout.gather(paths)
    facts = project_module.Facts(name, paths, found.catalog)
    restarted: list[str] = []
    for app_id in sorted(layout.installed):
        app = found.catalog.get(app_id)
        if app.manifest.home_only or layout.where(app_id).state != "on":
            continue
        folder = paths.projects / app_id
        before = _fingerprint(folder)
        render(app, facts, copy_files=False)
        if _fingerprint(folder) == before:
            continue
        log(f"{app.manifest.name} now opens at https://{name}; restarting it.")
        healthy, why = start(found.get(app_id), ROOT, log)
        if not healthy:
            log(f"{app.manifest.name} didn't come back healthy: {why}")
        restarted.append(app_id)
    records.put(*RENDERED, {"address": name}, paths)
    return restarted
