"""Which home is the newest, and the guard against two homes (docs/multi-machine-plan.md, 16.7).

Every move of the home adds one to the home generation. The database records it (``home_epoch``); a
plain file, ``state/home-generation``, holds the same number so the agent can read it without the
database.

The guard runs before the dashboard and the worker start (``ExecStartPre`` in their units). It asks
every other machine's link control port which generation it serves. Only a machine that is home
answers there; when one serves a newer generation, another machine stood in while this one was off,
so this one must not start as home: it **steps down** to an ordinary machine (its own version kept to be
combined with the newer home's, ``own_version``) and the unit doesn't start. When nothing answers,
it starts normally: that is the home coming back while the other machine is off too. Any doubt in the
guard itself also lets it start, so a fault here never keeps a lone home off.

The same question is asked again at the two moments a start-up check misses: while this home runs and its
stand-in stops answering (``give_way``: this machine was cut off the network, not off), and when a computer
that was turned off with Mu3Lab stopped starts again (``rejoin``, from the wake page).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FILE = "home-generation"
DIVERGED = "state.diverged-"
STEP_DOWN_UNIT = "mu3lab-step-down"
ASK_SECONDS = 3.0
NETWORK_WAIT = 60.0  # under systemd's 90 seconds for a unit to start
REJOIN_WAIT = 10 * 60.0
ROOT = Path(__file__).resolve().parents[2]

Log = Callable[[str], None]


def read(state: Path) -> int:
    """The generation this machine last served or followed; 0 when it never recorded one."""
    try:
        return max(0, int((state / FILE).read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return 0


def write(state: Path, generation: int) -> None:
    """Record ``generation`` (never half-written, 0600)."""
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = state / f".{FILE}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(f"{int(generation)}\n")
    os.replace(temporary, state / FILE)


def diverged(root: Path) -> str:
    """The newest folder a step-down kept aside, or ""."""
    found = sorted(entry.name for entry in root.glob(f"{DIVERGED}*") if entry.is_dir())
    return found[-1] if found else ""


# ---------------------------------------------------------------- the check


def _ask(address: str) -> dict[str, Any]:
    from ctl.machines import LINK_CONTROL_PORT
    from ctl.machines.link import GENERATION_PATH

    try:
        with urllib.request.urlopen(f"http://{address}:{LINK_CONTROL_PORT}{GENERATION_PATH}", timeout=ASK_SECONDS) as r:
            value = json.loads(r.read(4096))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def newer_home(
    own_id: str, mine: int, others: list[tuple[str, str]], ask: Callable[[str], dict[str, Any]] = _ask
) -> tuple[str, str, int] | None:
    """(machine id, its tailnet address, generation) of another machine serving a newer generation; None if none. Pure but for ``ask``."""
    if not others:
        return None
    with ThreadPoolExecutor(len(others)) as pool:
        answers = list(pool.map(lambda item: (item, ask(item[1])), others))
    newest: tuple[str, str, int] | None = None
    for (machine_id, address), answer in answers:
        generation = answer.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            continue
        # Two that took over at the same moment reached the same generation: the first id keeps it.
        newer = generation > mine or (generation == mine and machine_id < own_id)
        if newer and answer.get("machine_id") != own_id and (newest is None or generation > newest[2]):
            newest = (machine_id, address, generation)
    return newest


def _ask_stand_in(address: str) -> dict[str, Any]:
    from ctl.machines import AGENT_PORT

    try:
        with urllib.request.urlopen(f"http://{address}:{AGENT_PORT}/stand-in/status", timeout=ASK_SECONDS) as r:
            value = json.loads(r.read(4096))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _others(paths: Any) -> list[dict[str, Any]]:
    from ctl.store.control_state import ControlState

    database = paths.state / "mu3lab.db"
    if not database.is_file():
        return []
    return [row for row in ControlState(database).machines() if row["role"] != "home" and row.get("tailnet_ip")]


def taking_over(paths: Any, ask: Callable[[str], dict[str, Any]] = _ask_stand_in) -> str:
    """The name of a machine that is becoming home at this moment, or "".

    It serves no generation until it is nearly done (``check``), so its agent is asked.
    """
    for row in _others(paths):
        if ask(str(row["tailnet_ip"])).get("taking_over") is True:
            return str(row["name"])
    return ""


def check(paths: Any, ask: Callable[[str], dict[str, Any]] = _ask) -> tuple[str, str, int] | None:
    """The newer home this machine must step down for, or None to start normally."""
    from ctl.store.control_state import ControlState

    database = paths.state / "mu3lab.db"
    if not database.is_file():
        return None
    state = ControlState(database)
    home = state.home_machine()
    others = [
        (str(row["id"]), str(row["tailnet_ip"]))
        for row in state.machines()
        if row["role"] != "home" and row.get("tailnet_ip")
    ]
    mine = max(read(paths.state), int(state.home_epoch()["generation"]))
    return newer_home(str(home["id"]), mine, others, ask)


def _wait_online(paths: Any, seconds: float = NETWORK_WAIT) -> None:
    """After a start the network can come up later than this program: a home with a stand-in waits for it a while."""
    from ctl.engine.service_state import tailnet_online

    if not any(row.get("can_stand_in") for row in _others(paths)):
        return
    deadline = time.monotonic() + seconds
    while not tailnet_online() and time.monotonic() < deadline:
        time.sleep(3)


def give_way(paths: Any) -> bool:
    """While this home runs: step down when another machine serves a newer generation; True when it does."""
    if taking_over(paths):
        return False  # it may still be undone, and then this home is needed: the next look asks again
    newer = check(paths)
    if newer is None:
        return False
    _launch_step_down(newer[2])
    return True


def rejoin(paths: Any, log: Log, seconds: float = REJOIN_WAIT, sleep: Callable[[float], None] = time.sleep) -> bool:
    """This computer started with Mu3Lab turned off: if another machine is home now, become its machine again.

    Waits for the network, and for a takeover that is under way; with no newer home, the wake page stays.
    """
    from ctl.engine.service_state import tailnet_online
    from ctl.machines import address_back

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if tailnet_online() and not taking_over(paths):
            if newer := check(paths):
                step_down(paths, newer[2], log)
                return True
            if address_back.take_back(paths, log, serving=False) != "wait":
                return False  # the wake page answers at the usual address
        sleep(5)
    return False


# ---------------------------------------------------------------- stepping down


def _let_newer_home_in(paths: Any, kit: Path, log: Log) -> None:
    """Allow home's key in from the newer home. The kit did when it was written, but an undone move takes it out."""
    from ctl.machines import join, make_home

    try:
        address = json.loads((kit / "agent.json").read_text(encoding="utf-8"))["home_tailnet_ip"]
        # The saved key, never a new one: the newer home has this same pair.
        key = (join.ssh_dir(paths) / "id_ed25519.pub").read_text(encoding="utf-8")
        make_home.authorize_key(paths, address, key=key)
    except (OSError, ValueError, KeyError) as exc:  # two homes are worse: step down anyway
        log(f"The newer home couldn't be let in to this machine's apps: {exc}")


def _stopped_apps(paths: Any) -> list[dict[str, Any]]:
    """This machine's own apps that were running when Mu3Lab was turned off here, with their chat connectors.

    Not the core (the newer home serves it), nor the links and relays (that home sends them again).
    """
    from ctl import power
    from ctl.catalog.registry import load
    from ctl.machines import core_move

    core = {f"{power.PREFIX}{service.id}" for service in core_move.core_services(load().services)}
    containers = (power.read(paths) or {}).get("containers") or []
    return [
        item
        for item in reversed(containers)
        if (item["rank"] == power.APPS and item["project"] not in core)
        or item["project"].startswith(f"{power.PREFIX}mcp-")
    ]


def _make_kit(paths: Any) -> None:
    """A home that took over before kits were written then has none: make it now, for the newer home that answers."""
    from ctl.machines import registry, standby

    if newer := check(paths):
        standby.write_kit(paths, registry.home(paths), registry.get(newer[0], paths))


def step_down(
    paths: Any,
    generation: int,
    log: Log,
    *,
    finish: Callable[[Any, Log], None] | None = None,
    save: Callable[[Any, Log], None] | None = None,
) -> str:
    """Become an ordinary machine of the newer home: stop the core, keep this machine's own version, take up the kit.

    Returns the folder the state was kept in: ``state.incoming``, from where it can take over again and be
    combined with the newer home's (``own_version``), or, when that couldn't be written, one kept aside. The kit
    (``standby.write_kit``) is the agent settings and token the newer home already knows, so it reaches this
    machine as soon as the agent answers.
    """
    from ctl import power
    from ctl.machines import core_move, make_home, own_version, passphrase, standby
    from ctl.store.secret_file import write_atomic

    kit = paths.state / standby.KIT
    if not (kit / "agent.json").is_file():
        _make_kit(paths)
    if not (kit / "agent.json").is_file():
        raise RuntimeError("This machine can't become an ordinary machine: it has no kit from setting up standing in.")
    log("Another machine served Mu3Lab while this one was off: stepping down.")
    _let_newer_home_in(paths, kit, log)
    apps = _stopped_apps(paths)
    core_move.stop_core(log, paths)
    staged = paths.root / "state.stepping-down"
    shutil.rmtree(staged, ignore_errors=True)
    shutil.copytree(kit, staged)
    staged.chmod(0o700)
    kept = False
    try:
        (save or own_version.save)(paths, log)
        if secret := own_version.takeover_hash(paths):
            write_atomic(staged / passphrase.FILE, (secret + "\n").encode())
        kept = True
    except Exception as exc:  # whatever it was, two homes are worse: step down with the state kept aside
        log(f"This machine's version couldn't be made ready to combine: {exc}")
    folder = paths.root / f"{DIVERGED}{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    os.rename(paths.state, folder)
    folder.chmod(0o700)
    os.rename(staged, paths.state)
    write(paths.state, generation)
    if kept:
        folder = _keep_version(paths, folder, generation, log)
    (finish or make_home._finish_here)(paths, log)
    power.start_levels(apps, log)
    if folder.name == core_move.INCOMING:
        log("This machine's own changes are combined with the other's when both are on.")
    else:
        log(f"This machine's own changes were kept in {folder.name}, not combined.")
    return folder.name


def _keep_version(paths: Any, folder: Path, generation: int, log: Log) -> Path:
    """The state this machine served from waits as its copy to take over from; where it is afterwards."""
    from ctl.machines import core_move, own_version

    try:
        address = json.loads((paths.state / "agent.json").read_text(encoding="utf-8"))["home_tailnet_ip"]
        own_version.become_copy(paths, folder, str(address), generation)
        incoming = paths.root / core_move.INCOMING
        core_move.discard(incoming, log)
        os.rename(folder, incoming)
    except Exception as exc:  # it is still whole, and kept aside
        log(f"This machine's version couldn't be made ready to take over from: {exc}")
        return folder
    return incoming


def _launch_step_down(generation: int) -> None:
    subprocess.run(
        [
            "systemd-run",
            "--user",
            "--collect",
            f"--unit={STEP_DOWN_UNIT}",
            f"--working-directory={ROOT}",
            str(ROOT / ".venv" / "bin" / "python"),
            "-m",
            "ctl.machines.home_guard",
            "step-down",
            str(generation),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )


def main(argv: list[str]) -> int:
    from ctl.host.runtime import RuntimePaths

    parser = argparse.ArgumentParser(description="Make sure only one machine serves Mu3Lab.")
    parser.add_argument("action", choices=("check", "step-down", "rejoin"))
    parser.add_argument("generation", nargs="?", type=int, default=0)
    args = parser.parse_args(argv)
    paths = RuntimePaths()

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    if args.action != "check":
        try:
            if args.action == "rejoin":
                rejoin(paths, log)
            else:
                step_down(paths, args.generation, log)
        except (OSError, RuntimeError) as exc:
            log(f"Stepping down failed: {exc}")
            return 1
        return 0
    try:
        from ctl.machines import become_home

        if become_home.interrupted(paths):
            log("Standing in was interrupted on this machine and is being undone, so it doesn't start as home.")
            return 1
        _wait_online(paths)
        # First: one that is still taking over serves its new generation already, and may yet undo it.
        taking = taking_over(paths)
        newer = None if taking else check(paths)
    except Exception as exc:  # the guard never keeps a lone home off
        log(f"The check for another home couldn't run, so this machine starts as home: {exc}")
        return 0
    if taking:
        # systemd tries again every few seconds: this machine steps down once the other serves, or starts if it gave up.
        log(f"{taking} is taking over Mu3Lab. This machine waits.")
        return 1
    if newer is None:
        try:
            from ctl.machines import address_back

            address_back.take_back(paths, log)
        except Exception as exc:  # the worker looks again
            log(f"Mu3Lab's address couldn't be checked: {exc}")
        return 0
    log(f"Machine {newer[0]} serves Mu3Lab (generation {newer[2]}); this machine steps down instead of starting.")
    _launch_step_down(newer[2])
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
