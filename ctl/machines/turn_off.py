"""Turn off, machine by machine (docs/multi-machine-plan.md, 16.11).

An administrator chooses, for each machine that is on: **keep** it on, **stop** Mu3Lab there (its apps
stop, the computer stays on for other programs), put it to **sleep**, or **shut** it **down**.

- ``plan`` says what will happen and warns: nothing left on to wake Mu3Lab, no machine ready to stand
  in, a machine that wakes only by Wi-Fi sleeps instead of shutting down (Wi-Fi can't wake a computer
  that is off).
- ``request`` carries it out. When the home is going off and a machine that can stand in stays on, the
  home moves there first (setting ``move_before_turn_off``): the choices are written into Mu3Lab's
  state, which the move copies, and the new home carries them out once it serves (``carry_out_pending``).
  If the move fails, the old home finds them waiting under the wrong home and drops them: nothing is
  turned off (owner, 2026-12-09). Otherwise the turn-off unit (``ctl.power run-off``) does the other
  machines first, then the home.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.machines.agent_client import AgentClient, MachineUnreachable
from ctl.store import records
from ctl.store.control_state import ControlState

Log = Callable[[str], None]
CHOICES = ("keep", "stop", "sleep", "shutdown")
PENDING = ("power", "pending")  # records: choices waiting for the home to have moved
STOPPED = "power"  # records scope: ``stopped:<machine>`` lists what Stop Mu3Lab stopped there
FINISH_WAIT = timedelta(minutes=30)  # how long the old home gets to finish handing over before it is turned off
PLAN_WAIT = timedelta(minutes=5)  # how long the move home was asked to make may take to start
CHOICES_FILE = "power-choices.json"  # in state/: what the turn-off unit carries out


class TurnOffError(RuntimeError):
    """The choices can't be carried out; the message is safe to show."""


@dataclass
class Plan:
    steps: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    choices: dict[str, str] = field(default_factory=dict)  # as they will be carried out
    move_to: str = ""  # the machine home moves to first
    ask_move: str = ""  # with "ask": the machine it could move to, if the person says so


def wakes_by(machine: registry.Machine) -> tuple[bool, bool]:
    """(by cable, by Wi-Fi): what the machine reported it can be woken with."""
    facts = json.loads(machine.facts_json or "{}") if machine.facts_json else {}
    facts = facts if isinstance(facts, dict) else {}
    return facts.get("wol") in {"supported", "enabled"}, facts.get("wowlan") in {"supported", "enabled"}


def plan(
    choices: Mapping[str, str],
    machines: list[registry.Machine],
    settings: Mapping[str, Any],
    *,
    move_home: bool = False,
) -> Plan:
    """What the choices would do, with warnings (pure). ``TurnOffError`` names a choice that can't be."""
    by_id = {machine.id: machine for machine in machines}
    found = Plan()
    for machine_id, choice in choices.items():
        machine = by_id.get(machine_id)
        if machine is None or choice not in CHOICES:
            raise TurnOffError("That isn't a choice for one of your machines.")
        if choice != "keep" and machine.state != "on":
            raise TurnOffError(f"{machine.name} isn't on.")
        cable, wifi = wakes_by(machine)
        if choice == "shutdown" and wifi and not cable:
            found.warnings.append(
                f"{machine.name} wakes only by Wi-Fi, which can't wake a computer that is off: it sleeps instead."
            )
            choice = "sleep"
        elif choice == "shutdown" and not cable:
            found.warnings.append(f"Once {machine.name} is off, only its power button turns it on.")
        found.choices[machine_id] = choice
    home = next(machine for machine in machines if machine.is_home)
    going = found.choices.get(home.id, "keep") != "keep"
    staying = [m for m in machines if m.state == "on" and found.choices.get(m.id, "keep") == "keep" and not m.is_home]
    ready = next((m for m in staying if m.can_stand_in), None)
    if going and ready is not None:
        setting = settings.get("move_before_turn_off", "always")
        if setting == "always" or (setting == "ask" and move_home):
            found.move_to = ready.id
        elif setting == "ask":
            found.ask_move = ready.id
    if going and not found.move_to:
        if staying:
            names = ", ".join(m.name for m in staying)
            tip = f" Set up {staying[0].name} to stand in to keep it working." if ready is None else ""
            found.warnings.append(
                f"The dashboard, sign-in and the vault are off until {home.name} is on again ({names} {'stays' if len(staying) == 1 else 'stay'} on).{tip}"
            )
        if not staying:
            found.warnings.append(
                "Nothing will be on to wake Mu3Lab. From outside the home, you'll need your router's wake "
                "feature or someone at home."
            )
    words = {
        "stop": "Stop Mu3Lab on {name} (the computer stays on)",
        "sleep": "Put {name} to sleep",
        "shutdown": "Shut {name} down",
    }
    if found.move_to:
        found.steps.append(f"Move home to {by_id[found.move_to].name} first (about a minute)")
    for machine in sorted(machines, key=lambda m: m.is_home):  # the home last
        choice = found.choices.get(machine.id, "keep")
        if choice != "keep":
            found.steps.append(words[choice].format(name=machine.name))
    if not found.steps:
        raise TurnOffError("Nothing is chosen to turn off.")
    return found


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def request(
    choices: Mapping[str, str],
    actor: str,
    paths: RuntimePaths = RuntimePaths(),
    *,
    move_home: bool = False,
    move: Callable[[str], object] | None = None,
    launch: Callable[[], None] | None = None,
) -> Plan:
    """Check the choices against a fresh plan and start: the move home first, or the turn-off unit."""
    from ctl import power
    from ctl.machines import make_home
    from ctl.store.secret_file import write_atomic

    state = ControlState.runtime(paths)
    if state is None:
        raise TurnOffError("Mu3Lab isn't set up on this computer.")
    if problems := power.blockers():
        raise TurnOffError(problems[0])
    found = plan(choices, registry.all_machines(paths), state.home_settings(), move_home=move_home)
    if found.move_to:
        home = registry.home(paths)
        records.put(
            *PENDING,
            {"choices": found.choices, "after_home": found.move_to, "from": home.id, "by": actor, "at": _now()},
            paths,
        )
        try:
            (move or (lambda target: make_home.request(target, make_home.Choices(), actor, paths=paths)))(found.move_to)
        except make_home.MakeHomeError as exc:
            records.delete(*PENDING, paths)
            raise TurnOffError(f"Home couldn't move first, so nothing was turned off: {exc}") from exc
        return found
    write_atomic(paths.state / CHOICES_FILE, json.dumps(found.choices).encode())
    (launch or (lambda: power.launch("off", paths)))()
    return found


# ---------------------------------------------------------------- carrying out, machine by machine


def read_choices(paths: RuntimePaths) -> dict[str, str] | None:
    """The choices the turn-off unit carries out, taken once; None for a plain Turn off (everything)."""
    path = paths.state / CHOICES_FILE
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        path.unlink(missing_ok=True)
    return {str(k): str(v) for k, v in value.items() if v in CHOICES} if isinstance(value, dict) else None


def others(choices: Mapping[str, str], log: Log, paths: RuntimePaths = RuntimePaths()) -> list[str]:
    """Carry out the choices for every machine but home, one at a time; returns sentences of what failed."""
    from ctl.machines import power as machine_power

    failed: list[str] = []
    for machine in registry.all_machines(paths):
        choice = choices.get(machine.id, "keep")
        if machine.is_home or choice == "keep":
            continue
        try:
            if choice == "stop":
                stop_mu3lab(machine, log, paths)
            elif choice == "sleep":
                machine_power.sleep(machine, log, paths)
            else:
                machine_power.shut_down(machine, log, paths)
        except Exception as exc:  # the rest is still carried out; the failure is reported
            log(f"{machine.name}: {exc}")
            failed.append(f"{machine.name}: {exc}")
    return failed


def _handing_over(
    pending: Mapping[str, Any],
    state: ControlState,
    paths: RuntimePaths,
    client: Callable[[registry.Machine, RuntimePaths], AgentClient],
    now: datetime,
) -> bool:
    """Whether the old home, about to be turned off, is still finishing the move (or can't say yet).

    Turned off in the middle, it would start again as neither a home nor a machine that can stand in.
    """
    old = str(pending.get("from") or "")
    if (pending.get("choices") or {}).get(old, "keep") == "keep":
        return False
    if now - datetime.fromisoformat(state.home_epoch()["since"]) >= FINISH_WAIT:
        return False
    try:
        return bool(client(registry.get(old, paths), paths).health().get("handing_over"))
    except MachineUnreachable:
        return True


def _still_moving(pending: Mapping[str, Any], paths: RuntimePaths, now: datetime) -> bool:
    """On the old home, whose worker runs until the last copy: whether the move this waits for may still happen."""
    from ctl.machines import make_home

    if make_home._unit_active():
        return True
    asked, record = str(pending.get("at") or ""), make_home.read_record(paths)
    if not asked or (record.get("state") in {"failed", "rolled_back"} and str(record.get("started_at")) >= asked):
        return False
    return now - datetime.fromisoformat(asked) < PLAN_WAIT


def carry_out_pending(
    paths: RuntimePaths = RuntimePaths(),
    log: Log = lambda _line: None,
    *,
    client: Callable[[registry.Machine, RuntimePaths], AgentClient] = AgentClient,
    now: datetime | None = None,
) -> str:
    """On the home: choices a turn-off left for after its move. Returns what was done ("" for nothing,
    "waiting" while the move goes on or the old home finishes it: the next look tries again).

    Only the home they were meant for carries them out; any other home (the move failed and the old
    home is back) drops them and says so.
    """
    from ctl.alerts import checks

    pending = records.get(*PENDING, paths)
    if not pending:
        return ""
    home, state, now = registry.home(paths), ControlState.runtime(paths), now or datetime.now(UTC)
    meant = pending.get("after_home") == home.id
    if _handing_over(pending, state, paths, client, now) if meant and state else _still_moving(pending, paths, now):
        return "waiting"
    records.delete(*PENDING, paths)
    if not meant:
        checks.turn_off_cancelled(home.name, paths)
        return "cancelled"
    choices = {str(k): str(v) for k, v in (pending.get("choices") or {}).items() if v in CHOICES}
    choices.pop(home.id, None)
    failed = others(choices, log, paths)
    return "failed" if failed else "done"


# ---------------------------------------------------------------- Stop Mu3Lab on another machine


def _context_lines(machine: registry.Machine) -> list[dict[str, Any]]:
    from ctl import power

    return power.running_containers(context=machine.context)


def stop_mu3lab(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    containers: Callable[[registry.Machine], list[dict[str, Any]]] = _context_lines,
    stop: Callable[..., None] | None = None,
) -> int:
    """Stop every Mu3Lab container on ``machine`` (its computer and agent stay on); returns how many.

    What was stopped is written down first, so Start Mu3Lab starts exactly that.
    """
    from ctl import power

    found = containers(machine)
    earlier = records.get(STOPPED, f"stopped:{machine.id}", paths).get("containers") or []
    names = {item["name"] for item in found}
    keep = [item for item in earlier if item.get("name") not in names]
    records.put(STOPPED, f"stopped:{machine.id}", {"containers": [*found, *keep], "at": _now()}, paths)
    log(f"Stopping Mu3Lab on {machine.name}.")
    (stop or power.stop_batches)(found, log, context=machine.context)
    return len(found)


def start_mu3lab(
    machine: registry.Machine,
    log: Log,
    paths: RuntimePaths = RuntimePaths(),
    *,
    start: Callable[..., None] | None = None,
) -> int:
    """Start again what Stop Mu3Lab stopped on ``machine``; returns how many."""
    from ctl import power

    stopped = records.get(STOPPED, f"stopped:{machine.id}", paths).get("containers") or []
    if not stopped:
        return 0
    log(f"Starting Mu3Lab on {machine.name}.")
    (start or power.start_levels)(list(reversed(stopped)), log, context=machine.context)
    records.delete(STOPPED, f"stopped:{machine.id}", paths)
    return len(stopped)


def stopped_on(machine_id: str, paths: RuntimePaths = RuntimePaths()) -> bool:
    return bool(records.get(STOPPED, f"stopped:{machine_id}", paths).get("containers"))
