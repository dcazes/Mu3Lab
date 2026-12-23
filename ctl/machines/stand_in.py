"""Standing in for the home machine while it is off (docs/multi-machine-plan.md, 16.7).

Runs on the stand-in machine (``python -m ctl.machines.stand_in run``, unit ``mu3lab-stand-in``), started
by its agent: from its page once an administrator typed the takeover passphrase, or by itself when that is
switched on and the home is surely off (``Agent.consider_standing_in``). The home is silent, so
nothing comes from it: everything the new home's ``start`` needs is read from the standby copy
(``state.incoming``), which carries the home's own entry, the token of the agent it runs once it steps
down (``standby.write_kit``) and its SSH key. ``become_home.start`` then does what a Move home does,
with three differences its ``stand_in`` flag makes: the silent home's name is taken here, the
databases come from the copy's dumps, and the silent home is left "offline" until it answers again.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.machines import become_home, core_move, home_guard
from ctl.store.control_state import ControlState
from ctl.store.secret_file import write_atomic
from ctl.store.secrets import SecretStore

ROOT = Path(__file__).resolve().parents[2]
UNIT = "mu3lab-stand-in"
_OLD_COLUMNS = ("node_id", "tailnet_ip", "dns_name", "ssh_user", "lan_ip", "lan_mac", "lan_iface", "lan_cidr")


class StandInError(RuntimeError):
    """Standing in can't start; the message is safe to show on the page."""


def _incoming(paths: RuntimePaths) -> Path:
    return paths.root / core_move.INCOMING


def copy_time(paths: RuntimePaths) -> float | None:
    """When the copy was last refreshed (its database's change time); None when there is no copy."""
    try:
        return (_incoming(paths) / "mu3lab.db").stat().st_mtime
    except OSError:
        return None


def copy_facts(paths: RuntimePaths) -> dict[str, Any]:
    """What the page needs from the copy: the home's name and addresses, and how long it must be silent."""
    from ctl.machines.agent import _PathsWithState

    incoming = _incoming(paths)
    if not (incoming / "mu3lab.db").is_file():
        return {}
    state = ControlState(incoming / "mu3lab.db")
    home = state.home_machine()
    store = SecretStore(_PathsWithState(paths.root, incoming))
    return {
        "home_id": str(home["id"]),
        "home_name": str(home["name"]),
        "home_lan_ip": str(home.get("lan_ip") or _facts(home).get("lan", {}).get("ip") or ""),
        "home_dns_name": str(home.get("dns_name") or ""),
        "others": {str(row["id"]): str(row["tailnet_ip"]) for row in state.machines() if row.get("tailnet_ip")},
        "home_node_id": str(home.get("node_id") or ""),
        "silent_minutes": int(state.home_settings()["stand_in_after_minutes"]),
        "automatic": state.home_settings()["stand_in_start"] == "auto",
        "generation": int(state.home_epoch()["generation"]),
        # Without the silent home's Tailscale ID its name can't be taken over (become_home._stand_in_address).
        "can_rename": _can_rename(store) and bool(home.get("node_id")),
    }


def _can_rename(store: SecretStore) -> bool:
    from ctl.sharing import tailscale_share

    saved = store.get(tailscale_share.SCOPE, tailscale_share.NAME)
    return tailscale_share.may_rename(saved)


def _facts(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(row.get("facts_json") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def build_input(paths: RuntimePaths) -> dict[str, Any]:
    """``become_home.start``'s input, from the copy alone."""
    from ctl.machines.agent import _PathsWithState

    incoming = _incoming(paths)
    if not (incoming / "mu3lab.db").is_file():
        raise StandInError("This machine has no copy of Mu3Lab's core to start from.")
    state = ControlState(incoming / "mu3lab.db")
    home = state.home_machine()
    store = SecretStore(_PathsWithState(paths.root, incoming))
    scope = f"machine:{home['id']}"
    token, host_key = store.get(scope, "agent_token"), store.get(scope, "ssh_host_key")
    if not isinstance(token, str) or not token or not isinstance(host_key, str) or not host_key:
        raise StandInError(
            f"The copy is from before {home['name']} could be reached as an ordinary machine. "
            "Refresh the copy once it is back, then try again."
        )
    facts = _facts(home)
    found = facts.get("lan")
    lan: dict[str, Any] = found if isinstance(found, dict) else {}
    fields = {column: home.get(column) or "" for column in _OLD_COLUMNS}
    fields.update(
        {
            "ssh_user": fields["ssh_user"] or str(facts.get("ssh_user") or ""),
            "lan_ip": fields["lan_ip"] or str(lan.get("ip") or ""),
            "lan_mac": fields["lan_mac"] or str(lan.get("mac") or ""),
            "lan_iface": fields["lan_iface"] or str(lan.get("iface") or ""),
            "lan_cidr": fields["lan_cidr"] or str(lan.get("cidr") or ""),
            "facts_json": home.get("facts_json") or "{}",
            "agent_version": str(facts.get("version") or ""),
        }
    )
    if not fields["tailnet_ip"]:
        fields["tailnet_ip"] = str(facts.get("tailnet_ip") or "")
    placed = set(state.placements())
    # The silent home's projects can't be looked at: its recorded installations name its apps.
    with state._connect() as conn:
        recorded = [row["service_id"] for row in conn.execute("SELECT service_id FROM service_installations")]
    stayed = sorted(app for app in recorded if app not in placed and not _home_only(app))
    return {
        "old_home": {
            "id": str(home["id"]),
            "fields": fields,
            "agent_token": token,
            "ssh_host_key": host_key,
            "link_token": "",
        },
        "stayed": stayed,
        "address": {"choice": "target", "old_dns_name": "", "new_dns_name": ""},  # settled by its own step
        "backup": {},
        "generation": int(state.home_epoch()["generation"]) + 1,
        "usual": False,
        # Each stands in for the other from now on: whichever is on serves (plan 16.16).
        "old_stands_in": True,
        "stand_in": True,
        "matched_at": _matched_at(paths),
    }


def _matched_at(paths: RuntimePaths) -> str:
    """When the two machines last held the same: when the copy came, or what this machine's own version says."""
    from ctl.machines import own_version

    if told := own_version.about(_incoming(paths)):
        return str(told.get("matched_at") or "")
    copied = copy_time(paths)
    return datetime.fromtimestamp(copied, UTC).isoformat(timespec="seconds") if copied else ""


def _home_only(app_id: str) -> bool:
    from ctl.catalog.registry import load

    try:
        return load().get(app_id).manifest.home_only
    except (KeyError, LookupError, ValueError):
        return False


def _getting_ready(paths: RuntimePaths) -> None:
    words = "Getting ready."
    become_home.write_record(
        paths, action="start", state="running", step="queued", detail=words, error="", cause="", address=""
    )


def launch(paths: RuntimePaths, *, automatic: bool = False) -> None:
    """Start standing in as its own unit, which outlives the page's request and the agent."""
    argv = [
        "systemd-run",
        "--user",
        "--collect",
        f"--unit={UNIT}",
        f"--working-directory={ROOT}",
        f"--setenv=MU3LAB_RUNTIME_ROOT={paths.root}",
        str(ROOT / ".venv" / "bin" / "python"),
        "-m",
        "ctl.machines.stand_in",
        "run",
        *(["--automatic"] if automatic else []),
    ]
    # Before it starts: the page follows this record, and must not read the end of an earlier run in it.
    before = become_home.read_record(paths)
    _getting_ready(paths)
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        write_atomic(paths.state / become_home.RECORD, json.dumps(before, indent=2).encode())
        raise
    if result.returncode:
        write_atomic(paths.state / become_home.RECORD, json.dumps(before, indent=2).encode())
        said = (result.stdout + result.stderr).strip()[-200:]
        raise StandInError("This machine is already standing in." if "already" in said.lower() else said)


def run(paths: RuntimePaths, log: Any, *, automatic: bool = False) -> None:
    """Stand in: everything ``become_home.start`` does, from the copy; a failure puts this machine back."""
    _getting_ready(paths)
    try:
        data = build_input(paths) | {"automatic": automatic}
    except StandInError as exc:
        become_home.write_record(paths, state="failed", error=str(exc))
        raise
    try:
        become_home.start(paths, data, log)
    except Exception:
        become_home.abort(paths, log)
        raise
    home_guard.write(paths.state, data["generation"])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Stand in for the home machine while it is off.")
    parser.add_argument("action", choices=("run",))
    parser.add_argument("--automatic", action="store_true", help="nobody asked: only with the home's address")
    args = parser.parse_args(argv)

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    try:
        run(RuntimePaths(), log, automatic=args.automatic)
    except (StandInError, become_home.BecomeHomeError) as exc:
        log(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
