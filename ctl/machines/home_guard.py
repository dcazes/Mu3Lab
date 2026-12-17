"""Which home is the newest, and the guard against two homes (docs/multi-machine-plan.md, 16.7).

Every move of the home adds one to the home generation. The database records it (``home_epoch``); a
plain file, ``state/home-generation``, holds the same number so the agent can read it without the
database.

The guard runs before the dashboard and the worker start (``ExecStartPre`` in their units). It asks
every other machine's link control port which generation it serves. Only a machine that is home
answers there; when one serves a newer generation, another machine stood in while this one was off,
so this one must not start as home: it **steps down** to an ordinary machine (its own state kept
aside as ``state.diverged-<time>``, never merged) and the unit doesn't start. When nothing answers,
it starts normally: that is the home coming back while the other machine is off too. Any doubt in the
guard itself also lets it start, so a fault here never keeps a lone home off.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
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
        if generation > mine and answer.get("machine_id") != own_id and (newest is None or generation > newest[2]):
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


# ---------------------------------------------------------------- stepping down


def step_down(paths: Any, generation: int, log: Log, *, finish: Callable[[Any, Log], None] | None = None) -> str:
    """Become an ordinary machine of the newer home: stop the core, keep this state aside, take up the kit.

    Returns the folder the state was kept in. The kit (``standby.write_kit``) is the agent settings
    and token the newer home already knows, so it reaches this machine as soon as the agent answers.
    """
    from ctl.machines import core_move, make_home, standby

    kit = paths.state / standby.KIT
    if not (kit / "agent.json").is_file():
        raise RuntimeError("This machine can't become an ordinary machine: it has no kit from setting up standing in.")
    log("Another machine served Mu3Lab while this one was off: stepping down.")
    core_move.stop_core(log, paths)
    staged = paths.root / "state.stepping-down"
    shutil.rmtree(staged, ignore_errors=True)
    shutil.copytree(kit, staged)
    staged.chmod(0o700)
    folder = paths.root / f"{DIVERGED}{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}"
    os.rename(paths.state, folder)
    folder.chmod(0o700)
    os.rename(staged, paths.state)
    write(paths.state, generation)
    (finish or make_home._finish_here)(paths, log)
    log(f"This machine's own changes were kept in {folder.name}, not merged.")
    return folder.name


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
    parser.add_argument("action", choices=("check", "step-down"))
    parser.add_argument("generation", nargs="?", type=int, default=0)
    args = parser.parse_args(argv)
    paths = RuntimePaths()

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    if args.action == "step-down":
        try:
            step_down(paths, args.generation, log)
        except (OSError, RuntimeError) as exc:
            log(f"Stepping down failed: {exc}")
            return 1
        return 0
    try:
        newer = check(paths)
        taking = "" if newer else taking_over(paths)
    except Exception as exc:  # the guard never keeps a lone home off
        log(f"The check for another home couldn't run, so this machine starts as home: {exc}")
        return 0
    if taking:
        # systemd tries again every few seconds: this machine steps down once the other serves, or starts if it gave up.
        log(f"{taking} is taking over Mu3Lab. This machine waits.")
        return 1
    if newer is None:
        return 0
    log(f"Machine {newer[0]} serves Mu3Lab (generation {newer[2]}); this machine steps down instead of starting.")
    _launch_step_down(newer[2])
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
