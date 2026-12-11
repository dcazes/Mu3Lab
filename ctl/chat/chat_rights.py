"""Who may make changes through chat, per shared app.

Administrators always may. Everyone else's chat looks things up only, unless an administrator lets
them make changes in a particular app (Settings > People). The rule is kept in ContextForge, not in
the chat apps: each shared app has a "look up" virtual server with only its read tools, open to the
household, and its full server is kept to a team of the people who may change things
(``ctl.chat.contextforge_ops.sync_access``). A private app (one account per person) is the person's
own data, so their chat may change it as they could themselves.
"""

from __future__ import annotations

from collections.abc import Iterable

from ctl.catalog.registry import load as load_registry
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import cached
from ctl.status import signals
from ctl.store import records
from ctl.store.control_state import ControlState

SCOPE = "chat-changes"


def shared_apps(paths: RuntimePaths | None = None) -> list[tuple[str, str]]:
    """Installed apps whose household assistant acts on shared data: (id, name), in catalog order."""
    state = ControlState.runtime(paths or RuntimePaths())
    connectors = load_connectors(load_registry())
    private = {connector.service_id for connector in connectors if connector.per_person}
    shared = {connector.service_id for connector in connectors if not connector.per_person} - private
    found = []
    for app in cached().apps:
        assistant = app.manifest.chat.assistant
        if not assistant or assistant.audience != "household" or app.id not in shared:
            continue
        installation = state.app_installation(app.id) if state else None
        if installation and installation.get("state") != "not_installed":
            found.append((app.id, app.manifest.name))
    return found


def apps_for(uid: str, paths: RuntimePaths | None = None) -> set[str]:
    """The shared apps whose data this person's chat may change (besides administrators' rights)."""
    return {str(app) for app in records.get(SCOPE, uid, paths or RuntimePaths()).get("apps", [])}


def set_apps(uid: str, apps: Iterable[str], paths: RuntimePaths | None = None) -> set[str]:
    paths = paths or RuntimePaths()
    chosen = sorted(set(apps))
    if chosen:
        records.put(SCOPE, uid, {"apps": chosen}, paths)
    else:
        records.delete(SCOPE, uid, paths)
    # Chat and ContextForge follow at the worker's next upkeep, as for any household change.
    signals.household_changed(paths)
    return set(chosen)


def everyone(paths: RuntimePaths | None = None) -> dict[str, set[str]]:
    paths = paths or RuntimePaths()
    return {uid: apps_for(uid, paths) for uid in records.names(SCOPE, paths)}


def may_change(uid: str, app_id: str, *, operator: bool, paths: RuntimePaths | None = None) -> bool:
    return operator or app_id in apps_for(uid, paths)
