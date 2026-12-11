"""Translate observations and workflow progress into one user-facing state."""

from __future__ import annotations

from typing import Literal

DisplayState = Literal[
    "running", "stopped", "working", "checking", "not_installed", "needs_setup", "needs_attention", "asleep"
]
WORKING = frozenset({"queued", "installing", "starting", "verifying", "uninstalling", "updating"})
# What an app shows while its machine is away, and why ("{machine}" is the machine's name). The
# app's own observation is from before the machine left, so this wins over it.
_MACHINE_AWAY: dict[str, tuple[DisplayState, str]] = {
    "asleep": ("asleep", "{machine} is asleep."),
    "going_to_sleep": ("asleep", "{machine} is asleep."),
    "waking": ("asleep", "{machine} is waking up."),
    "offline": ("needs_attention", "{machine} isn't answering."),
    # The machine was removed or forgotten: the app's data is only in its backups now.
    "lost": ("needs_attention", "Its machine was removed. Restore it from a backup onto another machine."),
}


def projection(item: dict) -> dict:
    state = str(item.get("state") or "unknown")
    installed = item.get("installation_state") in {"installed", "partial"}
    if state in WORKING:
        display: DisplayState = "working"
    elif state in {"ready", "running"}:
        display = "running"
    elif state in {"checking", "unknown"}:
        display = "checking"
    elif state == "stopped":
        display = "stopped"
    elif state == "setup_required":
        # Installed and stopped until the owner makes a choice; "detail" says what to open.
        display = "needs_setup"
    elif state in {"planned", "not_installed"}:
        display = "not_installed"
    else:
        display = "needs_attention"
    reason = str(item.get("detail") or "")
    if state == "config_required":
        reason = "Complete this app's settings before installing it."
    elif state == "needs_setup" and not (item.get("blocking_check") and reason):
        reason = "Finish this app's setup or sign-in before using it."
    # An app that isn't there, or that a job is working on right now, says so whatever its machine does.
    # An installed one is only unseen when its machine is away, so it never reads as "not installed".
    if display != "working" and (display != "not_installed" or installed):
        display, reason = _machine_away(item) or (display, reason)
    return {"display_state": display, "reason": reason, "installed": bool(installed)}


def _machine_away(item: dict) -> tuple[DisplayState, str] | None:
    """The display and reason for an app whose machine is asleep, waking or not answering.

    None while the machine is on, or when the item names no machine state (one machine, or Mu3Lab
    before it recorded its home machine).
    """
    away = _MACHINE_AWAY.get(str(item.get("machine_state") or ""))
    if away is None:
        return None
    display, reason = away
    return display, reason.format(machine=item.get("machine_name") or "")
