"""A home that was replaced while it was off takes Mu3Lab's address back (docs/multi-machine-plan.md, 16.17).

A machine that stands in takes the home's Tailscale name. When that machine is off again and the replaced one
starts alone, it is home in its own books and nobody serves a newer generation, so it serves; but the address
everyone uses still leads to the machine that is off. ``take_back`` swaps the two names again, and counts this
home as the newest from then on, so that the other gives way when they meet instead of both wanting the address.

It runs before the dashboard starts (``home_guard``), when a computer starts with Mu3Lab turned off (its wake
page answers there), and while the worker runs (``upkeep.follow_address``), for when Tailscale couldn't be
reached at the start. The name is taken only from one of Mu3Lab's own machines that surely doesn't serve: it is
off, an ordinary machine again, or has Mu3Lab turned off. One an administrator chose by hand stays.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from ctl.engine.service_state import tailnet_online
from ctl.host import resource_locks
from ctl.host.runtime import RuntimePaths
from ctl.machines import become_home, home_address, home_guard, readdress, registry, stand_in_page
from ctl.sharing import tailscale_share
from ctl.store import records
from ctl.store.control_state import ControlState

Log = Callable[[str], None]
LOCK_WAIT = 60.0  # the dashboard and the worker start together, and both look


def take_back(paths: RuntimePaths, log: Log, *, serving: bool = True) -> str:
    """ "back" when the address is this home's again, "wait" when it may be later, "" when there is nothing to do.

    ``serving``: False from the wake page, which doesn't make this machine a home that others give way to.
    """
    wanted = str(records.get(*readdress.RENDERED, paths).get("address") or "")
    if not wanted or _lost(wanted, paths) is None:
        return ""
    try:
        with resource_locks.hold("home-address", timeout=LOCK_WAIT, paths=paths):
            return _take_back(wanted, paths, log, serving)
    except resource_locks.Busy:
        return "wait"


def _lost(wanted: str, paths: RuntimePaths) -> tuple[registry.Machine, registry.Machine, str] | None:
    """(home, the machine that has its name now, the name home has instead), or None when home has its own."""
    labels = home_address.seen_labels(home_address._status())
    home, name = registry.home(paths), home_address.label_of(wanted)
    mine = labels.get(home.node_id, "")
    if not mine or mine == name:
        return None
    # "-old": an earlier try stopped after its first rename.
    taken = {name, f"{name}-old"}
    others = [machine for machine in registry.all_machines(paths) if not machine.is_home]
    holder = next((machine for machine in others if labels.get(machine.node_id) in taken), None)
    return (home, holder, mine) if holder else None


def _take_back(wanted: str, paths: RuntimePaths, log: Log, serving: bool) -> str:
    lost, state = _lost(wanted, paths), ControlState.runtime(paths)
    if lost is None or state is None or not tailscale_share.can_rename_devices(paths):
        return ""
    home, holder, mine = lost
    # Before this machine is connected itself, every other one looks off and can't be asked.
    if tailnet_online() is not True or home_guard.taking_over(paths) or home_guard.check(paths):
        return "wait"
    # This machine is taking over, and may still undo that: the names are that program's until it is done.
    if become_home.starting(paths) or (paths.state / become_home.COPY_DATABASE).is_file():
        return "wait"
    off = tailnet_online(holder.node_id) is False and not stand_in_page.answers(holder.lan_ip, 22)
    if not off and not _serves_nothing(holder, wanted):
        return "wait"
    log(f"{holder.name} has Mu3Lab's address from when it stood in. Taking it back.")
    other = f"{mine}.{wanted.partition('.')[2]}"
    try:
        home_address.move_address(
            replace(holder, dns_name=wanted),
            replace(home, dns_name=other),
            "keep",
            log,
            keep_name_for_old=mine,
            can_rename=lambda: True,
            rename=tailscale_share.rename_device,
            status=home_address._status,
        )
    except home_address.AddressError as exc:
        log(f"The address couldn't be taken back yet: {exc}")
        return "wait"
    if off and serving:
        # The holder's generation is one more than this home's was when it stood in: pass it.
        generation = max(home_guard.read(paths.state), int(state.home_epoch()["generation"])) + 2
        state.set_home_epoch(home.id, "stand_in", generation)
        home_guard.write(paths.state, generation)
    state.set_machine(home.id, dns_name=wanted)
    state.set_machine(holder.id, dns_name=other)
    return "back"


def _serves_nothing(holder: registry.Machine, wanted: str) -> bool:
    """Whether a machine that is on says itself that it isn't home: silence could also be a home that is starting."""
    if home_guard._ask_stand_in(holder.tailnet_ip).get("taking_over") is False:
        return True  # only an ordinary machine runs the agent that answers this
    page = stand_in_page.power_status(wanted)
    return page.get("wake") is True and page.get("state") == "off"
