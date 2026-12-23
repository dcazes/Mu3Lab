"""Putting another machine to sleep when nobody needs it, and waking it (docs/multi-machine-plan.md, section 12).

Home decides: it asks the machine's agent how busy it is, adds what only home knows (jobs, the link's
log, "keep awake"), and queues a ``sleep`` job when the machine has been idle long enough. Waking is
a Wake-on-LAN packet from home, so home and the machine must share the home network.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ctl.alerts import checks as alert_checks
from ctl.alerts import store as alert_store
from ctl.backup import remote as remote_backups
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import SERVICE_ID, link, registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.manifest.catalog import CatalogError, cached
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore, job_params

Log = Callable[[str], None]
MAGIC_PORT = 9
MAGIC_SENDS = 3  # the packet goes out this many times, 200 ms apart
WAKE_SECONDS = 120  # how long a machine has to answer after the packet
SLEEP_SECONDS = 60  # how long a machine has to stop answering after being told to sleep
TEST_PAUSE_SECONDS = 10  # a test lets the machine settle asleep before waking it
MINIMUM_ON = timedelta(minutes=10)  # a machine that just woke isn't put straight back to sleep
REFUSALS_BEFORE_ALERT = 3
REFUSALS_FOR = timedelta(days=1)
ALWAYS = "always"  # ``keep_awake_until`` for "keep it awake with no end"
LOG = logging.getLogger(__name__)


class PowerError(RuntimeError):
    """A sleep or wake that didn't work; the message is a sentence to show, ``code`` the job's error code."""

    code = "power_failed"


class SleepRefused(PowerError):
    code = "sleep_refused"


class WakeFailed(PowerError):
    code = "wake_failed"


@dataclass(frozen=True)
class Idle:
    """How busy a machine is: why it can't sleep now, and for how long nobody has used it."""

    busy_reasons: tuple[str, ...]
    since_activity_seconds: float


# ---------------------------------------------------------------- idle


def jobs_busy(machine: registry.Machine, store: JobStore | None, state: ControlState | None) -> bool:
    """Whether a job is queued or running for the machine itself or for an app placed on it."""
    if store is None or state is None:
        return False
    apps = {app for app, machine_id in state.placements().items() if machine_id == machine.id}
    for job in store.active_jobs():
        params = job_params(job)
        if job["service_id"] in apps or (
            job["service_id"] == SERVICE_ID
            and machine.id in {params.get(key) for key in ("machine", "source", "target")}
        ):
            return True
    return False


def idle_report(
    machine: registry.Machine,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    epoch: Callable[[], float] = time.time,
) -> Idle:
    """What the machine's agent says, with what only home sees; raises ``MachineUnreachable``."""
    seen = client(machine).idle()
    reasons = [str(reason) for reason in seen.get("busy_reasons", [])]
    if jobs_busy(machine, JobStore.runtime(paths), ControlState.runtime(paths)):
        reasons.append(f"Mu3Lab is working on {machine.name}")
    if remote_backups.backing_up(machine.id, paths):
        reasons.append("a backup is running")
    since = float(seen.get("since_activity_seconds") or 0)
    if (used := link.last_use(machine, paths)) is not None:
        since = min(since, max(0.0, epoch() - used))
    return Idle(tuple(reasons), since)


def _until(machine: registry.Machine) -> datetime | None:
    try:
        moment = datetime.fromisoformat(machine.keep_awake_until or "")
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def should_sleep(machine: registry.Machine, idle: Idle, now: datetime) -> tuple[bool, str]:
    """Whether to put the machine to sleep now, and the reason: why not, or "Nobody used it for N minutes."."""
    if machine.is_home:
        return False, f"{machine.name} is the home machine now."
    if machine.power != "sleeps" or machine.state != "on":
        return False, f"{machine.name} stays on."
    if machine.keep_awake_until == ALWAYS or ((until := _until(machine)) and until > now):
        return False, f"{machine.name} is being kept awake."
    if idle.busy_reasons:
        return False, f"{machine.name} is busy: {idle.busy_reasons[0]}."
    if idle.since_activity_seconds < machine.idle_minutes * 60:
        return False, f"{machine.name} was used less than {machine.idle_minutes} minutes ago."
    if now - datetime.fromisoformat(machine.state_since) < MINIMUM_ON:
        return False, f"{machine.name} only just woke."
    return True, f"Nobody used {machine.name} for {machine.idle_minutes} minutes."


# ---------------------------------------------------------------- sleep


def _refusals_key(machine: registry.Machine) -> tuple[str, str]:
    return "machines", f"sleep-refused:{machine.id}"


def refusals(machine: registry.Machine, paths: RuntimePaths = RuntimePaths(), *, now: datetime | None = None) -> int:
    """How many times the machine refused to sleep in the last day."""
    since = ((now or datetime.now(UTC)) - REFUSALS_FOR).isoformat(timespec="seconds")
    return sum(1 for at in records.get(*_refusals_key(machine), paths).get("at", []) if at >= since)


def _wait_until_silent(
    agent: AgentClient, seconds: float, pause: Callable[[float], None], clock: Callable[[], float]
) -> bool:
    """True once the agent stops answering, within ``seconds``."""
    deadline = clock() + seconds
    while True:
        try:
            agent.health()
        except MachineUnreachable:
            return True
        if clock() >= deadline:
            return False
        pause(2)


def _answer_wake_requests(machine: registry.Machine, state: ControlState, paths: RuntimePaths) -> list[dict]:
    """Close the open requests to wake the machine and their alerts; returns the requests."""
    asked = state.wake_requests(machine.id)
    state.answer_wake_requests(machine.id, registry.now())
    alert_store.resolve([f"machine:wake-request:{machine.id}:{item['uid']}" for item in asked], paths)
    return asked


def sleep(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    pause: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    seconds: float = SLEEP_SECONDS,
) -> None:
    """Put a machine to sleep (a worker job); raises ``PowerError`` and leaves it on when it won't.

    ``seconds`` is how long it has to stop answering."""
    state = ControlState.runtime(paths)
    if state is None or machine.is_home or machine.state != "on":
        raise PowerError(f"{machine.name} isn't on, so it can't be put to sleep.")
    agent = client(machine)
    state.set_machine_state(machine.id, "going_to_sleep", now=registry.now())
    log(f"Putting {machine.name} to sleep.")
    try:
        agent.sleep()
    except MachineUnreachable as exc:
        state.set_machine_state(machine.id, "on", now=registry.now())
        raise PowerError(str(exc)) from exc
    if not _wait_until_silent(agent, seconds, pause, clock):
        now = datetime.now(UTC)
        state.set_machine_state(machine.id, "on", now=now.isoformat(timespec="seconds"))
        key = _refusals_key(machine)
        at = [*records.get(*key, paths).get("at", [])[-9:], now.isoformat(timespec="seconds")]
        records.put(*key, {"at": at}, paths)
        if refusals(machine, paths, now=now) >= REFUSALS_BEFORE_ALERT:
            alert_checks.machine_trouble("sleep-refused", machine.id, machine.name, paths)
        raise SleepRefused(f"Sleep was refused by {machine.name}.")
    state.set_machine_state(machine.id, "asleep", now=registry.now())
    _answer_wake_requests(machine, state, paths)  # "asleep again": nobody is told
    refresh_chat(machine, state, log)
    alert_checks.machine_fine("sleep-refused", machine.id, paths)
    log(f"{machine.name} is asleep.")


def shut_down(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    pause: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    seconds: float = SLEEP_SECONDS,
) -> None:
    """Shut a machine down (Turn off, plan 16.11). It is recorded as asleep: a wake (or its power button) brings it back."""
    state = ControlState.runtime(paths)
    if state is None or machine.is_home or machine.state != "on":
        raise PowerError(f"{machine.name} isn't on, so it can't be shut down.")
    agent = client(machine)
    log(f"Shutting {machine.name} down.")
    try:
        agent.power_off()
    except MachineUnreachable as exc:
        raise PowerError(str(exc)) from exc
    state.set_machine_state(machine.id, "going_to_sleep", now=registry.now())
    if not _wait_until_silent(agent, seconds, pause, clock):
        state.set_machine_state(machine.id, "on", now=registry.now())
        raise PowerError(f"{machine.name} didn't shut down.")
    state.set_machine_state(machine.id, "asleep", now=registry.now())
    refresh_chat(machine, state, log)
    log(f"{machine.name} is off.")


# ---------------------------------------------------------------- wake


def magic_packet(mac: str) -> bytes:
    """A Wake-on-LAN packet: six 0xFF bytes, then the hardware address 16 times."""
    address = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(address) != 6:
        raise ValueError(f"{mac!r} is not a hardware address")
    return b"\xff" * 6 + address * 16


def send_packet(packet: bytes, host: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        udp.sendto(packet, (host, MAGIC_PORT))


def home_network(home: registry.Machine) -> str:
    """The home machine's own network: recorded, else read from its default route."""
    if home.lan_cidr:
        return home.lan_cidr
    from ctl.engine.service_state import home_address

    address = home_address()
    return address.network if address else ""


def wake(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[registry.Machine], AgentClient] = AgentClient,
    send: Callable[[bytes, str], None] = send_packet,
    pause: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> float:
    """Wake a machine (a worker job); returns the seconds it took. Raises ``WakeFailed`` and leaves it asleep."""
    state = ControlState.runtime(paths)
    if state is None:
        raise WakeFailed("Mu3Lab isn't set up on this computer yet.")
    home = registry.home(paths)
    if not machine.lan_cidr or machine.lan_cidr != home_network(home) or not machine.lan_mac:
        raise WakeFailed(f"{machine.name} isn't on the same home network as {home.name}, so it can't be woken.")
    packet = magic_packet(machine.lan_mac)
    destinations = [str(ipaddress.ip_network(machine.lan_cidr, strict=False).broadcast_address), machine.lan_ip]
    state.set_machine_state(machine.id, "waking", now=registry.now())
    log(f"Waking {machine.name}.")
    started = clock()
    for attempt in range(MAGIC_SENDS):
        for host in filter(None, destinations):
            send(packet, host)
        if attempt < MAGIC_SENDS - 1:
            pause(0.2)
    agent = client(machine)
    try:
        while True:
            try:
                agent.health()
                break
            except MachineUnreachable:
                if clock() - started >= WAKE_SECONDS:
                    raise
                pause(2)
        while actions.docker_cmd(["docker", "info"], log, context=machine.context, timeout=60)[0] != 0:
            if clock() - started >= WAKE_SECONDS:
                raise MachineUnreachable(machine.name, "Docker didn't start.")
            pause(2)
    except MachineUnreachable:
        state.set_machine_state(machine.id, "asleep", now=registry.now())
        alert_checks.machine_trouble("wake-failed", machine.id, machine.name, paths)
        raise WakeFailed(
            f"{machine.name} didn't wake. It may be switched off at the wall, or Wake-on-LAN is off in its BIOS settings."
        ) from None
    seconds = round(clock() - started, 1)
    now = registry.now()
    state.set_machine(machine.id, last_wake_seconds=seconds, last_seen=now)
    state.set_machine_state(machine.id, "on", now=now)
    alert_checks.machine_fine("wake-failed", machine.id, paths)
    after_waking(machine, state, paths)
    log(f"{machine.name} is awake after {seconds:g} s.")
    return seconds


def refresh_chat(machine: registry.Machine, state: ControlState, log: Log) -> None:
    """Mark the assistants of the machine's apps "(asleep)" in chat, or back, when it sleeps or wakes.

    Only when an app with a chat assistant, or one chat searches or speaks with, runs there. A convenience: chat's hourly sync catches up,
    so a failure is logged and never fails the sleep or wake.
    """
    placed = {app for app, machine_id in state.placements().items() if machine_id == machine.id}
    try:
        from ctl.chat.chat_ops import HELPERS, sync_agents

        if not any(
            app.id in placed and (app.manifest.chat.assistant or set(HELPERS) & set(app.manifest.capabilities))
            for app in cached().apps
        ):
            return

        ok, detail = sync_agents(log)
    except Exception as exc:  # any failure here must leave the sleep or wake standing
        ok, detail = False, str(exc)
    if not ok:
        log(f"Chat assistants were not updated: {detail}")


def after_waking(machine: registry.Machine, state: ControlState, paths: RuntimePaths) -> None:
    """Look at the machine's apps right away, then tell each person who asked that it is awake."""
    from ctl.status import reconciler

    apps = {app for app, machine_id in state.placements().items() if machine_id == machine.id}
    try:
        if apps:
            reconciler.reconcile(paths, only=apps)
    except (OSError, sqlite3.Error, LookupError, RuntimeError) as exc:
        LOG.warning("%s's apps weren't looked at after it woke: %s", machine.name, exc)
    refresh_chat(machine, state, lambda line: LOG.info("%s", line))
    for item in _answer_wake_requests(machine, state, paths):
        try:
            app = cached().get(item["app_id"]).manifest.name if item["app_id"] else ""
        except CatalogError:
            app = ""
        alert_checks.machine_awake(machine.id, machine.name, item["uid"], item["app_id"], app, paths)


def test_wake(machine: registry.Machine, log: Log, paths: RuntimePaths = RuntimePaths(), **options) -> str:
    """Sleep, wait, wake: proves Wake-on-LAN works here. Returns the sentence to show."""
    pause = options.get("pause", time.sleep)
    clock = options.get("clock", time.monotonic)
    started = clock()
    sleep(machine, log, paths, **{key: value for key, value in options.items() if key != "send"})
    pause(TEST_PAUSE_SECONDS)
    wake(registry.get(machine.id, paths), log, paths, **options)
    return f"Slept and woke in {round(clock() - started)} s."
