"""Sleep and wake (plan 12): who may sleep, the magic packet, the wake and sleep flows, upkeep and the job.

The agent is a plain object that answers or doesn't, and time is a counter, so nothing waits and no
packet is sent. Real machines are checked live.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.alerts import store as alert_store
from ctl.host.runtime import RuntimePaths
from ctl.machines import jobs, link, power, registry, upkeep
from ctl.machines.agent_client import MachineUnreachable
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore

LAN = "192.168.1.0/24"
MAC = "aa:bb:cc:dd:ee:01"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
LONG_AGO = (NOW - timedelta(hours=3)).isoformat(timespec="seconds")


class Clock:
    """Time that only moves when something waits."""

    def __init__(self) -> None:
        self.now = 0.0

    def pause(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


class FakeAgent:
    """Stands in for ``AgentClient``: ``up`` is whether it answers; ``obeys`` whether sleeping stops it."""

    def __init__(self, machine: registry.Machine, up: bool = True, obeys: bool = True, idle: dict | None = None):
        self.machine, self.up, self.obeys, self._idle = machine, up, obeys, idle or {}
        self.slept = 0

    def health(self) -> dict:
        if not self.up:
            raise MachineUnreachable(self.machine.name, "timed out")
        return {"ok": True}

    def sleep(self) -> None:
        self.slept += 1
        self.up = self.up and not self.obeys

    def idle(self) -> dict:
        return {"busy_reasons": [], "since_activity_seconds": 0} | self._idle

    def system(self) -> dict:
        return {"ok": True}


class PowerCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", lan_cidr=LAN)
        self.state.add_machine("box", "Box", registry.now(), node_id="n1")
        self.state.set_machine(
            "box",
            lan_cidr=LAN,
            lan_ip="192.168.1.50",
            lan_mac=MAC,
            power="sleeps",
            tailnet_ip="100.64.0.7",
            facts_json=json.dumps({"wol": "enabled"}),
        )
        self.set_state("on")
        push = patch("ctl.alerts.checks.push.deliver")  # no phone is asked in a test
        push.start()
        self.addCleanup(push.stop)
        self.clock = Clock()
        self.agent = FakeAgent(self.box())
        self.sent: list[tuple[bytes, str]] = []
        self.lines: list[str] = []

    def box(self) -> registry.Machine:
        return registry.get("box", self.paths)

    def set_state(self, state: str, since: str = LONG_AGO) -> None:
        self.state.set_machine_state("box", state, now=since)

    def options(self) -> dict:
        return {"client": lambda _machine: self.agent, "pause": self.clock.pause, "clock": self.clock}

    def send(self, packet: bytes, host: str) -> None:
        self.sent.append((packet, host))
        self.agent.up = True  # the machine answers once it has been asked to wake

    def wake(self) -> float:
        return power.wake(self.box(), self.lines.append, self.paths, send=self.send, **self.options())

    def sleep(self) -> None:
        power.sleep(self.box(), self.lines.append, self.paths, **self.options())

    def alerts(self, subject: str = "admin", admin: bool = True) -> list[dict]:
        return alert_store.visible(subject, admin, self.paths)


class ShouldSleepTests(PowerCase):
    def decide(self, *, idle: power.Idle | None = None, **changes) -> tuple[bool, str]:
        machine = replace(self.box(), **changes)
        return power.should_sleep(machine, idle or power.Idle((), 7200), NOW)

    def test_an_idle_machine_that_sleeps_is_put_to_sleep(self) -> None:
        self.assertEqual(self.decide(), (True, "Nobody used Box for 60 minutes."))

    def test_each_reason_to_stay_awake(self) -> None:
        future = (NOW + timedelta(hours=1)).isoformat()
        cases = {
            "always on": {"power": "always_on"},
            "not on": {"state": "asleep"},
            "kept awake until a time": {"keep_awake_until": future},
            "kept awake always": {"keep_awake_until": "always"},
            "just woke": {"state_since": (NOW - timedelta(minutes=9)).isoformat()},
        }
        for name, changes in cases.items():
            self.assertFalse(self.decide(**changes)[0], name)
        self.assertEqual(self.decide(keep_awake_until=future)[1], "Box is being kept awake.")
        self.assertFalse(self.decide(idle=power.Idle(("people connected to Immich",), 7200))[0])
        self.assertEqual(self.decide(idle=power.Idle(("working hard",), 7200))[1], "Box is busy: working hard.")
        self.assertFalse(self.decide(idle=power.Idle((), 59 * 60))[0])

    def test_a_keep_awake_time_that_has_passed_no_longer_counts_and_ten_minutes_on_is_enough(self) -> None:
        past = (NOW - timedelta(minutes=1)).isoformat()
        self.assertTrue(self.decide(keep_awake_until=past, state_since=(NOW - timedelta(minutes=10)).isoformat())[0])
        self.assertTrue(self.decide(idle=power.Idle((), 3600))[0])


class IdleTests(PowerCase):
    def test_home_adds_its_jobs_and_the_links_log_to_what_the_agent_says(self) -> None:
        self.agent = FakeAgent(self.box(), idle={"since_activity_seconds": 900, "busy_reasons": ["working hard"]})
        with patch("ctl.machines.power.link.last_use", return_value=1000.0):
            report = power.idle_report(self.box(), self.paths, client=lambda _m: self.agent, epoch=lambda: 1300.0)
        self.assertEqual((report.busy_reasons, report.since_activity_seconds), (("working hard",), 300.0))

    def test_a_job_for_the_machine_or_an_app_on_it_is_a_busy_reason(self) -> None:
        self.state.place_app("immich", "box", None)
        store = SimpleNamespace(
            active_jobs=lambda: [
                {"service_id": "immich", "params_json": "{}"},
                {"service_id": "system:machines", "params_json": '{"source": "box"}'},
                {"service_id": "jellyfin", "params_json": "{}"},
            ]
        )
        self.assertTrue(power.jobs_busy(self.box(), store, self.state))
        store.active_jobs = lambda: [{"service_id": "jellyfin", "params_json": "{}"}]
        self.assertFalse(power.jobs_busy(self.box(), store, self.state))

    def test_the_links_log_is_the_time_of_its_last_line(self) -> None:
        self.assertIsNone(link.last_use(self.box(), self.paths))
        log = link.project_dir(self.paths) / link.LOGS / "box.log"
        log.parent.mkdir(parents=True)
        log.write_text("{}\n")
        self.assertAlmostEqual(link.last_use(self.box(), self.paths), log.stat().st_mtime)
        # Chat reaching a model on it through the aliases container counts too: the newer of the two.
        aliases = log.with_name("box.aliases.log")
        aliases.write_text("{}\n")
        os.utime(aliases, (log.stat().st_mtime + 60, log.stat().st_mtime + 60))
        self.assertAlmostEqual(link.last_use(self.box(), self.paths), aliases.stat().st_mtime)


class MagicPacketTests(unittest.TestCase):
    def test_it_is_six_ff_bytes_then_the_address_sixteen_times(self) -> None:
        packet = power.magic_packet("AA:BB:CC:DD:EE:01")
        self.assertEqual(packet, b"\xff" * 6 + bytes.fromhex("aabbccddee01") * 16)
        self.assertEqual(len(packet), 102)
        self.assertEqual(power.magic_packet("aa-bb-cc-dd-ee-01"), packet)

    def test_a_malformed_address_is_refused(self) -> None:
        for bad in ("", "aa:bb:cc", "zz:bb:cc:dd:ee:01"):
            with self.assertRaises(ValueError):
                power.magic_packet(bad)


class WakeTests(PowerCase):
    def setUp(self) -> None:
        super().setUp()
        self.set_state("asleep")
        self.agent.up = False
        for item in (
            patch("ctl.machines.power.actions.docker_cmd", return_value=(0, "")),
            patch("ctl.status.reconciler.reconcile"),
        ):
            self.addCleanup(item.stop)
            item.start()

    def test_the_packet_goes_three_times_to_the_broadcast_address_and_the_machine(self) -> None:
        self.wake()
        packet = power.magic_packet(MAC)
        self.assertEqual(self.sent, [(packet, host) for _ in range(3) for host in ("192.168.1.255", "192.168.1.50")])
        self.assertAlmostEqual(self.clock.now, 0.4)  # 200 ms between the sends

    def test_a_wake_records_the_seconds_marks_it_on_and_looks_at_its_apps(self) -> None:
        self.state.place_app("immich", "box", None)
        seconds = self.wake()
        box = self.box()
        self.assertEqual((box.state, box.last_wake_seconds), ("on", seconds))
        from ctl.status import reconciler

        reconciler.reconcile.assert_called_once_with(self.paths, only={"immich"})

    def test_everyone_who_asked_is_told_and_the_administrators_alert_is_closed(self) -> None:
        from ctl.alerts import checks

        self.state.ask_to_wake("box", "ann", "immich", registry.now())
        checks.wake_requested("box", "Box", "ann", "Ann", "immich", "Immich", self.paths)
        self.assertIn("machine:wake-request:box:ann", alert_store.open_keys("machine:wake-request", self.paths))
        self.wake()
        self.assertEqual(alert_store.open_keys("machine:", self.paths), set())
        (told,) = [item for item in self.alerts("ann", False) if item["key"] == "machine:awake:box:ann"]
        self.assertEqual((told["title"], told["body"]), ("Box is awake", "Immich is ready."))
        self.assertEqual(self.state.wake_requests("box"), [])

    def test_a_machine_that_never_answers_goes_back_to_asleep_with_the_alert_and_the_sentence(self) -> None:
        self.agent.up = False
        with patch.object(self, "send", lambda packet, host: None), self.assertRaises(power.WakeFailed) as caught:
            power.wake(self.box(), self.lines.append, self.paths, send=lambda packet, host: None, **self.options())
        self.assertEqual(
            str(caught.exception),
            "Box didn't wake. It may be switched off at the wall, or Wake-on-LAN is off in its BIOS settings.",
        )
        self.assertEqual(self.box().state, "asleep")
        self.assertGreaterEqual(self.clock.now, power.WAKE_SECONDS)
        self.assertEqual([item["key"] for item in self.alerts()], ["machine:wake-failed:box"])

    def test_a_machine_whose_docker_never_answers_counts_as_not_woken(self) -> None:
        with (
            patch("ctl.machines.power.actions.docker_cmd", return_value=(1, "no")),
            self.assertRaises(power.WakeFailed),
        ):
            self.wake()
        self.assertEqual(self.box().state, "asleep")

    def test_a_later_wake_closes_the_failure_alert(self) -> None:
        with self.assertRaises(power.WakeFailed):
            power.wake(self.box(), self.lines.append, self.paths, send=lambda packet, host: None, **self.options())
        self.agent.up = False
        self.wake()
        self.assertEqual(alert_store.open_keys("machine:wake-failed", self.paths), set())

    def test_a_machine_on_another_network_is_not_sent_a_packet(self) -> None:
        self.state.set_machine("box", lan_cidr="10.0.0.0/24")
        with self.assertRaises(power.WakeFailed) as caught:
            self.wake()
        self.assertIn("isn't on the same home network as Home", str(caught.exception))
        self.assertEqual((self.sent, self.box().state), ([], "asleep"))


class SleepTests(PowerCase):
    def test_it_asks_the_agent_waits_for_it_to_go_quiet_and_marks_it_asleep(self) -> None:
        self.state.ask_to_wake("box", "ann", "", registry.now())
        self.sleep()
        self.assertEqual((self.agent.slept, self.box().state), (1, "asleep"))
        self.assertEqual(self.state.wake_requests("box"), [])  # answered, and nobody is told

    def test_a_machine_that_keeps_answering_stays_on_and_the_third_refusal_in_a_day_raises_the_alert(self) -> None:
        self.agent.obeys = False
        for turn in range(3):
            with self.assertRaises(power.SleepRefused) as caught:
                self.sleep()
            self.assertEqual(str(caught.exception), "Sleep was refused by Box.")
            self.assertEqual(self.box().state, "on")
            self.assertEqual(power.refusals(self.box(), self.paths), turn + 1)
            self.assertEqual(alert_store.open_keys("machine:sleep-refused", self.paths) != set(), turn == 2)

    def test_old_refusals_are_forgotten(self) -> None:
        self.agent.obeys = False
        with self.assertRaises(power.SleepRefused):
            self.sleep()
        later = datetime.now(UTC) + timedelta(days=2)
        self.assertEqual(power.refusals(self.box(), self.paths, now=later), 0)

    def test_a_machine_that_is_not_on_cannot_be_put_to_sleep(self) -> None:
        self.set_state("asleep")
        with self.assertRaises(power.PowerError):
            self.sleep()
        self.assertEqual(self.agent.slept, 0)

    def test_an_unreachable_agent_leaves_the_machine_on(self) -> None:
        self.agent.up = False
        with (
            patch.object(self.agent, "sleep", side_effect=MachineUnreachable("Box", "timed out")),
            self.assertRaises(power.PowerError),
        ):
            self.sleep()
        self.assertEqual(self.box().state, "on")

    def test_the_test_sleeps_waits_ten_seconds_and_wakes(self) -> None:
        for item in (
            patch("ctl.machines.power.actions.docker_cmd", return_value=(0, "")),
            patch("ctl.status.reconciler.reconcile"),
        ):
            self.addCleanup(item.stop)
            item.start()
        done = power.test_wake(self.box(), self.lines.append, self.paths, send=self.send, **self.options())
        self.assertRegex(done, r"^Slept and woke in \d+ s\.$")
        self.assertEqual(self.box().state, "on")
        self.assertGreaterEqual(self.clock.now, power.TEST_PAUSE_SECONDS)


class TurnOffTests(PowerCase):
    def turn_off_others(self) -> None:
        from ctl import power as whole

        real = power.sleep

        def sleep(machine, log, paths, seconds):
            real(machine, log, paths, seconds=seconds, **self.options())

        with patch("ctl.machines.power.sleep", side_effect=sleep) as slept:
            whole._sleep_others(self.lines.append, self.paths)
        self.slept = slept

    def test_a_machine_that_is_on_and_sleeps_is_put_to_sleep_within_thirty_seconds(self) -> None:
        self.turn_off_others()
        self.assertEqual((self.agent.slept, self.box().state), (1, "asleep"))
        self.assertEqual(self.slept.call_args.kwargs["seconds"], 30)

    def test_the_machine_that_takes_over_by_itself_is_not_put_to_sleep(self) -> None:
        self.state.set_machine("box", can_stand_in=1)
        self.state.set_home_settings("dak", stand_in_start="auto")
        self.turn_off_others()
        self.assertEqual((self.agent.slept, self.box().state), (0, "on"))

    def test_machines_that_are_asleep_or_always_on_are_left_alone(self) -> None:
        self.set_state("asleep")
        self.turn_off_others()
        self.state.set_machine("box", power="always_on")
        self.set_state("on")
        self.turn_off_others()
        self.assertEqual((self.slept.call_count, self.agent.slept), (0, 0))

    def test_one_that_will_not_sleep_stays_on_and_does_not_stop_turning_off(self) -> None:
        self.agent.obeys = False
        self.turn_off_others()
        self.assertEqual(self.box().state, "on")
        self.assertIn("Box stayed on: Sleep was refused by Box.", self.lines)


class UpkeepTests(PowerCase):
    def consider(self, memory: upkeep.Memory | None = None, **idle) -> bool:
        self.agent = FakeAgent(self.box(), idle={"since_activity_seconds": 7200} | idle)
        return upkeep.consider_sleep(
            self.box(), memory or upkeep.Memory(), self.paths, client=lambda _m: self.agent, clock=self.clock
        )

    def queued(self) -> list[dict]:
        return [job for job in JobStore.runtime(self.paths).jobs_for_service("system:machines")]

    def test_an_idle_machine_gets_a_sleep_job_that_says_why(self) -> None:
        self.assertTrue(self.consider())
        (job,) = self.queued()
        self.assertEqual((job["action"], job["detail"]), ("sleep", "Nobody used Box for 60 minutes."))

    def test_a_busy_machine_is_left_alone(self) -> None:
        self.assertFalse(self.consider(busy_reasons=["people connected to Immich"]))
        self.assertEqual(self.queued(), [])

    def test_it_asks_only_every_five_minutes_and_not_while_another_machine_job_waits(self) -> None:
        memory = upkeep.Memory()
        self.assertFalse(self.consider(memory, busy_reasons=["working hard"]))
        self.assertFalse(self.consider(memory))  # asked a moment ago
        self.clock.now += upkeep.IDLE_EVERY
        self.assertTrue(self.consider(memory))
        self.clock.now += upkeep.IDLE_EVERY
        self.assertFalse(self.consider(memory))  # the first sleep job is still queued
        self.assertEqual(len(self.queued()), 1)

    def test_a_machine_that_keeps_refusing_is_left_alone_for_the_day(self) -> None:
        self.agent.obeys = False
        for _ in range(3):
            with self.assertRaises(power.SleepRefused):
                self.sleep()
        self.assertFalse(self.consider())

    def test_a_look_at_a_machine_that_sleeps_asks_how_busy_it_is(self) -> None:
        memory = upkeep.Memory()
        self.agent = FakeAgent(self.box(), idle={"since_activity_seconds": 7200})
        upkeep.look(self.box(), memory, self.paths, client=lambda _m: self.agent, clock=self.clock)
        self.assertEqual([job["action"] for job in self.queued()], ["sleep"])

    def test_a_machine_silent_for_ten_minutes_raises_the_alert_once_and_an_answer_closes_it(self) -> None:
        self.state.set_machine_state("box", "offline", now=(datetime.now(UTC) - timedelta(minutes=11)).isoformat())
        self.agent.up = False
        memory = upkeep.Memory()
        for _ in range(2):
            upkeep.look(self.box(), memory, self.paths, client=lambda _m: self.agent, clock=self.clock)
        self.assertEqual([item["key"] for item in self.alerts()], ["machine:offline:box"])
        self.agent.up = True
        upkeep.look(self.box(), memory, self.paths, client=lambda _m: self.agent, clock=self.clock)
        self.assertEqual(alert_store.open_keys("machine:offline", self.paths), set())

    def test_a_machine_silent_for_less_than_ten_minutes_raises_nothing(self) -> None:
        self.set_state("offline", since=(datetime.now(UTC) - timedelta(minutes=2)).isoformat())
        self.agent.up = False
        upkeep.look(self.box(), upkeep.Memory(), self.paths, client=lambda _m: self.agent, clock=self.clock)
        self.assertEqual(self.alerts(), [])


class JobTests(unittest.TestCase):
    def run_job(self, action: str, **patches) -> MagicMock:
        store = MagicMock()
        machine = SimpleNamespace(id="box", name="Box", state="asleep")
        with ExitStack() as stack:
            stack.enter_context(patch("ctl.machines.jobs.registry.get", return_value=machine))
            for name, value in patches.items():
                stack.enter_context(patch(f"ctl.machines.jobs.power.{name}", value))
            jobs.execute_claimed(
                store, {"id": "j", "action": action, "actor": "a", "params_json": '{"machine": "box"}'}, "w", Path("/x")
            )
        return store.transition.call_args_list[-1]

    def test_each_action_calls_its_function_and_says_what_happened(self) -> None:
        last = self.run_job("wake", wake=MagicMock(return_value=12.0))
        self.assertEqual((last.args[1], last.kwargs["detail"]), ("succeeded", "Box woke in 12 s."))
        last = self.run_job("sleep", sleep=MagicMock())
        self.assertEqual(last.kwargs["detail"], "Box is asleep.")
        last = self.run_job("test-wake", test_wake=MagicMock(return_value="Slept and woke in 40 s."))
        self.assertEqual(last.kwargs["detail"], "Slept and woke in 40 s.")

    def test_a_failure_is_the_sentence_with_its_code(self) -> None:
        last = self.run_job("wake", wake=MagicMock(side_effect=power.WakeFailed("Box didn't wake.")))
        self.assertEqual(
            (last.args[1], last.kwargs["detail"], last.kwargs["error_code"]),
            ("failed", "Box didn't wake.", "wake_failed"),
        )
        last = self.run_job("sleep", sleep=MagicMock(side_effect=power.SleepRefused("Sleep was refused by Box.")))
        self.assertEqual(last.kwargs["error_code"], "sleep_refused")

    def test_a_machine_that_is_already_on_is_not_sent_a_packet(self) -> None:
        store, wake = MagicMock(), MagicMock()
        with (
            patch("ctl.machines.jobs.registry.get", return_value=SimpleNamespace(id="box", name="Box", state="on")),
            patch("ctl.machines.jobs.power.wake", wake),
        ):
            jobs.execute_claimed(
                store, {"id": "j", "action": "wake", "actor": "a", "params_json": "{}"}, "w", Path("/x")
            )
        wake.assert_not_called()
        self.assertEqual(store.transition.call_args_list[-1].kwargs["detail"], "Box is already on.")


if __name__ == "__main__":
    unittest.main()
