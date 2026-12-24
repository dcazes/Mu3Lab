"""Turn off machine by machine, the apps following a new address, and the wake switches (plan 16.8, 16.9, 16.11).

Machines are rows in a scratch database; Docker, agents and the root helper are fakes.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ctl.host.runtime import RuntimePaths
from ctl.install import join as install_join
from ctl.machines import agent as agent_module
from ctl.machines import power as machine_power
from ctl.machines import readdress, registry, turn_off
from ctl.machines.agent import Agent
from ctl.machines.agent_client import MachineUnreachable
from ctl.store import records
from ctl.store.control_state import ControlState

NOW = "2026-12-10T10:00:00+00:00"


class Case(unittest.TestCase):
    """Big is home; Small can stand in; Box is a plain machine on Wi-Fi."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Big", "big")
        for machine_id, name, facts in (
            ("small", "Small", {"wol": "enabled"}),
            ("box", "Box", {"wol": "none", "wowlan": "enabled"}),
        ):
            self.state.add_machine(machine_id, name, NOW, node_id=f"n-{machine_id}", facts_json=json.dumps(facts))
            self.state.set_machine_state(machine_id, "on", now=NOW)
        self.state.set_machine("small", can_stand_in=1)

    def machines(self) -> list[registry.Machine]:
        return registry.all_machines(self.paths)

    def plan(self, choices: dict[str, str], **settings: object) -> turn_off.Plan:
        return turn_off.plan(choices, self.machines(), {"move_before_turn_off": "always"} | settings)


class Planning(Case):
    def test_home_moves_first_to_a_ready_machine_that_stays_on(self) -> None:
        found = self.plan({"big": "stop", "small": "keep", "box": "sleep"})
        self.assertEqual(found.move_to, "small")
        self.assertEqual(found.steps[0], "Move home to Small first (about a minute)")
        self.assertEqual(found.steps[-1], "Stop Mu3Lab on Big (the computer stays on)")

    def test_ask_offers_the_move_and_never_moves_without_a_yes(self) -> None:
        asked = self.plan({"big": "sleep"}, move_before_turn_off="ask")
        self.assertEqual((asked.move_to, asked.ask_move), ("", "small"))
        yes = turn_off.plan({"big": "sleep"}, self.machines(), {"move_before_turn_off": "ask"}, move_home=True)
        self.assertEqual(yes.move_to, "small")
        never = self.plan({"big": "sleep"}, move_before_turn_off="never")
        self.assertEqual(never.move_to, "")
        self.assertIn("off until Big is on again", never.warnings[0])

    def test_without_a_ready_machine_it_warns_and_suggests_setting_one_up(self) -> None:
        self.state.set_machine("small", can_stand_in=0)
        found = self.plan({"big": "stop"})
        self.assertEqual(found.move_to, "")
        self.assertIn("(Box, Small stay on). Set up Box to stand in to keep it working.", found.warnings[0])

    def test_a_machine_that_wakes_only_by_wifi_sleeps_instead_of_shutting_down(self) -> None:
        found = self.plan({"box": "shutdown"})
        self.assertEqual(found.choices["box"], "sleep")
        self.assertIn("only by Wi-Fi", found.warnings[0])

    def test_everything_off_says_nothing_is_left_to_wake_it(self) -> None:
        found = self.plan({"big": "shutdown", "small": "shutdown", "box": "sleep"})
        self.assertTrue(any("Nothing will be on to wake Mu3Lab" in line for line in found.warnings))

    def test_unknown_machines_choices_and_an_empty_choice_are_refused(self) -> None:
        for choices in ({"nowhere": "stop"}, {"box": "explode"}, {"box": "keep"}):
            with self.subTest(choices=choices), self.assertRaises(turn_off.TurnOffError):
                self.plan(choices)


class Carrying(Case):
    def request(self, choices: dict[str, str], **options):
        with patch("ctl.power.blockers", return_value=[]):
            return turn_off.request(choices, "dak", self.paths, **options)

    def test_moving_first_leaves_the_choices_for_the_new_home(self) -> None:
        moved: list[str] = []
        self.request({"big": "stop", "box": "sleep"}, move=moved.append, launch=lambda: self.fail("no turn-off here"))
        self.assertEqual(moved, ["small"])
        self.assertEqual(records.get(*turn_off.PENDING, self.paths)["after_home"], "small")

    def test_a_move_that_cannot_start_turns_nothing_off(self) -> None:
        from ctl.machines import make_home

        def refuse(target):
            raise make_home.MakeHomeError("Small is busy.")

        with self.assertRaisesRegex(turn_off.TurnOffError, "nothing was turned off"):
            self.request({"big": "stop"}, move=refuse)
        self.assertEqual(records.get(*turn_off.PENDING, self.paths), {})

    def test_without_a_move_the_turn_off_unit_gets_the_choices(self) -> None:
        launched: list[bool] = []
        self.request({"box": "sleep"}, launch=lambda: launched.append(True))
        self.assertEqual(launched, [True])
        self.assertEqual(turn_off.read_choices(self.paths), {"box": "sleep"})
        self.assertIsNone(turn_off.read_choices(self.paths))  # taken once

    def test_the_new_home_carries_out_what_waited_for_it(self) -> None:
        records.put(*turn_off.PENDING, {"choices": {"big": "sleep", "box": "stop"}, "after_home": "big"}, self.paths)
        with patch.object(turn_off, "others", return_value=[]) as others:
            self.assertEqual(turn_off.carry_out_pending(self.paths), "done")
        self.assertEqual(others.call_args.args[0], {"box": "stop"})  # never its own
        self.assertEqual(records.get(*turn_off.PENDING, self.paths), {})

    def test_the_old_home_is_turned_off_only_once_it_has_finished_handing_over(self) -> None:
        """Turned off in the middle, it would start again as neither home nor stand-in."""
        choices = {"choices": {"small": "shutdown"}, "after_home": "big", "from": "small"}
        records.put(*turn_off.PENDING, choices, self.paths)
        self.state.set_home_epoch("big", "move")
        answers: list[object] = [MachineUnreachable("Small", "no answer"), {"handing_over": True}, {}]
        agent = SimpleNamespace(health=Mock(side_effect=answers))
        with patch.object(turn_off, "others", return_value=[]) as others:
            for expected in ("waiting", "waiting", "done"):
                self.assertEqual(turn_off.carry_out_pending(self.paths, client=lambda _m, _p: agent), expected)
                self.assertEqual(others.called, expected == "done")

    def test_an_old_home_that_never_finishes_is_not_waited_for_for_ever(self) -> None:
        choices = {"choices": {"small": "shutdown"}, "after_home": "big", "from": "small"}
        records.put(*turn_off.PENDING, choices, self.paths)
        self.state.set_home_epoch("big", "move")
        agent = SimpleNamespace(health=Mock(return_value={"handing_over": True}))
        late = datetime.now(UTC) + turn_off.FINISH_WAIT
        with patch.object(turn_off, "others", return_value=["Small: no answer"]):
            done = turn_off.carry_out_pending(self.paths, client=lambda _m, _p: agent, now=late)
        self.assertEqual(done, "failed")
        self.assertEqual(records.get(*turn_off.PENDING, self.paths), {})

    def test_the_old_home_leaves_them_alone_while_it_is_still_moving(self) -> None:
        """Its worker runs through the first copy, for minutes: it dropped them, so nothing was turned off (2026-12-24)."""
        from ctl.machines import make_home

        asked = datetime(2026, 12, 24, 8, 22, tzinfo=UTC)
        pending = {"choices": {"big": "stop"}, "after_home": "small", "from": "big", "at": asked.isoformat()}
        records.put(*turn_off.PENDING, pending, self.paths)
        moving, over = {"started_at": asked.isoformat()}, "rolled_back"
        for active, record, minutes, done in (
            (False, {}, 1, "waiting"),  # the move is only just being planned
            (False, {"started_at": "2026-12-01T10:00:00+00:00", "state": over}, 1, "waiting"),  # an earlier move
            (True, moving | {"state": "running"}, 40, "waiting"),
            (False, moving | {"state": over}, 1, "cancelled"),
        ):
            with (
                self.subTest(done=done, active=active),
                patch.object(make_home, "_unit_active", return_value=active),
                patch.object(make_home, "read_record", return_value=record),
                patch("ctl.alerts.checks.turn_off_cancelled"),
            ):
                now = asked + timedelta(minutes=minutes)
                self.assertEqual(turn_off.carry_out_pending(self.paths, now=now), done)
                self.assertEqual(records.get(*turn_off.PENDING, self.paths) == {}, done == "cancelled")

    def test_a_home_the_choices_were_not_meant_for_drops_them_and_says_so(self) -> None:
        records.put(*turn_off.PENDING, {"choices": {"big": "stop"}, "after_home": "small"}, self.paths)
        with patch("ctl.alerts.checks.turn_off_cancelled") as cancelled, patch.object(turn_off, "others") as others:
            self.assertEqual(turn_off.carry_out_pending(self.paths), "cancelled")
        cancelled.assert_called_once()
        others.assert_not_called()

    def test_stop_and_start_mu3lab_start_exactly_what_was_stopped(self) -> None:
        box = registry.get("box", self.paths)
        running = [{"name": "mu3lab-immich-db-1", "level": 1}, {"name": "mu3lab-immich-server-1", "level": 0}]
        stopped: list[str] = []
        turn_off.stop_mu3lab(
            box,
            lambda _line: None,
            self.paths,
            containers=lambda m: running,
            stop=lambda items, log, context: stopped.extend(item["name"] for item in items),
        )
        self.assertTrue(turn_off.stopped_on("box", self.paths))
        started: list[str] = []
        turn_off.start_mu3lab(
            box,
            lambda _line: None,
            self.paths,
            start=lambda items, log, context: started.extend(item["name"] for item in items),
        )
        self.assertEqual(started, ["mu3lab-immich-server-1", "mu3lab-immich-db-1"])
        self.assertFalse(turn_off.stopped_on("box", self.paths))

    def test_shutting_down_records_the_machine_asleep_once_it_is_silent(self) -> None:
        answered = {"up": True}

        class Agent_:
            def __init__(self, machine):
                self.machine = machine

            def power_off(self):
                answered["up"] = False

            def health(self):
                if not answered["up"]:
                    raise machine_power.MachineUnreachable("Small", "gone")
                return {}

        with patch.object(machine_power, "refresh_chat"):
            machine_power.shut_down(
                registry.get("small", self.paths), lambda _l: None, self.paths, client=Agent_, pause=lambda s: None
            )
        self.assertEqual(registry.get("small", self.paths).state, "asleep")


class Readdress(Case):
    def test_the_first_look_only_records_the_address(self) -> None:
        self.assertFalse(readdress.due(self.paths, current=lambda: "mu3lab.t.ts.net"))
        self.assertFalse(readdress.due(self.paths, current=lambda: "mu3lab.t.ts.net"))
        self.assertTrue(readdress.due(self.paths, current=lambda: "small.t.ts.net"))

    def test_only_apps_whose_settings_changed_restart(self) -> None:
        layout = SimpleNamespace(installed={"immich", "wallos"}, where=lambda app: SimpleNamespace(state="on"))
        apps = {
            "immich": SimpleNamespace(manifest=SimpleNamespace(home_only=False, name="Immich")),
            "wallos": SimpleNamespace(manifest=SimpleNamespace(home_only=False, name="Wallos")),
        }
        catalog = SimpleNamespace(catalog=SimpleNamespace(get=apps.get), get=lambda app_id: app_id)

        def render(app, facts, copy_files):
            if app is apps["immich"]:
                folder = self.paths.projects / "immich"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / ".env").write_text(f"HOST={facts.dns_name}\n")

        with (
            patch("ctl.catalog.registry.load", return_value=catalog),
            patch("ctl.engine.machine_layout.gather", return_value=layout),
        ):
            restarted = readdress.run(
                lambda _line: None,
                self.paths,
                render=render,
                start=lambda s, r, log: (True, ""),
                current=lambda: "small.t.ts.net",
            )
        self.assertEqual(restarted, ["immich"])
        self.assertEqual(records.get(*readdress.RENDERED, self.paths)["address"], "small.t.ts.net")


class WakeSwitches(unittest.TestCase):
    def run_helper(self, answers: dict[str, tuple[int, str]]):
        def fake(argv, **_options):
            code, out = answers.get(argv[0], (1, ""))
            return subprocess.CompletedProcess(argv, code, out, "")

        return patch.object(agent_module.subprocess, "run", side_effect=fake)

    def test_with_the_helper_allowed_both_ways_are_reported(self) -> None:
        line = '{"lan": "enabled", "lan_iface": "enp1", "wifi": "supported", "wifi_iface": "wlp2"}'
        with self.run_helper({"sudo": (0, line)}):
            self.assertEqual(
                agent_module.wake_state({}), {"wol": "enabled", "wowlan": "supported", "wake_switch": True}
            )

    def test_without_permission_wifi_is_seen_and_the_cable_is_what_joining_recorded(self) -> None:
        line = '{"lan": "none", "lan_iface": "enp1", "wifi": "supported", "wifi_iface": "wlp2"}'
        with self.run_helper({agent_module.WAKE_HELPER: (0, line)}):
            self.assertEqual(
                agent_module.wake_state({"wol": "enabled"}),
                {"wol": "enabled", "wowlan": "supported", "wake_switch": False},
            )
        with self.run_helper({}):
            self.assertEqual(agent_module.wake_state({}), {"wol": "none", "wowlan": "none", "wake_switch": False})

    def test_a_switch_refused_for_lack_of_permission_says_to_run_the_installer(self) -> None:
        agent = Agent(RuntimePaths(Path(tempfile.mkdtemp())))
        with self.assertRaises(agent_module.BadRequest):  # looked up now: another test reloads the module
            agent.set_wake("bluetooth", True)
        refused = subprocess.CompletedProcess([], 1, "", "sudo: a password is required")
        with (
            patch.object(agent_module.subprocess, "run", return_value=refused),
            self.assertRaisesRegex(agent_module.BadRequest, "install.sh"),
        ):
            agent.set_wake("wifi", True)

    def test_a_home_without_an_ssh_server_gets_one_or_says_what_to_run(self) -> None:
        missing = {"status": "missing", "state": "missing"}
        done = subprocess.CompletedProcess([], 0, "", "")
        refused = subprocess.CompletedProcess([], 1, "", "sudo: a password is required")
        with patch.object(install_join, "check_ssh_server", return_value=missing):
            with patch.object(install_join.subprocess, "run", return_value=done) as run:
                self.assertEqual(install_join.ready_ssh_server(lambda _line: None), "")
            self.assertEqual(run.call_args.args[0], ["sudo", "-n", str(install_join.WAKE_HELPER), "ssh", "on"])
            with patch.object(install_join.subprocess, "run", return_value=refused):
                self.assertIn("sudo apt install openssh-server", install_join.ready_ssh_server(lambda _line: None))
        ready = {"status": "ok", "state": "ready"}
        with (
            patch.object(install_join, "check_ssh_server", return_value=ready),
            patch.object(install_join.subprocess, "run") as run,
        ):
            self.assertEqual(install_join.ready_ssh_server(lambda _line: None), "")
            run.assert_not_called()

    def test_the_permission_names_only_the_helper_and_its_arguments(self) -> None:
        text = install_join.wake_sudoers("dak")
        self.assertIn("dak ALL=(root) NOPASSWD: /usr/local/libexec/mu3lab-wake status, ", text)
        self.assertEqual(text.count("/usr/local/libexec/mu3lab-wake"), len(install_join.WAKE_ARGUMENTS))
        self.assertNotIn("ALL\n", text)


if __name__ == "__main__":
    unittest.main()
