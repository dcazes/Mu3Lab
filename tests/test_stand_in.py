"""Standing in while the home is off (plan 16.7): the page, its passphrase, the input from the copy, the guard.

Nothing is started and no machine is asked: the agent's launch and network checks and the guard's
questions are fakes. Real machines are checked live.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet

from ctl.host.runtime import RuntimePaths
from ctl.machines import agent as agent_module
from ctl.machines import become_home, home_guard, passphrase, stand_in, stand_in_page, standby
from ctl.machines.agent import Agent, _PathsWithState
from ctl.sharing import tailscale_share
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

NOW = "2026-12-10T10:00:00+00:00"
SECRET = "correct horse battery"


class Case(unittest.TestCase):
    """This is the stand-in ("small"); the copy says "big" is home."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        (self.paths.state / "agent.json").write_text(
            json.dumps({"home_tailnet_ip": "100.64.0.1", "machine_id": "small"})
        )
        (self.paths.state / "agent.token").write_text("t" * 64)
        incoming = self.paths.root / "state.incoming"
        incoming.mkdir()
        (incoming / "secrets.key").write_bytes(Fernet.generate_key())
        self.copy = ControlState(incoming / "mu3lab.db")
        self.copy.ensure_home_machine("Big", "big")
        self.copy.set_machine(
            "big",
            tailnet_ip="100.64.0.1",
            dns_name="mu3lab.t.ts.net",
            node_id="n-big",
            facts_json=json.dumps({"ssh_user": "dak", "lan": {"ip": "192.168.1.10"}}),
        )
        self.copy.add_machine("small", "Small", NOW, node_id="n-small", tailnet_ip="100.64.0.2")
        self.copy.add_machine("third", "Third", NOW, node_id="n-third", tailnet_ip="100.64.0.3")
        self.copy.place_app("jellyfin", "small", None)
        self.copy_store = SecretStore(_PathsWithState(self.paths.root, incoming))

    def kit(self) -> None:
        self.copy_store.put("machine:big", "agent_token", "k" * 64)
        self.copy_store.put("machine:big", "ssh_host_key", "ssh-ed25519 " + "A" * 60)


class InputFromTheCopy(Case):
    def test_everything_start_needs_comes_from_the_copy(self) -> None:
        self.kit()
        with patch.object(stand_in, "_home_only", return_value=False):
            with self.copy._connect() as conn:
                conn.execute(
                    "INSERT INTO service_installations (service_id, state, updated_at) VALUES ('immich', 'running', ?),"
                    " ('jellyfin', 'running', ?)",
                    (NOW, NOW),
                )
            data = stand_in.build_input(self.paths)
        self.assertEqual(data["old_home"]["id"], "big")
        self.assertEqual(data["old_home"]["agent_token"], "k" * 64)
        self.assertEqual(data["old_home"]["fields"]["ssh_user"], "dak")
        self.assertEqual(data["old_home"]["fields"]["lan_ip"], "192.168.1.10")
        self.assertEqual(data["stayed"], ["immich"])  # jellyfin runs here already
        self.assertEqual((data["generation"], data["stand_in"]), (2, True))

    def test_a_copy_from_before_the_kit_is_refused_with_what_to_do(self) -> None:
        with self.assertRaisesRegex(stand_in.StandInError, "Refresh the copy"):
            stand_in.build_input(self.paths)

    def test_the_page_reads_the_home_and_the_wait_from_the_copy(self) -> None:
        self.copy.set_home_settings("dak", stand_in_after_minutes=5)
        facts = stand_in.copy_facts(self.paths)
        self.assertEqual(
            (facts["home_name"], facts["silent_minutes"], facts["home_lan_ip"]), ("Big", 5, "192.168.1.10")
        )

    def test_the_page_promises_homes_address_only_when_it_can_be_taken_over(self) -> None:
        self.copy_store.put(tailscale_share.SCOPE, tailscale_share.NAME, {"renames": True})
        self.assertTrue(stand_in.copy_facts(self.paths)["can_rename"])
        self.copy.set_machine("big", node_id="")
        self.assertFalse(stand_in.copy_facts(self.paths)["can_rename"])


class Page(unittest.TestCase):
    def test_only_tailnet_addresses_may_open_it(self) -> None:
        self.assertTrue(stand_in_page.on_tailnet("100.101.102.103"))
        self.assertTrue(stand_in_page.on_tailnet("fd7a:115c:a1e0::1"))
        self.assertFalse(stand_in_page.on_tailnet("192.168.1.20"))
        self.assertFalse(stand_in_page.on_tailnet("not an address"))

    def test_the_button_waits_for_the_home_to_be_silent_long_enough(self) -> None:
        facts = {"home_name": "Big", "silent_minutes": 30}
        self.assertIn("in 20 minutes", stand_in_page.offer(facts, 600, True, ""))
        self.assertEqual(stand_in_page.offer(facts, 1800, True, ""), "")
        self.assertIn("isn't set up", stand_in_page.offer(facts, 1800, False, ""))
        self.assertIn("isn't set up", stand_in_page.offer({}, 1800, True, ""))
        self.assertEqual(stand_in_page.offer(facts, 1800, True, "busy"), "busy")

    def test_a_home_is_turned_off_only_when_its_wake_page_says_it_may_be_replaced(self) -> None:
        off = {"state": "off", "wake": True, "replaceable": True}
        for said, expected in (
            (off, True),
            (off | {"state": "turning_on"}, False),
            ({"state": "off", "wake": True}, False),  # chosen machine by machine: it was meant to stay off
            ({"state": "on"}, False),
            ([], False),
        ):
            answer = MagicMock()
            answer.__enter__.return_value.read.return_value = json.dumps(said).encode()
            with patch.object(stand_in_page.urllib.request, "urlopen", return_value=answer) as opened:
                self.assertEqual(stand_in_page.turned_off("mu3lab.t.ts.net"), expected, said)
            self.assertEqual(opened.call_args.args[0], "https://mu3lab.t.ts.net:8446/api/v1/power")
        with patch.object(stand_in_page.urllib.request, "urlopen", side_effect=OSError("no answer")):
            self.assertFalse(stand_in_page.turned_off("mu3lab.t.ts.net"))

    def test_five_wrong_passphrases_pause_it(self) -> None:
        clock = [0.0]
        guard = stand_in_page.Guard(clock=lambda: clock[0])
        for _ in range(stand_in_page.TRIES):
            guard.failed()
        self.assertGreater(guard.paused(), 0)
        clock[0] += stand_in_page.PAUSE_SECONDS + 1
        self.assertEqual(guard.paused(), 0)

    def test_names_are_escaped_and_a_home_still_on_the_network_needs_a_second_yes(self) -> None:
        text = stand_in_page.page({"home_name": "<b>Big</b>"}, reason="", copy_at=None, home_on_network=True)
        self.assertNotIn("<b>Big</b>", text)
        self.assertIn('name="confirm"', text)
        self.assertNotIn('name="confirm"', stand_in_page.page({}, reason="", copy_at=None, home_on_network=False))


class AgentStandIn(Case):
    def setUp(self) -> None:
        super().setUp()
        self.kit()
        (self.paths.state / passphrase.FILE).write_text(passphrase.hash_text(SECRET))
        self.agent = Agent(self.paths)
        self.agent.home_heard -= 3600  # an hour of silence
        self.agent.network_answers = lambda host, port: False
        self.launched: list[RuntimePaths] = []
        launch = patch.object(stand_in, "launch", side_effect=self.launched.append)
        launch.start()
        self.addCleanup(launch.stop)

    def test_the_right_passphrase_starts_standing_in(self) -> None:
        started, text = self.agent.stand_in(SECRET, False)
        self.assertTrue(started)
        self.assertEqual(len(self.launched), 1)
        self.assertIn("/stand-in/status", text)

    def test_a_wrong_passphrase_starts_nothing_and_counts(self) -> None:
        started, text = self.agent.stand_in("guess", False)
        self.assertFalse(started)
        self.assertIn("isn&#x27;t the takeover passphrase", text)
        self.assertEqual(self.agent.stand_in_guard.failures, 1)
        self.assertEqual(self.launched, [])

    def test_nothing_starts_while_the_home_was_heard_recently(self) -> None:
        self.agent.home_heard += 3600
        self.assertFalse(self.agent.stand_in(SECRET, False)[0])
        self.assertEqual(self.launched, [])

    def test_home_speaking_to_the_agent_resets_the_silence(self) -> None:
        self.agent.allows("100.64.0.1", "Bearer " + "t" * 64)
        self.assertIn("heard from recently", self.agent.stand_in_view())

    def test_a_home_still_on_the_network_needs_the_box_ticked(self) -> None:
        self.agent.network_answers = lambda host, port: host == "192.168.1.10"
        started, text = self.agent.stand_in(SECRET, False)
        self.assertFalse(started)
        self.assertIn("Tick the box", text)
        self.assertTrue(self.agent.stand_in(SECRET, True)[0])

    def test_health_reports_the_generation_and_a_kept_aside_state(self) -> None:
        home_guard.write(self.paths.state, 6)
        (self.paths.root / "state.diverged-20261210-100000").mkdir()
        with patch("ctl.machines.versions.home_version", return_value="v1"):
            health = self.agent.health()
        self.assertEqual((health["generation"], health["diverged"]), (6, "state.diverged-20261210-100000"))
        self.assertEqual((health["stand_in"], health["taking_over"]), (True, False))


class ByItself(Case):
    """Standing in with nobody asking: only when the home is surely off (``Agent.consider_standing_in``)."""

    def setUp(self) -> None:
        super().setUp()
        self.kit()
        (self.paths.state / passphrase.FILE).write_text(passphrase.hash_text(SECRET))
        self.copy.set_home_settings("dak", stand_in_start="auto", stand_in_after_minutes=5)
        self.copy_store.put(tailscale_share.SCOPE, tailscale_share.NAME, {"renames": True})
        self.agent = Agent(self.paths)
        self.agent.home_heard -= 3600
        self.reachable = {("api.tailscale.com", 443)}
        self.agent.network_answers = lambda host, port: (host, port) in self.reachable
        self.online: dict[str, bool | None] = {"": True, "n-big": False}
        self.agent.online = lambda node_id: self.online.get(node_id)
        self.turned_off: set[str] = set()
        self.agent.turned_off = self.turned_off.__contains__
        self.serving: set[str] = set()
        self.agent.serves = self.serving.__contains__
        self.launched: list[bool] = []
        launch = patch.object(stand_in, "launch", lambda _paths, *, automatic=False: self.launched.append(automatic))
        launch.start()
        self.addCleanup(launch.stop)

    def look(self) -> bool:
        self.agent.auto_next = 0.0  # the next look, without waiting for it
        return self.agent.consider_standing_in()

    def test_it_starts_when_everything_says_the_home_is_off(self) -> None:
        self.assertTrue(self.look())
        self.assertEqual(self.launched, [True])
        self.assertFalse(self.agent.consider_standing_in())  # and not again at the next look

    def test_any_doubt_keeps_it_from_starting(self) -> None:
        def online(node_id: str, value: bool | None) -> None:
            self.online[node_id] = value

        for name, doubt, undo in (
            ("home online", lambda: online("n-big", True), lambda: online("n-big", False)),
            ("home unknown to Tailscale", lambda: online("n-big", None), lambda: online("n-big", False)),
            ("this machine cut off", lambda: online("", False), lambda: online("", True)),
            (
                "no way to Tailscale",
                self.reachable.clear,
                lambda: self.reachable.add(("api.tailscale.com", 443)),
            ),
            (
                "home still on the home network",
                lambda: self.reachable.add(("192.168.1.10", 22)),
                lambda: self.reachable.discard(("192.168.1.10", 22)),
            ),
            (
                "another machine was faster",
                lambda: self.serving.add("100.64.0.3"),
                self.serving.clear,
            ),
            (
                "switched off",
                lambda: self.copy.set_home_settings("dak", stand_in_start="ask"),
                lambda: self.copy.set_home_settings("dak", stand_in_start="auto"),
            ),
            (
                "the address can't follow",
                lambda: self.copy_store.put(tailscale_share.SCOPE, tailscale_share.NAME, {}),
                lambda: self.copy_store.put(tailscale_share.SCOPE, tailscale_share.NAME, {"renames": True}),
            ),
        ):
            with self.subTest(name):
                doubt()
                self.assertFalse(self.look())
                undo()
        self.assertEqual(self.launched, [])
        self.assertTrue(self.look())

    def test_a_home_that_says_mu3lab_is_turned_off_there_needs_no_silence_of_its_computer(self) -> None:
        self.online["n-big"] = True
        self.reachable.add(("192.168.1.10", 22))
        self.assertFalse(self.look())
        self.turned_off.add("mu3lab.t.ts.net")
        self.assertTrue(self.look())

    def test_a_copy_from_when_this_machine_was_home_itself_is_no_copy(self) -> None:
        (self.paths.state / "agent.json").write_text(json.dumps({"machine_id": "big"}))
        self.assertFalse(self.look())
        self.assertIn("set up to stand in", self.agent.stand_in_view())

    def test_the_home_speaking_stops_it_and_failed_tries_are_few(self) -> None:
        for _ in range(agent_module.AUTO_TRIES):
            self.assertTrue(self.look())
        self.assertFalse(self.look())
        self.agent.allows("100.64.0.1", "Bearer " + "t" * 64)
        self.assertEqual(self.agent.auto_tries, 0)
        self.assertFalse(self.look())  # heard from just now
        self.agent.home_heard -= 3600
        self.assertTrue(self.look())

    def test_the_page_says_it_happens_by_itself(self) -> None:
        self.agent.home_heard += 3600
        self.assertIn("takes over by itself", self.agent.stand_in_view())


class TakingOver(Case):
    def active(self, *units: str):
        return patch.object(become_home, "_active", lambda unit: unit in units)

    def test_homes_files_are_refused_while_this_machine_takes_over_and_while_it_undoes_that(self) -> None:
        agent = Agent(self.paths)
        with self.active(stand_in.UNIT):
            self.assertTrue(agent.stand_in_status()["taking_over"])
            with self.assertRaisesRegex(agent_module.BadRequest, "taking over"):
                agent.put_project("immich", Path("/nonexistent"), "0")
        with self.active():
            self.assertFalse(agent.stand_in_status()["taking_over"])

    def test_move_homes_program_counts_for_its_start_and_undo_but_not_for_getting_ready(self) -> None:
        with self.active(become_home.UNIT):
            for action, state, counts in (
                ("prepare", "running", False),
                ("start", "running", True),
                ("start", "failed", True),
                ("abort", "running", True),
                ("abort", "done", False),  # the old home starts again at this moment
            ):
                become_home.write_record(self.paths, action=action, state=state)
                self.assertEqual(become_home.starting(self.paths), counts, (action, state))
        become_home.write_record(self.paths, action="start", state="running")
        with self.active():  # it was killed: its record alone keeps no home off
            self.assertFalse(become_home.starting(self.paths))


class FollowingTheTakeover(Case):
    def launch(self, **result: object) -> None:
        answer = subprocess.CompletedProcess([], **({"returncode": 0, "stdout": "", "stderr": ""} | result))  # type: ignore[arg-type]
        with patch.object(stand_in.subprocess, "run", return_value=answer):
            stand_in.launch(self.paths)

    def test_the_page_never_reads_the_end_of_an_earlier_run(self) -> None:
        for old in ({"action": "prepare", "state": "done"}, {"action": "abort", "state": "done", "cause": "Old."}):
            become_home.write_record(self.paths, **old)
            self.launch()
            status = Agent(self.paths).stand_in_status()
            self.assertEqual((status["action"], status["state"], status["cause"]), ("start", "running", ""))

    def test_a_start_that_never_ran_leaves_the_record_as_it_was(self) -> None:
        become_home.write_record(self.paths, action="prepare", state="done")
        with self.assertRaises(stand_in.StandInError):
            self.launch(returncode=1, stderr="no such unit")
        record = become_home.read_record(self.paths)
        self.assertEqual((record["action"], record["state"]), ("prepare", "done"))

    def test_the_page_opens_the_dashboard_only_for_a_finished_start(self) -> None:
        text = stand_in_page.progress_page("https://small.t.ts.net:8446")
        self.assertIn("s.action==='start'&&s.state==='done'", text)
        self.assertEqual(text.count("location.href"), 1)
        self.assertIn("s.cause", text)


class Guard(unittest.TestCase):
    def test_a_newer_home_elsewhere_makes_this_one_step_down(self) -> None:
        answers = {"100.64.0.2": {"generation": 5, "machine_id": "small"}, "100.64.0.3": {}}
        found = home_guard.newer_home("big", 4, [("small", "100.64.0.2"), ("third", "100.64.0.3")], answers.get)
        self.assertEqual(found, ("small", "100.64.0.2", 5))

    def test_an_older_or_equal_answer_or_none_starts_normally(self) -> None:
        self.assertIsNone(
            home_guard.newer_home("big", 5, [("small", "a")], lambda _a: {"generation": 5, "machine_id": "small"})
        )
        self.assertIsNone(home_guard.newer_home("big", 5, [("small", "a")], lambda _a: {}))
        self.assertIsNone(home_guard.newer_home("big", 5, [], lambda _a: {"generation": 9}))
        self.assertIsNone(home_guard.newer_home("big", 5, [("small", "a")], lambda _a: {"generation": True}))

    def test_of_two_that_took_over_at_once_one_gives_way(self) -> None:
        both = {"generation": 5}
        self.assertIsNone(home_guard.newer_home("box", 5, [("small", "a")], lambda _a: both | {"machine_id": "small"}))
        self.assertIsNotNone(home_guard.newer_home("small", 5, [("box", "a")], lambda _a: both | {"machine_id": "box"}))

    def test_a_lone_home_and_a_broken_check_both_start(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        self.assertIsNone(home_guard.check(paths))  # no database yet
        ControlState(paths.state / "mu3lab.db").ensure_home_machine("Big", "big")
        self.assertIsNone(home_guard.check(paths, ask=lambda _a: {"generation": 99}))  # no other machine
        with (
            patch.object(home_guard, "check", side_effect=ValueError("broken")),
            patch.object(home_guard, "_launch_step_down") as launch,
            patch("ctl.host.runtime.RuntimePaths", return_value=paths),
        ):
            self.assertEqual(home_guard.main(["check"]), 0)
        launch.assert_not_called()

    def test_a_home_waits_while_another_machine_is_taking_over(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        self.assertEqual(home_guard.taking_over(paths, ask=lambda _a: {"taking_over": True}), "")  # no database yet
        state = ControlState(paths.state / "mu3lab.db")
        state.ensure_home_machine("Big", "big")
        state.add_machine("small", "Small", NOW, node_id="n-small", tailnet_ip="100.64.0.2")
        self.assertEqual(home_guard.taking_over(paths, ask=lambda _a: {"taking_over": True}), "Small")
        self.assertEqual(home_guard.taking_over(paths, ask=lambda _a: {"state": "done", "taking_over": False}), "")
        self.assertEqual(home_guard.taking_over(paths, ask=lambda _a: {}), "")  # off, or an older version
        with (
            # It serves the new generation already, and may still undo it.
            patch.object(home_guard, "_ask", lambda _a: {"generation": 9, "machine_id": "small"}),
            patch.object(home_guard, "taking_over", return_value="Small"),
            patch.object(home_guard, "_launch_step_down") as launch,
            patch("ctl.host.runtime.RuntimePaths", return_value=paths),
        ):
            self.assertEqual(home_guard.main(["check"]), 1)
        launch.assert_not_called()

    def test_stepping_down_keeps_the_state_aside_and_takes_up_the_kit(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        (paths.state / standby.KIT).mkdir(parents=True)
        (paths.state / standby.KIT / "agent.json").write_text('{"home_tailnet_ip": "100.64.0.2"}')
        (paths.state / standby.KIT / "agent.token").write_text("k" * 64)
        (paths.state / "mu3lab.db").write_text("mine")
        finished: list[str] = []
        with patch("ctl.machines.core_move.stop_core") as stop_core:
            kept = home_guard.step_down(paths, 5, lambda _line: None, finish=lambda p, log: finished.append("done"))
        stop_core.assert_called_once()
        self.assertEqual(finished, ["done"])
        self.assertEqual((paths.root / kept / "mu3lab.db").read_text(), "mine")
        self.assertEqual(json.loads((paths.state / "agent.json").read_text())["home_tailnet_ip"], "100.64.0.2")
        self.assertEqual(home_guard.read(paths.state), 5)
        self.assertEqual(home_guard.diverged(paths.root), kept)

    def home_with_a_stand_in(self) -> RuntimePaths:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        state = ControlState(paths.state / "mu3lab.db")
        state.ensure_home_machine("Big", "big")
        state.add_machine("small", "Small", NOW, node_id="n-small", tailnet_ip="100.64.0.2")
        state.set_machine("small", can_stand_in=1)
        return paths

    def test_a_running_home_gives_way_to_a_newer_one(self) -> None:
        paths = self.home_with_a_stand_in()
        with patch.object(home_guard, "_launch_step_down") as launch:
            with (
                patch.object(home_guard, "check", return_value=None),
                patch.object(home_guard, "taking_over", return_value=""),
            ):
                self.assertFalse(home_guard.give_way(paths))
            launch.assert_not_called()
            with patch.object(home_guard, "check", return_value=("small", "100.64.0.2", 7)):
                with patch.object(home_guard, "taking_over", return_value="Small"):
                    self.assertFalse(home_guard.give_way(paths))  # it may still be undone
                with patch.object(home_guard, "taking_over", return_value=""):
                    self.assertTrue(home_guard.give_way(paths))
            launch.assert_called_once_with(7)

    def test_a_machine_whose_own_takeover_was_cut_off_does_not_start_as_home(self) -> None:
        paths = self.home_with_a_stand_in()
        (paths.state / become_home.COPY_DATABASE).write_text("x")
        with (
            patch.object(become_home, "_active", lambda _unit: False),
            patch("ctl.host.runtime.RuntimePaths", return_value=paths),
            patch.object(home_guard, "check", side_effect=AssertionError("not asked")),
        ):
            self.assertEqual(home_guard.main(["check"]), 1)

    def test_a_computer_that_starts_turned_off_rejoins_the_newer_home(self) -> None:
        paths = self.home_with_a_stand_in()
        online, taking, newer = iter([None, False, True, True]), iter(["Small", ""]), iter([("small", "a", 7)])
        with (
            patch("ctl.engine.service_state.tailnet_online", lambda: next(online)),
            patch.object(home_guard, "check", lambda _p: next(newer)),
            patch.object(home_guard, "taking_over", lambda _p: next(taking)),
            patch.object(home_guard, "step_down") as step_down,
        ):
            self.assertTrue(home_guard.rejoin(paths, print, sleep=lambda _s: None))
        self.assertEqual(step_down.call_args.args[1], 7)
        with (  # the ordinary turn-off: nobody else is home, so the wake page stays
            patch("ctl.engine.service_state.tailnet_online", lambda: True),
            patch.object(home_guard, "check", lambda _p: None),
            patch.object(home_guard, "taking_over", lambda _p: ""),
            patch.object(home_guard, "step_down") as step_down,
        ):
            self.assertFalse(home_guard.rejoin(paths, print, sleep=lambda _s: None))
        step_down.assert_not_called()

    def test_stepping_down_starts_this_machines_own_apps_again_but_never_the_core(self) -> None:
        paths = self.home_with_a_stand_in()
        (paths.state / standby.KIT).mkdir()
        (paths.state / standby.KIT / "agent.json").write_text("{}")
        ranks = {"immich": 1, "kopia-ui": 1, "vaultwarden": 3, "mcp-immich-photo-manager": 0, "link": 0}
        containers = [{"name": n, "project": f"mu3lab-{n}", "rank": r, "level": 0} for n, r in ranks.items()]
        (paths.state / "power.json").write_text(json.dumps({"state": "off", "containers": containers}))
        with (
            patch("ctl.machines.core_move.stop_core"),
            patch("ctl.power.start_levels") as start,
        ):
            home_guard.step_down(paths, 5, lambda _line: None, finish=lambda _p, _log: None)
        self.assertEqual({item["name"] for item in start.call_args.args[0]}, {"immich", "mcp-immich-photo-manager"})

    def test_stepping_down_lets_the_newer_home_in_even_when_its_line_was_lost(self) -> None:
        """An undone move takes the line out again, and homes from before this was fixed never had it."""
        paths = self.home_with_a_stand_in()
        (paths.state / standby.KIT).mkdir()
        (paths.state / standby.KIT / "agent.json").write_text('{"home_tailnet_ip": "100.64.0.2"}')
        (paths.state / "ssh").mkdir()
        (paths.state / "ssh" / "id_ed25519.pub").write_text(f"ssh-ed25519 {'A' * 68} mu3lab-home\n")
        with (
            patch("pathlib.Path.home", return_value=paths.root),
            patch("ctl.machines.core_move.stop_core"),
        ):
            home_guard.step_down(paths, 5, lambda _line: None, finish=lambda _p, _log: None)
        lines = (paths.root / ".ssh" / "authorized_keys").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn('from="100.64.0.2"', lines[0])

    def test_without_a_kit_it_does_not_step_down(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        with self.assertRaises(RuntimeError):
            home_guard.step_down(paths, 5, lambda _line: None)
        self.assertTrue(paths.state.is_dir())


if __name__ == "__main__":
    unittest.main()
