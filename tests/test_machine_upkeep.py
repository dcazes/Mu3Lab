"""Keeping an eye on other machines: state changes from health checks, reports every 5 minutes (plan 8.7)."""

from __future__ import annotations

import contextlib
import tempfile
import threading
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import jobs, registry, standby, upkeep
from ctl.machines.agent_client import MachineUnreachable
from ctl.store import records
from ctl.store.control_state import ControlState


class FakeAgent:
    """Stands in for ``AgentClient``: answers or fails as told, and counts its questions."""

    def __init__(self, machine: registry.Machine, up: dict[str, bool], asked: list[str]) -> None:
        self.machine, self.up, self.asked = machine, up, asked

    booted = ""
    lan: ClassVar[dict] = {}
    facts_seen: ClassVar[dict] = {}
    handing_over = False

    def health(self) -> dict:
        self.asked.append(f"health:{self.machine.id}")
        if not self.up.get(self.machine.id, True):
            raise MachineUnreachable(self.machine.name, "timed out")
        return {"ok": True, "booted_at": FakeAgent.booted, "lan": FakeAgent.lan, "handing_over": FakeAgent.handing_over}

    def facts(self) -> dict:
        self.asked.append(f"facts:{self.machine.id}")
        return dict(FakeAgent.facts_seen)

    def system(self) -> dict:
        self.asked.append(f"system:{self.machine.id}")
        return {"ok": True, "cpu_percent": 12.5}


class UpkeepTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.up: dict[str, bool] = {}
        self.asked: list[str] = []
        self.memory = upkeep.Memory()
        self.time = 1000.0

    def add(self, machine_id: str, state: str) -> None:
        now = registry.now()
        self.state.add_machine(machine_id, machine_id.title(), now, node_id=machine_id)
        self.state.set_machine_state(machine_id, state, now=now)

    def look(self) -> int:
        return upkeep.run_once(
            self.memory, self.paths, client=lambda m: FakeAgent(m, self.up, self.asked), clock=lambda: self.time
        )

    def state_of(self, machine_id: str) -> str:
        return registry.get(machine_id, self.paths).state

    def test_the_usual_home_can_take_over_again_after_a_machine_that_stood_in_before(self) -> None:
        self.add("box", "on")
        self.state.set_preferred_home("box")
        self.state.set_home_epoch("home", "stand_in")
        with patch.object(standby, "write_kit") as kit:
            self.look()
            self.assertTrue(registry.get("box", self.paths).can_stand_in)
            self.state.set_machine("box", can_stand_in=0)  # an administrator's choice afterwards stays
            self.look()
        self.assertFalse(registry.get("box", self.paths).can_stand_in)
        kit.assert_called_once()

    def test_after_a_deliberate_move_nobody_is_set_up_to_stand_in(self) -> None:
        self.add("box", "on")
        self.state.set_preferred_home("box")
        self.state.set_home_epoch("home", "move")
        self.look()
        self.assertFalse(registry.get("box", self.paths).can_stand_in)

    def test_nothing_is_asked_when_home_is_the_only_machine(self) -> None:
        self.assertEqual(self.look(), 0)
        self.assertEqual(self.asked, [])

    def test_home_records_its_own_hardware_once_there_are_two_machines(self) -> None:
        facts = lambda: {"cpu_model": "Ryzen", "cores": 8, "ssh_host_key": "ssh-ed25519 AAA"}  # noqa: E731
        upkeep.record_home_facts(self.paths, facts, lambda: "nHOME")
        self.assertEqual(registry.home(self.paths).facts.cpu_model, "")
        self.add("box", "on")
        upkeep.record_home_facts(self.paths, facts, lambda: "nHOME")
        upkeep.record_home_facts(self.paths, facts, lambda: "")  # Tailscale wasn't up yet: the ID stays
        home = registry.home(self.paths)
        self.assertEqual(home.node_id, "nHOME")
        self.assertEqual((home.facts.cpu_model, home.facts.cores), ("Ryzen", 8))
        self.assertNotIn("ssh_host_key", home.facts_json)

    def addresses(self, machine_id: str) -> tuple[str, str, str, str]:
        machine = registry.get(machine_id, self.paths)
        return machine.lan_ip, machine.lan_mac, machine.lan_iface, machine.lan_cidr

    def test_homes_address_follows_the_router_and_stays_while_the_network_is_down(self) -> None:
        old = {"ip": "192.168.68.71", "mac": "02:00:00:00:00:01", "iface": "eth0", "cidr": "192.168.68.0/24"}
        new = {"ip": "192.168.68.72", "mac": "02:00:00:00:00:02", "iface": "wlan0", "cidr": "192.168.68.0/22"}
        upkeep.record_home_address(self.paths, lambda: old)
        self.assertEqual(self.addresses("home"), ("", "", "", ""))  # one machine: nobody looks for home
        self.add("box", "on")
        upkeep.record_home_address(self.paths, lambda: old)
        self.assertEqual(self.addresses("home"), tuple(old.values()))
        upkeep.record_home_address(self.paths, lambda: new)
        self.assertEqual(self.addresses("home"), tuple(new.values()))
        upkeep.record_home_address(self.paths, lambda: dict.fromkeys(new, ""))
        self.assertEqual(self.addresses("home"), tuple(new.values()))

    def test_the_worker_looks_at_homes_address_on_every_pass(self) -> None:
        self.add("box", "on")
        passes: list[int] = []

        class Stopping(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                passes.append(1)
                if len(passes) == 3:
                    self.set()
                return self.is_set()

        quiet = ("send_links", "record_home_facts", "keep_link_right", "wake_for_backups", "run_once")
        with contextlib.ExitStack() as stack:
            for name in quiet:
                stack.enter_context(patch.object(upkeep, name))
            for module, name in ((standby, "tick"), (upkeep.hand_back, "tick"), (upkeep.turn_off, "carry_out_pending")):
                stack.enter_context(patch.object(module, name))
            stack.enter_context(patch.object(upkeep.readdress, "due", return_value=False))
            stack.enter_context(patch.object(upkeep, "RuntimePaths", lambda: self.paths))
            looked = stack.enter_context(patch.object(upkeep, "record_home_address"))
            upkeep.start(Stopping()).join(10)
        self.assertEqual(looked.call_count, 3)

    def test_nothing_is_copied_to_an_old_home_that_is_still_finishing_the_move(self) -> None:
        """A copy would land in the folder it is putting its own in, and is for nothing when it is turned off next."""
        self.add("box", "on")
        self.addCleanup(setattr, FakeAgent, "handing_over", False)
        FakeAgent.handing_over = True
        self.look()
        self.assertEqual(self.memory.handing_over, {"box"})
        FakeAgent.handing_over = False
        self.look()
        self.assertEqual(self.memory.handing_over, set())
        for turned_off, copies in (("waiting", 0), ("", 1)):
            with (
                patch.object(upkeep.turn_off, "carry_out_pending", return_value=turned_off),
                patch.object(standby, "tick") as tick,
                patch.object(upkeep.hand_back, "tick") as back,
            ):
                upkeep.after_a_move(upkeep.Memory(handing_over={"box"}))
            self.assertEqual((tick.call_count, back.call_count), (copies, copies))
        self.assertEqual(tick.call_args.kwargs["skip"], {"box"})

    def test_another_machines_address_follows_the_router_too(self) -> None:
        self.add("box", "on")
        self.state.set_machine("box", lan_ip="192.168.68.50", lan_mac="02:00:00:00:00:03", lan_cidr="192.168.68.0/24")
        self.addCleanup(setattr, FakeAgent, "lan", {})
        FakeAgent.lan = {"ip": "192.168.68.51", "mac": "02:00:00:00:00:03", "iface": "eth0", "cidr": "192.168.68.0/24"}
        self.look()
        self.assertEqual(self.addresses("box"), tuple(FakeAgent.lan.values()))
        for nothing in (dict.fromkeys(FakeAgent.lan, ""), None):  # no network yet; an agent that doesn't say
            before, FakeAgent.lan = self.addresses("box"), nothing
            self.look()
            self.assertEqual(self.addresses("box"), before)

    def test_its_hardware_is_read_again_after_each_start(self) -> None:
        # A graphics driver installed and the machine restarted: its card now shows (Jellyfin, Ollama).
        self.add("box", "on")
        self.addCleanup(setattr, FakeAgent, "booted", "")
        FakeAgent.booted, FakeAgent.facts_seen = "2026-12-08T10:00:00+00:00", {"gpu_kind": "cpu"}
        self.look()
        self.look()
        self.assertEqual(self.asked.count("facts:box"), 1)
        FakeAgent.booted, FakeAgent.facts_seen = (
            "2026-12-08T12:00:00+00:00",
            {"gpu_kind": "nvidia", "ssh_host_key": "k"},
        )
        self.look()
        box = registry.get("box", self.paths)
        self.assertEqual(box.facts.gpu_kind, "nvidia")
        self.assertNotIn("ssh_host_key", box.facts_json)

    def test_an_answer_records_when_the_machine_was_seen(self) -> None:
        self.add("box", "on")
        self.look()
        self.assertIsNotNone(registry.get("box", self.paths).last_seen)

    def test_it_goes_offline_after_three_misses_in_a_row_and_not_before(self) -> None:
        self.add("box", "on")
        self.up["box"] = False
        self.look()
        self.look()
        self.assertEqual(self.state_of("box"), "on")
        self.look()
        self.assertEqual(self.state_of("box"), "offline")

    def test_an_answer_between_misses_starts_the_count_again(self) -> None:
        self.add("box", "on")
        for answering in (False, False, True, False, False):
            self.up["box"] = answering
            self.look()
        self.assertEqual(self.state_of("box"), "on")

    def test_a_waking_or_offline_machine_that_answers_is_on(self) -> None:
        for state in ("waking", "offline", "asleep"):
            with self.subTest(state):
                self.add(state, state)
                self.look()
                self.assertEqual(self.state_of(state), "on")

    def test_a_machine_that_was_offline_gets_its_link_and_relay_again(self) -> None:
        self.add("box", "offline")
        self.state.set_machine("box", tailnet_ip="100.64.0.9")
        self.up["box"] = True
        self.look()
        self.assertTrue(self.memory.returned)
        sent: list[str] = []
        with (
            patch.object(upkeep.link, "refresh_all", lambda *_a, **options: sent.append(f"links {options['resend']}")),
            patch.object(upkeep.tailnet_relay, "ensure", lambda machine, *_a: sent.append(f"relay {machine.id}")),
        ):
            upkeep.send_links(paths=self.paths)
        self.assertEqual(sent, ["links True", "relay box"])

    def test_a_stand_in_that_used_up_its_copy_is_due_a_new_one(self) -> None:
        self.add("box", "on")
        stamp = registry.now()
        self.state.set_machine("box", can_stand_in=1, standby_copy_at=stamp, standby_copy_fingerprint="same")
        records.put(*standby.LOOKED, {"at": {"box": stamp, "other": stamp}, "fingerprint": "same"}, self.paths)
        self.look()  # an older version says nothing about its copy
        self.assertEqual(registry.get("box", self.paths).standby_copy_fingerprint, "same")
        with patch.object(FakeAgent, "health", lambda _self: {"ok": True, "booted_at": "", "copy": False}):
            self.look()
        box = registry.get("box", self.paths)
        self.assertEqual((box.standby_copy_at, box.standby_copy_fingerprint), (None, None))
        self.assertEqual(records.get(*standby.LOOKED, self.paths)["at"], {"other": stamp})

    def test_a_home_asks_whether_its_silent_stand_in_took_over(self) -> None:
        for machine_id in ("box", "other"):
            self.add(machine_id, "on")
            self.up[machine_id] = False
        self.state.set_machine("box", can_stand_in=1)
        with patch.object(upkeep.home_guard, "give_way", return_value=True) as give_way:
            self.look()
        give_way.assert_called_once()  # for the stand-in only

    def test_a_stand_in_that_is_taking_over_is_left_alone(self) -> None:
        self.add("box", "offline")
        self.state.set_machine("box", can_stand_in=1, standby_copy_at=registry.now())
        answer = {"ok": True, "booted_at": "new", "copy": False, "taking_over": True, "generation": 9}
        with (
            patch.object(FakeAgent, "health", lambda _self: answer),
            patch.object(upkeep.home_guard, "give_way") as give_way,
        ):
            self.look()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.state_of("box"), "offline")
        self.assertTrue(registry.get("box", self.paths).standby_copy_at)
        give_way.assert_not_called()

    def test_a_machine_that_serves_a_newer_generation_is_given_way_to(self) -> None:
        self.add("box", "on")
        with (
            patch.object(FakeAgent, "health", lambda _self: {"ok": True, "generation": 9}),
            patch.object(upkeep.home_guard, "give_way", return_value=True) as give_way,
        ):
            self.look()
        give_way.assert_called_once()

    def test_a_machine_that_missed_the_switch_off_is_told_when_it_answers(self) -> None:
        self.add("box", "on")
        told: list[str] = []
        with (
            patch.object(FakeAgent, "health", lambda _self: {"ok": True, "stand_in": True}),
            patch.object(FakeAgent, "set_stand_in", lambda _self, given: told.append(given), create=True),
        ):
            self.look()
            self.state.set_machine("box", can_stand_in=1)
            self.look()
        self.assertEqual(told, [""])

    def test_a_machine_woken_by_hand_tells_the_people_who_asked(self) -> None:
        self.add("box", "asleep")
        state = self.state
        state.ask_to_wake("box", "u1", "", registry.now())
        with patch("ctl.alerts.checks.machine_awake") as awake:
            self.look()
        self.assertEqual(self.state_of("box"), "on")
        awake.assert_called_once()
        self.assertEqual(state.wake_requests("box"), [])

    def test_an_asleep_machine_is_never_marked_offline_while_silent(self) -> None:
        for state in ("asleep", "going_to_sleep"):
            self.add(state, state)
            self.up[state] = False
        for _ in range(5):
            self.look()
        self.assertEqual([self.state_of("asleep"), self.state_of("going_to_sleep")], ["asleep", "going_to_sleep"])

    def test_a_machine_that_is_joining_is_left_alone(self) -> None:
        self.add("box", "joining")
        self.up["box"] = False
        for _ in range(4):
            self.look()
        self.assertEqual(self.state_of("box"), "joining")

    def test_the_hardware_report_is_stored_every_five_minutes(self) -> None:
        self.add("box", "on")
        self.look()
        self.assertEqual(records.get("status", "system:box", self.paths)["cpu_percent"], 12.5)
        self.assertIn("observed_at", records.get("status", "system:box", self.paths))
        self.time += 200
        self.look()
        self.assertEqual(self.asked.count("system:box"), 1)
        self.time += 101
        self.look()
        self.assertEqual(self.asked.count("system:box"), 2)

    def test_a_sleeping_machine_is_not_asked_for_a_report(self) -> None:
        self.add("box", "asleep")
        self.look()
        self.assertNotIn("system:box", self.asked)


class JobResourceTests(unittest.TestCase):
    def test_each_action_locks_what_plan_8_7_says(self) -> None:
        for action in ("setup", "wake", "sleep", "test-wake", "update-agent", "remove", "forget"):
            job = {"action": action, "params_json": '{"machine": "box"}'}
            self.assertEqual(jobs.resources(job), ("machine:box",), action)
        self.assertEqual(jobs.resources({"action": "make-home", "params_json": "{}"}), ("platform",))
