"""Keeping an eye on the other machines (docs/multi-machine-plan.md, 8.7).

The worker asks each other machine's agent how it is: every 15 seconds while someone is using the
dashboard, every 60 seconds otherwise, and not at all while home is the only machine. A machine that
answers is "on" again and its ``last_seen`` moves; one that fails three times in a row is "offline",
unless it is asleep or going to sleep, when silence is expected. Every 5 minutes it also reports how
its hardware is doing.

A machine set to sleep when idle is also asked how busy it is every 5 minutes (``IDLE_EVERY``, the same
pace as the hardware report), and a ``sleep`` job is queued when ``power.should_sleep`` says so, so
the sleep shows in Activity like any other job. One that stays unreachable for 10 minutes raises an
alert for the administrators. A machine that is asleep and set to wake for backups is woken two minutes
before each scheduled backup (``wake_for_backups``, on the same loop).
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ctl import power as mu3lab_power
from ctl.alerts import checks as alert_checks
from ctl.backup import backup_service
from ctl.engine import service_state
from ctl.host import resource_locks
from ctl.host.runtime import RuntimePaths
from ctl.machines import (
    address_back,
    hand_back,
    home_guard,
    join,
    link,
    own_version,
    power,
    readdress,
    registry,
    standby,
    turn_off,
    versions,
)
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.sharing import tailnet_relay
from ctl.status import signals
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobConflict, JobStore, redact

FAILURES_BEFORE_OFFLINE = 3
SYSTEM_EVERY = 300.0  # seconds between hardware reports
IDLE_EVERY = 300.0  # seconds between asking a sleeping-capable machine how busy it is
OFFLINE_ALERT_AFTER = timedelta(minutes=10)
FAST, SLOW = 15.0, 60.0
LINKS_WAIT = 600.0  # seconds for another process that is sending the links
# Silence is expected from these, so a failed look never marks them offline.
QUIET = frozenset({"asleep", "going_to_sleep"})
# A machine that is asleep is woken this long before a scheduled backup, so it is up when Kopia starts.
BACKUP_WAKE_BEFORE = timedelta(minutes=2)
ADDRESS_TRIES = 20  # looks (5 to 20 minutes) at getting the usual address back before the apps follow the new one


@dataclass
class Memory:
    """What upkeep remembers between looks: misses in a row, and when each machine last reported."""

    failures: dict[str, int] = field(default_factory=dict)
    reported: dict[str, float] = field(default_factory=dict)
    asked_idle: dict[str, float] = field(default_factory=dict)
    asked_update: dict[str, float] = field(default_factory=dict)
    # When each machine last started, as its agent said: a new start may bring new hardware or drivers.
    booted: dict[str, str] = field(default_factory=dict)
    # A machine came back: another one may have been home meanwhile, so its link is sent again.
    returned: bool = False
    # Machines that were home until a moment ago and are still finishing the move.
    handing_over: set[str] = field(default_factory=set)
    address_tries: int = 0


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
        reported = agent.health()
    except MachineUnreachable:
        misses = memory.failures.get(machine.id, 0) + 1
        memory.failures[machine.id] = misses
        # A home runs no agent: a silent stand-in may have taken over while this machine was cut off.
        # One that was switched off without hearing it (it still has a copy) may have, too.
        if (machine.can_stand_in or machine.standby_copy_at) and home_guard.give_way(paths):
            return
        if machine.state == "on" and misses >= FAILURES_BEFORE_OFFLINE:
            state.set_machine_state(machine.id, "offline", now=registry.now())
        elif (
            machine.state == "offline"
            and datetime.now(UTC) - datetime.fromisoformat(machine.state_since) >= OFFLINE_ALERT_AFTER
        ):
            alert_checks.machine_trouble("offline", machine.id, machine.name, paths)
        return
    memory.failures[machine.id] = 0
    (memory.handing_over.add if reported.get("handing_over") else memory.handing_over.discard)(machine.id)
    now = registry.now()
    state.set_machine(machine.id, last_seen=now)
    if reported.get("taking_over"):
        return  # this machine was cut off long enough to be replaced: nothing here may touch it now
    if int(reported.get("generation") or 0) > int(state.home_epoch()["generation"]) and home_guard.give_way(paths):
        return
    if not machine.can_stand_in and _stand_in_too(machine, state, paths):
        machine = registry.get(machine.id, paths)
    _record_address(machine, reported.get("lan"), state)
    if machine.can_stand_in and reported.get("stand_in") is False and not join.machine_job_active(paths):
        with contextlib.suppress(MachineUnreachable):  # it came back without the hash that lets it take over
            if secret := own_version.takeover_hash(paths):
                agent.set_stand_in(secret)
    if reported.get("stand_in") and not machine.can_stand_in and not join.machine_job_active(paths):
        with contextlib.suppress(MachineUnreachable):
            agent.set_stand_in("")  # it was off when standing in was switched off
    if folder := str(reported.get("diverged") or ""):
        # It came back after another machine stood in and kept its own later changes aside (plan 16.7).
        alert_checks.came_back_diverged(machine.id, machine.name, registry.home(paths).name, folder, paths)
    if machine.can_stand_in and machine.standby_copy_at and reported.get("copy") is False:
        standby.copy_lost(machine, paths)
    consider_update(machine, str(reported.get("version") or ""), memory, paths, clock=clock)
    booted = str(reported.get("booted_at") or "")
    if booted and memory.booted.get(machine.id) != booted:
        # Read again after each start (and once per worker): a graphics driver installed since, a new drive.
        try:
            facts = agent.facts()
        except MachineUnreachable:
            return
        stored = {key: value for key, value in facts.items() if key != "ssh_host_key"}
        state.set_machine(machine.id, facts_json=json.dumps(stored, sort_keys=True))
        memory.booted[machine.id] = booted
    # Asleep is recorded only once it stopped answering, so an answer means someone woke it by hand.
    if machine.state in {"waking", "offline", "asleep"}:
        state.set_machine_state(machine.id, "on", now=now)
    if machine.state == "asleep":
        power.after_waking(machine, state, paths)
    if machine.state == "offline":
        alert_checks.machine_fine("offline", machine.id, paths)
        memory.returned = True
    if machine.state == "on" and machine.power == "sleeps":
        consider_sleep(machine, memory, paths, client=client, clock=clock)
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


def _record_address(machine: registry.Machine, lan: object, state: ControlState) -> None:
    """Follow a machine's home-network address, which the router may change at any time.

    ``lan`` is the agent's ``_lan``: all empty while the network isn't up, when what is known stays.
    """
    found = lan if isinstance(lan, dict) else {}
    fields = {f"lan_{key}": str(found[key]) for key in ("ip", "mac", "iface", "cidr") if found.get(key)}
    if any(getattr(machine, column) != value for column, value in fields.items()):
        state.set_machine(machine.id, **fields)


def _stand_in_too(machine: registry.Machine, state: ControlState, paths: RuntimePaths) -> bool:
    """The usual home is back after this machine took over, before the two stood in for each other: once, make it so.

    A takeover does this itself since plan 16.16; without it the usual home could never take over again.
    """
    name = f"both-ways:{machine.id}"
    if not machine.preferred_home or state.home_epoch()["reason"] != "stand_in" or records.get("machines", name, paths):
        return False
    try:
        standby.write_kit(paths, registry.home(paths), machine)
    except (standby.StandbyError, OSError, LookupError) as exc:
        logging.getLogger(__name__).warning("%s can't stand in yet: %s", machine.name, redact(str(exc)))
        return False
    state.set_machine(machine.id, can_stand_in=1)
    records.put("machines", name, {"at": registry.now()}, paths)
    return True


def consider_update(
    machine: registry.Machine,
    version: str,
    memory: Memory,
    paths: RuntimePaths = RuntimePaths(),
    *,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Record the version a machine reports, and queue an ``update-agent`` job when it differs from home's.

    It runs on every look, so a machine that was asleep is brought up to date as soon as it answers.
    It never queues while any machine job is queued or running (they share one lock, so an
    ``update-agent`` already waiting is never doubled), and a failed update waits an hour to be tried again.
    """
    state, store = ControlState.runtime(paths), JobStore.runtime(paths)
    if not version or state is None:
        return False
    if version != machine.agent_version:
        state.set_machine(machine.id, agent_version=version)
        machine = registry.get(machine.id, paths)
    # Only a machine that is up and idle of other changes is touched: joining ones are set up by their own job.
    if (
        not versions.behind(machine)
        or machine.state not in {"on", "waking", "offline", "asleep"}
        or store is None
        or join.machine_job_active(paths)
        or clock() - memory.asked_update.get(machine.id, -versions.UPDATE_RETRY_SECONDS) < versions.UPDATE_RETRY_SECONDS
    ):
        return False
    try:
        join.queue(
            store, "update-agent", machine.id, "machine-upkeep", f"Updating {machine.name} to match this computer."
        )
    except JobConflict:
        return False
    memory.asked_update[machine.id] = clock()
    return True


def consider_sleep(
    machine: registry.Machine,
    memory: Memory,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Queue a ``sleep`` job when the machine has been idle long enough; True when one was queued.

    It leaves a machine alone while a machine job is queued or running (they share one lock), and one
    that refused to sleep three times today until tomorrow.
    """
    if clock() - memory.asked_idle.get(machine.id, -IDLE_EVERY) < IDLE_EVERY:
        return False
    memory.asked_idle[machine.id] = clock()
    store = JobStore.runtime(paths)
    if store is None or join.machine_job_active(paths) or power.refusals(machine, paths) >= power.REFUSALS_BEFORE_ALERT:
        return False
    try:
        decided, reason = power.should_sleep(
            machine, power.idle_report(machine, paths, client=client), datetime.now(UTC)
        )
    except MachineUnreachable:
        return False
    if not decided:
        return False
    try:
        join.queue(store, "sleep", machine.id, "machine-upkeep", reason)
    except JobConflict:
        return False
    return True


def wake_for_backups(paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> list[str]:
    """Queue a ``wake`` for each sleeping machine that wants to be up for the next scheduled backup.

    Called on every pass of the upkeep loop: within ``BACKUP_WAKE_BEFORE`` of the run (so at least one
    pass lands in it), every machine that is asleep, has apps placed on it and allows it
    (``wake_for_backups``) is woken. Returns the ids it queued. The machine sleeps again by itself once
    it is idle and no backup runs on it (``power.idle_report``).
    """
    moment = now or datetime.now().astimezone()
    due = backup_service.next_run(backup_service.settings(paths), moment)
    store, state = JobStore.runtime(paths), ControlState.runtime(paths)
    if due is None or not timedelta(0) <= due - moment <= BACKUP_WAKE_BEFORE or store is None or state is None:
        return []
    with_apps = set(state.placements().values())
    queued = []
    for machine in registry.all_machines(paths):
        if machine.is_home or machine.state != "asleep" or not machine.wake_for_backups or machine.id not in with_apps:
            continue
        if power.jobs_busy(machine, store, state):
            continue  # its wake is already queued (it shows as waking once it starts)
        try:
            join.queue(store, "wake", machine.id, "machine-upkeep", f"Waking {machine.name} for the scheduled backup.")
        except JobConflict:
            continue  # a wake or sleep is already queued or running for it
        queued.append(machine.id)
    return queued


def run_once(memory: Memory, paths: RuntimePaths = RuntimePaths(), **options) -> int:
    """Look at every other machine; returns how many there were."""
    try:
        machines = [machine for machine in registry.all_machines(paths) if not machine.is_home]
    except LookupError:
        return 0
    for machine in machines:
        look(machine, memory, paths, **options)
    return len(machines)


def record_home_facts(
    paths: RuntimePaths = RuntimePaths(),
    facts: Callable[[], dict] | None = None,
    node_id: Callable[[], str] = service_state.tailnet_node_id,
) -> None:
    """Record home's hardware and Tailscale ID, as a joining machine reports its own: home never joined, so
    nothing else does. A stand-in needs the ID to take over home's address while home is off."""
    if len(registry.all_machines(paths)) < 2:
        return  # one machine: nothing shows machine facts
    if facts is None:
        from ctl.machines.agent import Agent  # imported here: it loads the agent's HTTP server code

        facts = Agent(paths).facts
    state = ControlState.runtime(paths)
    if state is not None:
        stored = {key: value for key, value in facts().items() if key != "ssh_host_key"}
        # Tailscale may not be up yet after a start: an ID already recorded stays.
        known = {"node_id": found} if (found := node_id()) else {}
        state.set_machine(registry.home(paths).id, facts_json=json.dumps(stored, sort_keys=True), **known)


def record_home_address(paths: RuntimePaths = RuntimePaths(), lan: Callable[[], dict] | None = None) -> None:
    """Keep home's own home-network address current: a stand-in looks for home there before it takes over."""
    if len(registry.all_machines(paths)) < 2:
        return
    if lan is None:
        from ctl.machines import agent  # imported here: it loads the agent's HTTP server code

        lan = agent._lan
    state = ControlState.runtime(paths)
    if state is not None:
        _record_address(registry.home(paths), lan(), state)


def send_links(log: Callable[[str], None] = lambda _line: None, paths: RuntimePaths = RuntimePaths()) -> None:
    """Send every machine that is on its link and its relay for sign-in, as this home's state wants them.

    Sent even when this home's copies say they are current: while another machine was home, they changed.
    """
    # A new home's worker and the program that started it both send them: one after the other.
    with resource_locks.hold("machine-links", timeout=LINKS_WAIT, paths=paths):
        link.refresh_all(log, paths, resend=True)
        for machine in registry.all_machines(paths):
            if not machine.is_home and machine.state not in link.UNAVAILABLE | {"joining"}:
                tailnet_relay.ensure(machine, log, paths)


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


def queue_readdress(paths: RuntimePaths = RuntimePaths()) -> None:
    """The home serves at another address than the apps were set up for: set them up again (plan 16.8)."""
    store = JobStore.runtime(paths)
    if store is None or join.machine_job_active():
        return
    try:
        join.queue(
            store, "readdress", registry.home(paths).id, "machine-upkeep", "Setting the apps up for the new address."
        )
    except Exception as exc:  # one already queued or running: the next look sees whether it is still needed
        logging.getLogger(__name__).info("The apps' new address waits: %s", redact(str(exc)))


def after_a_move(memory: Memory, log: Callable[[str], None] = lambda _line: None) -> None:
    """Carry out a turn-off that waited for home to move; else refresh the copies and offer home back.

    Not both: a machine about to be turned off needs no copy, and isn't back because it still answers.
    """
    if turn_off.carry_out_pending(log=log) == "waiting":
        return
    # Cheap unless a copy may be due: settings and machine rows (plan 16.5).
    standby.tick(log=log, skip=memory.handing_over)
    hand_back.tick()


def follow_address(memory: Memory, paths: RuntimePaths = RuntimePaths()) -> None:
    """The home serves at another address than its apps were set up for: get that one back, or set them up again."""
    if not readdress.due(paths):
        memory.address_tries = 0
        return
    found = address_back.take_back(paths, logging.getLogger(__name__).info)
    if found == "back":
        # It set sign-in up for the other address when it started.
        mu3lab_power.restart_dashboard(logging.getLogger(__name__).info)
    elif found == "wait" and memory.address_tries < ADDRESS_TRIES:
        memory.address_tries += 1
    else:
        queue_readdress(paths)


def start(stopping: threading.Event) -> threading.Thread:
    """Watch the other machines on a thread of their own, paced like the status checks."""

    def watch() -> None:
        log = logging.getLogger(__name__)
        memory = Memory()
        home_recorded = links_current = False
        while not stopping.is_set():
            if RuntimePaths().state.is_dir():
                if memory.returned:
                    memory.returned = links_current = False
                if not links_current:
                    # An update restarts the worker: bring every machine's link to this release's, not only home's.
                    try:
                        send_links()
                        links_current = True
                    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                        log.warning("The other machines' links weren't updated yet: %s", redact(str(exc)))
                try:
                    if not home_recorded:
                        record_home_facts()
                        home_recorded = True
                    record_home_address()
                    keep_link_right()
                    wake_for_backups()
                    run_once(memory)
                    after_a_move(memory, log.info)
                    follow_address(memory)
                except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                    log.warning("Machine check deferred: %s", redact(str(exc)))
            stopping.wait(signals.every(FAST, SLOW))

    thread = threading.Thread(target=watch, name="mu3lab-machines", daemon=True)
    thread.start()
    return thread
