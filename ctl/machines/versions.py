"""Keeping every machine on the same Mu3Lab version as home (docs/multi-machine-plan.md, 15.2).

Each machine's agent reports its version when it answers; upkeep stores it (``agent_version``) and
queues an ``update-agent`` job for a machine that is on and differs from home. Until the two match,
work is not sent to that machine (``refusal``): new installs, moves, updates and restores onto it.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from pathlib import Path

from ctl import __version__
from ctl.host.runtime import RuntimePaths
from ctl.machines import placement, registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.machines.registry import Machine
from ctl.store.control_state import ControlState

# How long a machine gets to come back on the new version: the agent installs packages, then restarts.
UPDATE_WAIT_SECONDS = 600.0
POLL_SECONDS = 5.0
UPDATE_RETRY_SECONDS = 3600.0  # upkeep tries a failed update again no sooner than this


class UpdateFailed(RuntimeError):
    """A machine could not be brought to home's version; the message is safe to show."""


@functools.cache
def home_version() -> str:
    """The Mu3Lab this computer runs: its release tag, else its exact commit (what a joining or updating
    machine checks out), else the package version. The package version alone would call two different
    commits the same. Cached: an update restarts the process."""
    from ctl.machines import join

    return join.release(Path(__file__).resolve().parents[2]) or __version__


def behind(machine: Machine) -> bool:
    """Whether another machine runs a different Mu3Lab than home. A version it never reported counts as different."""
    return not machine.is_home and machine.agent_version != home_version()


def update_failed(paths: RuntimePaths | None = None) -> frozenset[str]:
    """The machines whose update to home's version failed and wasn't put right since (their alert is open)."""
    from ctl.alerts import store  # imported here: alerts import the machines

    prefix = "machine:version:"
    return frozenset(key.removeprefix(prefix) for key in store.open_keys(prefix, paths))


def refusal(machine: Machine) -> str:
    """Why work can't be sent to this machine now, as a sentence; empty when it can."""
    if machine.is_home:
        return ""
    if machine.state == "on" and behind(machine) and machine.id in update_failed():
        return placement.UPDATE_FAILED.format(machine=machine.name)
    if machine.state == "updating" or (machine.state == "on" and behind(machine)):
        return f"{machine.name} is being brought up to date. Try again in a few minutes."
    if machine.state != "on":
        return f"{machine.name} isn't on. Wake it first."
    return ""


def release_ref(root: Path) -> str:
    """What other machines check out to match home: its release tag, else its exact commit."""
    from ctl.machines import join

    return join.release(root)


def update_agent(
    machine: Machine,
    log: Callable[[str], None],
    paths: RuntimePaths = RuntimePaths(),
    *,
    client: Callable[[Machine, RuntimePaths], AgentClient] = AgentClient,
    root: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Bring a machine's Mu3Lab to home's version (a worker job); raises ``UpdateFailed``.

    The machine's agent fetches and installs the release, then restarts itself. This waits for it to
    answer with the new version, sends it its link files again (they come from this version's code),
    and marks it on. A failure leaves it on, so what ran there keeps running.
    """
    # Imported here: this module is read by the app status code, which sits below both.
    from ctl.alerts import checks as alert_checks
    from ctl.machines import link

    state = ControlState.runtime(paths)
    if state is None:
        raise UpdateFailed("Mu3Lab isn't set up on this computer yet.")
    agent = client(machine, paths)
    # The version this process runs (cached), not the checkout's HEAD: a commit made since the last
    # restart would send one version and wait for another until the time runs out.
    wanted = home_version()
    if not release_ref(root or Path(__file__).resolve().parents[2]):
        raise UpdateFailed("Mu3Lab can't tell which version this computer runs.")
    state.set_machine_state(machine.id, "updating", now=registry.now())
    try:
        log(f"Updating {machine.name} to Mu3Lab {wanted}.")
        agent.update(wanted)
        deadline = clock() + UPDATE_WAIT_SECONDS
        seen = ""
        while clock() < deadline:
            sleep(POLL_SECONDS)
            try:
                seen = str(agent.health().get("version") or "")
            except MachineUnreachable:
                continue  # it is restarting
            if seen == wanted:
                break
        else:
            raise UpdateFailed(f"{machine.name} didn't come back on the new version in time.")
        state.set_machine(machine.id, agent_version=seen)
        log(f"{machine.name} runs Mu3Lab {seen}. Linking it again.")
        try:
            link.refresh_all(log, paths)
        except link.LinkError as exc:
            raise UpdateFailed(f"{machine.name} was updated, but its link wasn't refreshed: {exc}") from exc
    except MachineUnreachable as exc:
        raise UpdateFailed(str(exc)) from exc
    finally:
        # Whatever happened, it answered a moment ago: leave it on rather than stuck "updating".
        state.set_machine_state(machine.id, "on", now=registry.now())
    alert_checks.machine_fine("version", machine.id, paths)
