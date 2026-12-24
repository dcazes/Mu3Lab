"""Which machines Mu3Lab has, and which machine each app and Docker project runs on.

The ``machines`` and ``app_machines`` tables are tiny, so every question re-reads them (one SQLite
query) rather than keep a cache that could miss a change made by the other process: the API and the
worker both place apps and change machine states.
"""

from __future__ import annotations

import json
import re
import socket
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.machines import CONTEXT_PREFIX, HOME_CONTEXT
from ctl.manifest.catalog import CatalogError, cached
from ctl.store import records
from ctl.store.control_state import ControlState

GPU_KINDS = ("cpu", "nvidia", "amd")
WAKE_ON_LAN = ("supported", "enabled", "none")
# Docker context names and URLs carry the id, so keep it short.
_SLUG_LENGTH = 40
# Platform projects that run once on every machine: home's folder has no suffix, another machine's
# is named after it.
PER_MACHINE_PREFIXES = ("mu3lab-link-", "tailnet-relay-", "backup-client-", "media-share-")


@dataclass(frozen=True)
class MachineFacts:
    """What a machine last reported about its hardware; anything it didn't report is empty."""

    cpu_model: str = ""
    cores: int = 0
    memory_bytes: int = 0
    gpu_kind: str = "cpu"  # one of GPU_KINDS
    gpu_name: str = ""
    gpu_memory_bytes: int = 0
    # An Intel video engine's render node ("/dev/dri/renderD128"), or "" (``ctl.host.compute.intel_video``).
    video_device: str = ""
    drives: tuple[dict[str, Any], ...] = ()
    timezone: str = ""
    wol: str = "none"  # Wake-on-LAN, one of WAKE_ON_LAN
    wowlan: str = "none"  # Wake-on-Wi-Fi, one of WAKE_ON_LAN (plan 16.9)
    wake_switch: bool = False  # the wake switches may be used (the installer's helper is there)
    os: str = ""
    kernel: str = ""

    @classmethod
    def parse(cls, text: str) -> MachineFacts:
        """Read ``facts_json``, keeping each value only when it has the expected shape.

        The report comes from another computer, possibly an older Mu3Lab, so a missing or garbled
        value becomes the empty default instead of breaking every page that shows the machine.
        """
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        drives = data.get("drives")
        return cls(
            cpu_model=_text(data, "cpu_model"),
            cores=_count(data, "cores"),
            memory_bytes=_count(data, "memory_bytes"),
            gpu_kind=_choice(data, "gpu_kind", GPU_KINDS, "cpu"),
            gpu_name=_text(data, "gpu_name"),
            gpu_memory_bytes=_count(data, "gpu_memory_bytes"),
            video_device=_text(data, "video_device") if _text(data, "video_device").startswith("/dev/dri/") else "",
            drives=tuple(drive for drive in drives if isinstance(drive, dict)) if isinstance(drives, list) else (),
            timezone=_text(data, "timezone"),
            wol=_choice(data, "wol", WAKE_ON_LAN, "none"),
            wowlan=_choice(data, "wowlan", WAKE_ON_LAN, "none"),
            wake_switch=data.get("wake_switch") is True,
            os=_text(data, "os"),
            kernel=_text(data, "kernel"),
        )


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _count(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _choice(data: dict[str, Any], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = data.get(key)
    return str(value) if value in allowed else default


# Columns added after 0011 (an older row may lack them): read with their defaults.
_LATER = (
    "forgotten_at",
    "preferred_home",
    "can_stand_in",
    "standby_copy_at",
    "standby_copy_fingerprint",
    "standby_copy_generation",
)


@dataclass(frozen=True)
class Machine:
    """One row of ``machines``."""

    id: str
    name: str
    icon: str
    role: str
    power: str
    idle_minutes: int
    wake_for_backups: bool
    keep_awake_until: str | None
    node_id: str
    tailnet_ip: str
    dns_name: str
    ssh_user: str
    lan_ip: str
    lan_mac: str
    lan_iface: str
    lan_cidr: str
    facts_json: str
    agent_version: str
    state: str
    state_since: str
    last_seen: str | None
    last_wake_seconds: float | None
    created_at: str
    updated_at: str
    # When it was removed or forgotten; None for a machine that is part of Mu3Lab.
    forgotten_at: str | None = None
    # Home follows the power (docs/multi-machine-plan.md, 16.4).
    preferred_home: bool = False  # the usual home
    can_stand_in: bool = False  # keeps a standby copy of the core
    standby_copy_at: str | None = None
    standby_copy_fingerprint: str | None = None
    standby_copy_generation: int | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Machine:
        """Build from a ``machines`` row, ignoring columns a later migration may add."""
        values = {field.name: row[field.name] for field in fields(cls) if field.name not in _LATER}
        later = {name: row.get(name) for name in _LATER if row.get(name) is not None}
        return cls(
            **(
                values
                | later
                | {
                    "wake_for_backups": bool(row["wake_for_backups"]),
                    "preferred_home": bool(row.get("preferred_home")),
                    "can_stand_in": bool(row.get("can_stand_in")),
                }
            )
        )

    @property
    def forgotten(self) -> bool:
        return self.forgotten_at is not None

    @property
    def is_home(self) -> bool:
        return self.role == "home"

    @property
    def context(self) -> str:
        """The Docker context its containers run in."""
        return HOME_CONTEXT if self.is_home else f"{CONTEXT_PREFIX}{self.id}"

    @property
    def facts(self) -> MachineFacts:
        return MachineFacts.parse(self.facts_json)

    @property
    def media(self) -> tuple[str, ...]:
        """The library folders it reported when it joined (``Agent.facts`` ``media``); newer lists come from its agent."""
        try:
            names = json.loads(self.facts_json).get("media")
        except (TypeError, ValueError, AttributeError):
            return ()
        return tuple(name for name in names if isinstance(name, str)) if isinstance(names, list) else ()

    @property
    def asleep(self) -> bool:
        return self.state in {"asleep", "going_to_sleep"}


def _state(paths: RuntimePaths) -> ControlState:
    state = ControlState.runtime(paths)
    if state is None:
        raise LookupError("Mu3Lab isn't set up on this computer yet.")
    return state


def home(paths: RuntimePaths = RuntimePaths()) -> Machine:
    """The home machine; LookupError before ``ensure_home`` has recorded it."""
    return Machine.from_row(_state(paths).home_machine())


def all_machines(paths: RuntimePaths = RuntimePaths(), *, include_forgotten: bool = False) -> list[Machine]:
    """Every machine, the home machine first. A removed or forgotten machine is left out unless asked for
    (only the app list needs it, to name where a lost app ran)."""
    return [Machine.from_row(row) for row in _state(paths).machines(include_forgotten=include_forgotten)]


def get(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> Machine:
    """One machine by id; LookupError when there is no such machine (a forgotten one counts as none)."""
    row = _state(paths).machine(machine_id)
    if row is None or row.get("forgotten_at"):
        raise LookupError(f"There is no machine {machine_id!r}.")
    return Machine.from_row(row)


def machine_of(app_id: str, paths: RuntimePaths = RuntimePaths()) -> Machine:
    """The machine an app runs on: the home machine unless it was placed elsewhere."""
    state = _state(paths)
    return Machine.from_row(state.placed_on(app_id) or state.home_machine())


def card_of(app_id: str, paths: RuntimePaths = RuntimePaths()) -> str | None:
    """The graphics card (``cpu``, ``nvidia``, ``amd``) of the other machine an app runs on; None for home.

    Home's build is the owner's compute mode, so ``ctl.host.compute`` takes None to mean home and a kind
    for any other machine (``ctl.host`` may not import this package).
    """
    try:
        machine = machine_of(app_id, paths)
    except LookupError:
        return None
    return None if machine.is_home else machine.facts.gpu_kind


def context_for_project(projdir: Path, paths: RuntimePaths = RuntimePaths()) -> str:
    """The Docker context for a runtime project folder; it runs for every Compose command.

    An app's project folder is named after the app, and a connector's project runs beside its app.
    The machine-link and tailnet relay folders of another machine are named after it
    (``mu3lab-link-<id>``, ``tailnet-relay-<id>``, ``backup-client-<id>``). Any other folder (home's own link and relay,
    calendar tools, the file mover) has no placement and runs on home. With no state database yet, everything is home. Unlike ``machine_of`` this needs no
    home row, so Compose commands work before ``ensure_home`` has run.
    """
    state = ControlState.runtime(paths)
    if state is None:
        return HOME_CONTEXT
    machine_id = per_machine_folder(projdir.name)
    if machine_id is not None:
        row = state.machine(machine_id)
        if row is None:
            # Never guess: this folder's containers must not end up on home.
            raise LookupError(f"There is no machine {machine_id!r} for the folder {projdir.name!r}.")
        return Machine.from_row(row).context
    placed = state.placed_on(_connector_app(projdir.name) or projdir.name)
    return Machine.from_row(placed).context if placed else HOME_CONTEXT


def away(context: str, paths: RuntimePaths = RuntimePaths()) -> str:
    """Why nothing can run in this Docker context now, as a sentence: its machine is off. "" when it may."""
    if context == HOME_CONTEXT or not context.startswith(CONTEXT_PREFIX):
        return ""
    state = ControlState.runtime(paths)
    row = state.machine(context.removeprefix(CONTEXT_PREFIX)) if state else None
    return f"{row['name']} isn't on." if row and row["state"] in {"offline", "asleep"} else ""


def per_machine_folder(folder: str) -> str | None:
    """The machine id a platform project folder belongs to (``mu3lab-link-<id>``), or None."""
    for prefix in PER_MACHINE_PREFIXES:
        if folder.startswith(prefix) and len(folder) > len(prefix):
            return folder.removeprefix(prefix)
    return None


def _connector_app(folder: str) -> str | None:
    """The app whose connector runs in this project folder, or None when it isn't a connector's.

    A connector's project is ``mcp-<connector>`` (``ctl.chat.mcp_registry.credential_path``), and
    one person's copy of it is ``mcp-<connector>--<person>`` (``person_connectors.instance_id``).
    A broken catalog raises rather than send the connector's commands to the wrong machine.
    """
    if not folder.startswith("mcp-"):
        return None
    try:
        app, _connector = cached().connector(folder.removeprefix("mcp-").partition("--")[0])
    except CatalogError:
        return None
    return app.id


def slug(hostname: str) -> str:
    """A machine id from a hostname: lowercase letters, digits and single dashes."""
    slug = re.sub(r"[^a-z0-9]+", "-", hostname.lower()).strip("-")
    return slug[:_SLUG_LENGTH].rstrip("-") or "home"


def readable(hostname: str) -> str:
    """A machine name from a hostname: "dak-desktop" becomes "Dak Desktop", "ROG-strix" "ROG Strix".

    Words already holding a capital keep their case, so "ROG" and "G10DK" stay as written.
    """
    words = [word if word != word.lower() else word.capitalize() for word in re.split(r"[-_.]+", hostname) if word]
    return " ".join(words) or "Home"


def previous_home_record(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> dict[str, Any]:
    """What Make home noted about the ``state.previous-home`` folder it left on this machine (empty: none)."""
    return records.get("machines", f"previous-home:{machine_id}", paths)


def note_previous_home(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> None:
    """Note that the machine, the home machine until now, keeps its old state in ``state.previous-home``."""
    records.put("machines", f"previous-home:{machine_id}", {"moved_at": now()}, paths)


def forget_previous_home(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> None:
    records.delete("machines", f"previous-home:{machine_id}", paths)


def now() -> str:
    """The time as machine rows and joins write it, so times compare as text."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def ensure_home(paths: RuntimePaths = RuntimePaths(), *, tailnet_ip: str = "", dns_name: str = "") -> None:
    """Record this computer as the home machine when none is recorded, and refresh its tailnet address.

    The API and the worker call this at start-up. The worker passes what Tailscale reports; the API
    passes nothing, because asking Tailscale can take seconds and would hold up the dashboard's
    start. Before the installer has made the state folder there is nothing to record. A tailnet
    value is only overwritten with a real one: Tailscale may be briefly unavailable at boot, and a
    blank address is worse than the last known one.

    The lookups come from the caller so this module stays below the engine, which imports it to
    send each Docker command to the right machine.
    """
    state = ControlState.runtime(paths)
    if state is None:
        return
    hostname = socket.gethostname()
    machine = state.ensure_home_machine(readable(hostname), slug(hostname))
    known = {column: value for column, value in {"tailnet_ip": tailnet_ip, "dns_name": dns_name}.items() if value}
    if known:
        state.set_machine(machine["id"], **known)
