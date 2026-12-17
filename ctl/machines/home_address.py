"""The address people use while the home machine changes (docs/multi-machine-plan.md, 14.3 and 14.6).

Bookmarks, the installed dashboard app, phone apps and every sign-in redirect use
``https://<home's name>.<tailnet>.ts.net``. Two choices:

- ``keep``: the two machines swap their Tailscale names, so the address stays the same and now
  reaches the new home. Names are unique, so it takes three renames: the old home steps aside to
  ``<name>-old``, the target takes ``<name>``, and the old home takes the name the administrator picked.
  Mu3Lab does the renames when the saved Tailscale credential may (``tailscale_share.can_rename_devices``);
  otherwise it lists the steps for the administrator and waits until Tailscale shows the new names.
- ``target``: nothing is renamed; the new home's own name is the address from now on (everything
  renders with it, and people change bookmarks and phone apps by hand).

This is the one place the address is decided, so a later phase can add a third choice here without
touching the job that moves the home machine.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from ctl.host import process
from ctl.machines.registry import Machine
from ctl.sharing import tailscale_share

Log = Callable[[str], None]
Choice = Literal["keep", "target"]
CHOICES = ("keep", "target")
WAIT_SECONDS = 30 * 60  # how long the administrator has for the manual steps
API_WAIT_SECONDS = 120  # Tailscale shows a rename within moments
ADMIN_PAGE = "https://login.tailscale.com/admin/machines"
LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


class AddressError(RuntimeError):
    """The address couldn't be moved; the message is safe to show.

    ``change`` is what was renamed before it stopped, for ``undo_address``.
    """

    def __init__(self, message: str, change: AddressChange | None = None) -> None:
        super().__init__(message)
        self.change = change


@dataclass(frozen=True)
class Device:
    """A machine as Tailscale knows it."""

    id: str  # Tailscale's device ID; "" when unknown
    label: str  # the first part of its private name ("dak-desktop")
    name: str  # what Mu3Lab calls it, for sentences


@dataclass(frozen=True)
class Rename:
    """One rename: the device as it is now, and the label it gets."""

    device: Device
    new: str


@dataclass(frozen=True)
class RenamePlan:
    renames: tuple[Rename, ...]  # in order
    manual: bool  # the administrator does them; ``steps`` says how
    steps: tuple[str, ...]
    wait_for: tuple[tuple[str, str], ...]  # which device (its ID) must show which label when it is done


@dataclass(frozen=True)
class AddressChange:
    """What ``move_address`` did, enough for ``undo_address`` and for the job's record."""

    choice: str
    done: tuple[Rename, ...] = ()
    manual: bool = False
    original: tuple[tuple[str, str], ...] = ()  # each device's ID and the label it had before, to wait for when undoing
    old_dns_name: str = ""  # the old home's private name from now on
    new_dns_name: str = ""  # the new home's private name from now on: what people open


def label_of(dns_name: str) -> str:
    return dns_name.strip(".").split(".")[0].lower()


def device_of(machine: Machine, node_id: str = "") -> Device:
    return Device(machine.node_id or node_id, label_of(machine.dns_name), machine.name)


def rename_plan(old: Device, target: Device, keep_name_for_old: str, can_rename: bool) -> RenamePlan:
    """The three renames that hand ``old``'s name to ``target``, and how they get done.

    Pure: ``old`` and ``target`` are the machines before the change. ``ValueError`` (a sentence) when
    the name picked for the old home can't be one.
    """
    name = old.label
    if not LABEL.fullmatch(keep_name_for_old):
        raise ValueError("The old machine's new name can use only lowercase letters, digits and dashes.")
    if keep_name_for_old == name:
        raise ValueError(f"The old machine needs a different name from {name}, which the new home will take.")
    aside = Rename(old, f"{name}-old")
    take = Rename(target, name)
    last = Rename(Device(old.id, aside.new, old.name), keep_name_for_old)
    renames = (aside, take, last)
    steps = (
        f"In Tailscale's Machines page, open the menu of {old.name} ({name}), choose Edit machine name and call it {aside.new}.",
        f"Then do the same for {target.name} ({target.label}) and call it {name}.",
        f"Last, call {old.name} {keep_name_for_old}.",
    )
    return RenamePlan(
        renames, not can_rename, steps if not can_rename else (), ((target.id, name), (old.id, keep_name_for_old))
    )


def seen_labels(status_json: str) -> dict[str, str]:
    """Each device's ID and the first part of its private name in ``tailscale status --json``: this machine and its peers."""
    try:
        data = json.loads(status_json)
    except ValueError:
        return {}
    machines = [data.get("Self") or {}, *(data.get("Peer") or {}).values()] if isinstance(data, dict) else []
    return {
        str(item.get("ID") or ""): label_of(str(item["DNSName"]))
        for item in machines
        if isinstance(item, dict) and item.get("DNSName")
    }


def dashboard_url(dns_name: str) -> str:
    """Where people open the dashboard at a machine's private name; the bare name is sign-in's."""
    from ctl.install.common import DASHBOARD_SERVE_PORT

    host = dns_name.strip(".")
    return f"https://{host}:{DASHBOARD_SERVE_PORT}" if host else ""


def _status() -> str:
    try:
        result = process.completed(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=15)
    except OSError:
        return ""
    return str(result.stdout) if result.returncode == 0 else ""


def _wait(
    wanted: tuple[tuple[str, str], ...],
    seconds: float,
    status: Callable[[], str],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> bool:
    """Wait until each device itself shows its label: when two swap names, both names are there from the start."""
    deadline = clock() + seconds
    while True:
        seen = seen_labels(status())
        if all(seen.get(device) == label for device, label in wanted):
            return True
        if clock() >= deadline:
            return False
        sleep(5)


def move_address(
    old: Machine,
    new: Machine,
    choice: str,
    log: Log,
    *,
    keep_name_for_old: str = "",
    can_rename: Callable[[], bool] = tailscale_share.can_rename_devices,
    rename: Callable[[str, str], None] = tailscale_share.rename_device,
    status: Callable[[], str] = _status,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    own_node_id: str = "",
    about_to: Callable[[AddressChange], None] = lambda _change: None,
) -> AddressChange:
    """Settle the address for the new home machine ``new``, which ``old`` is replacing.

    ``own_node_id`` is this machine's Tailscale ID, for ``old`` when its row doesn't hold one.
    ``about_to`` gets every rename as if done, before the first: undoing one that never happened changes nothing.
    Raises ``AddressError`` when a rename fails or the new names never show; what was renamed up to
    then is in the error's ``change``, so ``undo_address`` can put it back.
    """
    if choice not in CHOICES:
        raise AddressError("Choose whether to keep the same address.")
    if choice == "target":
        return AddressChange("target", old_dns_name=old.dns_name, new_dns_name=new.dns_name)
    try:
        plan = rename_plan(device_of(old, own_node_id), device_of(new), keep_name_for_old, can_rename())
    except ValueError as exc:
        raise AddressError(str(exc)) from exc
    suffix = old.dns_name.strip(".").partition(".")[2]
    change = AddressChange(
        "keep",
        manual=plan.manual,
        original=tuple((step.device.id, step.device.label) for step in plan.renames[:2]),
        old_dns_name=f"{keep_name_for_old}.{suffix}",
        new_dns_name=old.dns_name.strip("."),
    )
    if plan.manual:
        log("Rename the two machines in Tailscale to keep the same address:")
        for line in plan.steps:
            log(line)
        log(f"Open {ADMIN_PAGE}. Mu3Lab carries on as soon as both new names show.")
        if not _wait(plan.wait_for, WAIT_SECONDS, status, sleep, clock):
            raise AddressError("The machines weren't renamed within 30 minutes, so nothing was moved.", change)
        return change
    about_to(replace(change, done=plan.renames))
    done: list[Rename] = []
    for step in plan.renames:
        log(f"Renaming {step.device.name} to {step.new}.")
        try:
            rename(step.device.id, step.new)
        except tailscale_share.TailscaleError as exc:
            raise AddressError(f"Tailscale wouldn't rename {step.device.name}: {exc}", change) from exc
        done.append(step)
        change = replace(change, done=tuple(done))
    if not _wait(plan.wait_for, API_WAIT_SECONDS, status, sleep, clock):
        raise AddressError("Tailscale hasn't shown the new names yet.", change)
    return change


def undo_address(
    change: AddressChange,
    log: Log,
    *,
    rename: Callable[[str, str], None] = tailscale_share.rename_device,
    status: Callable[[], str] = _status,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Put the names back, newest rename first. Nothing happens for the ``target`` choice.

    A failed rename doesn't stop the others; the error lists what is still wrong, so the
    administrator can fix those by hand.
    """
    if change.choice != "keep":
        return
    if change.manual:
        log(f"Put the machines' names back in Tailscale: {' and '.join(label for _, label in change.original)}.")
        log(f"Open {ADMIN_PAGE}. Mu3Lab carries on as soon as both show.")
        if not _wait(change.original, WAIT_SECONDS, status, sleep, clock):
            raise AddressError("The machines' names weren't put back in Tailscale. Do it by hand.")
        return
    failed = []
    for step in reversed(change.done):
        log(f"Renaming {step.device.name} back to {step.device.label}.")
        try:
            rename(step.device.id, step.device.label)
        except tailscale_share.TailscaleError as exc:
            failed.append(f"{step.device.name} (should be {step.device.label}): {exc}")
    if failed:
        raise AddressError("Some machines kept their new names: " + "; ".join(failed))
    if change.done and not _wait(change.original, API_WAIT_SECONDS, status, sleep, clock):
        raise AddressError("Tailscale hasn't shown the machines' old names again yet.")
