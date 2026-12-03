"""Keeping an eye on the other machines (docs/multi-machine-plan.md, 8.7).

The worker asks each other machine's agent how it is: every 15 seconds while someone is using the
dashboard, every 60 seconds otherwise, and not at all while home is the only machine. A machine that
answers is "on" again and its ``last_seen`` moves; one that fails three times in a row is "offline",
unless it is asleep or going to sleep, when silence is expected. Every 5 minutes it also reports how
its hardware is doing.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ctl.host.runtime import RuntimePaths
from ctl.machines import link, registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.status import signals
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import redact

FAILURES_BEFORE_OFFLINE = 3
SYSTEM_EVERY = 300.0  # seconds between hardware reports
FAST, SLOW = 15.0, 60.0
# Silence is expected from these, so a failed look never marks them offline.
QUIET = frozenset({"asleep", "going_to_sleep"})


@dataclass
class Memory:
    """What upkeep remembers between looks: misses in a row, and when each machine last reported."""

    failures: dict[str, int] = field(default_factory=dict)
    reported: dict[str, float] = field(default_factory=dict)


def system_record(machine_id: str) -> str:
    """The name a machine's hardware report is stored under (``records`` scope ``status``)."""
    return f"system:{machine_id}"


def look(
    machine: registry.Machine,
    memory: Memory,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Ask one machine how it is and record the answer."""
    agent = client(machine)
    state = ControlState.runtime(paths)
    if state is None:
        return
    try:
        agent.health()
    except MachineUnreachable:
        misses = memory.failures.get(machine.id, 0) + 1
        memory.failures[machine.id] = misses
        if machine.state == "on" and misses >= FAILURES_BEFORE_OFFLINE:
            state.set_machine_state(machine.id, "offline", now=registry.now())
        return
    memory.failures[machine.id] = 0
    now = registry.now()
    state.set_machine(machine.id, last_seen=now)
    if machine.state in {"waking", "offline"}:
        state.set_machine_state(machine.id, "on", now=now)
    if (
        machine.state in {"on", "waking", "offline"}
        and clock() - memory.reported.get(machine.id, -SYSTEM_EVERY) >= SYSTEM_EVERY
    ):
        try:
            report = agent.system()
        except MachineUnreachable:
            return
        records.put("status", system_record(machine.id), report | {"observed_at": now}, paths)
        memory.reported[machine.id] = clock()


def run_once(memory: Memory, paths: RuntimePaths = RuntimePaths(), **options) -> int:
    """Look at every other machine; returns how many there were."""
    try:
        machines = [machine for machine in registry.all_machines(paths) if not machine.is_home]
    except LookupError:
        return 0
    for machine in machines:
        look(machine, memory, paths, **options)
    return len(machines)


def keep_link_right(paths: RuntimePaths = RuntimePaths()) -> str:
    """Open or close the control port new computers join through, as needed (``link.refresh``).

    This is what closes it after a join code has expired: nothing else is awake at that moment.
    It rides on the same loop as the machine checks, so it runs every 15 to 60 seconds.
    """
    try:
        return link.refresh(lambda _line: None, paths)
    except link.LinkError as exc:
        logging.getLogger(__name__).warning("The joining port wasn't updated: %s", redact(str(exc)))
        return "unchanged"


def start(stopping: threading.Event) -> threading.Thread:
    """Watch the other machines on a thread of their own, paced like the status checks."""

    def watch() -> None:
        log = logging.getLogger(__name__)
        memory = Memory()
        while not stopping.is_set():
            if RuntimePaths().state.is_dir():
                try:
                    keep_link_right()
                    run_once(memory)
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.warning("Machine check deferred: %s", redact(str(exc)))
            stopping.wait(signals.every(FAST, SLOW))

    thread = threading.Thread(target=watch, name="mu3lab-machines", daemon=True)
    thread.start()
    return thread
