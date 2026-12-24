"""Home follows the power, part A1 (plan 16.4-16.5): settings, generation, the passphrase, the standby copy's timing.

Machines are rows in a scratch database, the agent and the copy are fakes; real machines are checked live.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import agent as agent_module
from ctl.machines import passphrase, power, registry, standby
from ctl.machines.agent import Agent
from ctl.store import records
from ctl.store.control_state import ControlState

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.add_machine("box", "Box", iso(NOW - timedelta(days=3)), node_id="n1", tailnet_ip="100.64.0.7")
        self.state.set_machine_state("box", "on", now=iso(NOW - timedelta(days=2)))

    def box(self) -> registry.Machine:
        return registry.get("box", self.paths)

    def stand_in(self, **fields: object) -> registry.Machine:
        self.state.set_machine("box", can_stand_in=1, **fields)
        return self.box()


class SettingsAndGeneration(Case):
    def test_settings_start_at_their_defaults(self) -> None:
        self.assertEqual(
            self.state.home_settings(),
            {
                "copy_every": "15m",
                "hand_back": "ask",
                "stand_in_after_minutes": 30,
                "stand_in_start": "auto",
                "move_before_turn_off": "always",
                "hand_back_snoozed_until": "",
            },
        )

    def test_settings_saved_before_standing_in_by_itself_get_fresh_copies(self) -> None:
        # Saved by a version without stand_in_start, with daily copies, its default then.
        with self.state._connect() as conn:
            conn.execute(
                "INSERT INTO system_config (key, value_json, updated_at, updated_by) VALUES ('home_standby', ?, '', 'x')",
                ('{"copy_every": "daily", "hand_back": "ask", "stand_in_after_minutes": 5}',),
            )
        settings = self.state.home_settings()
        self.assertEqual((settings["stand_in_start"], settings["copy_every"]), ("auto", "15m"))
        self.assertEqual(settings["stand_in_after_minutes"], 5)

    def test_a_chosen_ask_keeps_the_chosen_copies(self) -> None:
        self.state.set_home_settings("dak", stand_in_start="ask", copy_every="daily")
        settings = self.state.home_settings()
        self.assertEqual((settings["stand_in_start"], settings["copy_every"]), ("ask", "daily"))

    def test_a_setting_takes_only_its_allowed_values(self) -> None:
        self.state.set_home_settings("dak", copy_every="hourly", stand_in_after_minutes=5)
        self.assertEqual(self.state.home_settings()["copy_every"], "hourly")
        self.assertEqual(self.state.home_settings()["stand_in_after_minutes"], 5)
        for key, value in (("copy_every", "yearly"), ("stand_in_after_minutes", 7), ("colour", "red")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.state.set_home_settings("dak", **{key: value})

    def test_the_first_home_is_the_usual_home_in_generation_one(self) -> None:
        self.assertTrue(registry.home(self.paths).preferred_home)
        self.assertFalse(self.box().preferred_home)
        self.assertEqual(self.state.home_epoch()["generation"], 1)
        self.assertEqual(self.state.home_epoch()["reason"], "install")

    def test_each_move_of_the_home_is_the_next_generation(self) -> None:
        self.assertEqual(self.state.set_home_epoch("box", "stand_in"), 2)
        self.assertEqual(self.state.set_home_epoch("home", "hand_back"), 3)
        self.assertEqual(self.state.set_home_epoch("box", "move", generation=7), 7)
        self.assertEqual(self.state.home_epoch()["machine_id"], "box")
        with self.assertRaises(ValueError):
            self.state.set_home_epoch("box", "because")

    def test_only_one_machine_is_the_usual_home(self) -> None:
        self.state.set_preferred_home("box")
        self.assertTrue(self.box().preferred_home)
        self.assertFalse(registry.home(self.paths).preferred_home)
        with self.assertRaises(LookupError):
            self.state.set_preferred_home("nowhere")

    def test_the_home_machine_never_sleeps(self) -> None:
        home = registry.home(self.paths)
        sleepy = registry.Machine(**{**home.__dict__, "power": "sleeps"})
        asleep, why = power.should_sleep(sleepy, power.Idle((), 99_999), NOW)
        self.assertFalse(asleep)
        self.assertIn("home machine", why)


class Passphrase(unittest.TestCase):
    def test_only_the_same_passphrase_matches_its_hash(self) -> None:
        text = passphrase.hash_text("correct horse battery")
        self.assertTrue(passphrase.valid_hash(text))
        self.assertTrue(passphrase.matches("correct horse battery", text))
        self.assertFalse(passphrase.matches("correct horse battery!", text))
        self.assertFalse(passphrase.matches("correct horse battery", "scrypt$1$1$1$zz$zz"))

    def test_a_short_passphrase_is_refused(self) -> None:
        self.assertTrue(passphrase.problem("short"))
        self.assertEqual(passphrase.problem("a long enough one"), "")


class AgentKeepsTheHash(Case):
    def test_the_hash_is_kept_privately_and_can_be_taken_away(self) -> None:
        agent = Agent(self.paths)
        agent.set_stand_in(passphrase.hash_text("correct horse battery"))
        path = self.paths.state / passphrase.FILE
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        with self.assertRaises(agent_module.BadRequest):  # looked up now: another test reloads the module
            agent.set_stand_in("not a hash")
        agent.set_stand_in("")
        self.assertFalse(path.exists())


class Timing(Case):
    def test_a_look_waits_for_the_interval_unless_the_machine_woke_since(self) -> None:
        machine = self.stand_in()
        machine = registry.Machine(**{**machine.__dict__, "state_since": iso(NOW - timedelta(days=2))})
        self.assertTrue(standby.should_look("daily", machine, None, NOW))
        self.assertFalse(standby.should_look("daily", machine, iso(NOW - timedelta(hours=2)), NOW))
        self.assertTrue(standby.should_look("daily", machine, iso(NOW - timedelta(hours=25)), NOW))
        woke = registry.Machine(**{**machine.__dict__, "state_since": iso(NOW - timedelta(minutes=5))})
        self.assertTrue(standby.should_look("daily", woke, iso(NOW - timedelta(hours=2)), NOW))
        self.assertFalse(standby.should_look("move_only", woke, None, NOW))

    def test_nothing_is_looked_at_for_an_asleep_or_unset_machine(self) -> None:
        self.assertFalse(standby.should_look("hourly", self.box(), None, NOW))
        machine = self.stand_in()
        asleep = registry.Machine(**{**machine.__dict__, "state": "asleep"})
        self.assertFalse(standby.should_look("hourly", asleep, None, NOW))
        self.assertFalse(standby.due("hourly", asleep, "new", NOW))

    def test_a_copy_is_due_only_for_a_change_and_at_most_once_an_interval(self) -> None:
        machine = self.stand_in(standby_copy_at=iso(NOW - timedelta(hours=3)), standby_copy_fingerprint="old")
        self.assertFalse(standby.due("daily", machine, "new", NOW))
        self.assertTrue(standby.due("hourly", machine, "new", NOW))
        self.assertFalse(standby.due("hourly", machine, "old", NOW))
        never = self.stand_in(standby_copy_at=None, standby_copy_fingerprint=None)
        self.assertTrue(standby.due("weekly", never, "new", NOW))


class Fingerprint(Case):
    def part(self) -> str:
        return standby._mu3lab_part(self.paths.state / "mu3lab.db")

    def test_status_history_and_machine_life_are_noise(self) -> None:
        before = self.part()
        records.put("status", "anything", {"at": "now"}, self.paths)
        self.state.set_machine("box", last_seen=iso(NOW), facts_json=json.dumps({"cores": 4}))
        self.state.set_machine_state("box", "asleep", now=iso(NOW))
        self.assertEqual(self.part(), before)

    def test_boards_settings_and_people_changes_count(self) -> None:
        before = self.part()
        records.put("home_board", "household", {"tiles": [1]}, self.paths)
        self.assertNotEqual(self.part(), before)
        again = self.part()
        self.state.set_home_settings("dak", hand_back="auto")
        self.assertNotEqual(self.part(), again)

    def test_homes_own_new_address_counts_and_another_machines_does_not(self) -> None:
        # The stand-in looks for home at the address in its copy before it takes over.
        before = self.part()
        self.state.set_machine("box", lan_ip="192.168.68.50")
        self.assertEqual(self.part(), before)
        self.state.set_machine("home", lan_ip="192.168.68.72")
        self.assertNotEqual(self.part(), before)

    def test_a_part_that_cannot_be_read_counts_as_changed(self) -> None:
        with (
            patch.object(standby, "_vault_part", side_effect=OSError("no docker")),
            patch.object(standby, "_sign_in_part", return_value=""),
        ):
            first = standby.fingerprint(self.paths)
            second = standby.fingerprint(self.paths)
        self.assertNotEqual(first, second)


class Tick(Case):
    def run_tick(self, fingerprint: str = "new", at: datetime = NOW) -> list[str]:
        with patch.object(standby.join, "queue") as queue:
            found = standby.tick(self.paths, now=at, store=MagicMock(), fingerprint_of=lambda *_a, **_k: fingerprint)
        self.queued = queue.call_args_list
        return found

    def test_a_changed_core_is_copied_to_a_machine_that_is_on(self) -> None:
        self.stand_in(standby_copy_at=iso(NOW - timedelta(days=2)), standby_copy_fingerprint="old")
        self.assertEqual(self.run_tick(), ["box"])
        self.assertEqual(self.queued[0].args[1:3], ("stand-in-copy", "box"))

    def test_a_machine_that_can_not_take_one_now_is_asked_again_at_the_next_look(self) -> None:
        self.stand_in(standby_copy_at=iso(NOW - timedelta(days=2)), standby_copy_fingerprint="old")
        self.assertEqual(standby.tick(self.paths, now=NOW, store=MagicMock(), skip={"box"}), [])
        self.assertEqual(self.run_tick(), ["box"])

    def test_while_a_machine_job_runs_it_looks_again_right_after(self) -> None:
        """A machine that came back is updated first: its changes then waited another 15 minutes to be combined."""
        self.stand_in(standby_copy_at=iso(NOW - timedelta(days=2)), standby_copy_fingerprint="old")
        with patch.object(standby.join, "machine_job_active", return_value=True):
            self.assertEqual(self.run_tick(), [])
        self.assertEqual(self.run_tick(at=NOW + timedelta(seconds=15)), ["box"])

    def test_nothing_is_copied_when_nothing_changed_and_the_look_waits_an_interval(self) -> None:
        self.state.set_home_settings("dak", copy_every="daily")
        self.stand_in(standby_copy_at=iso(NOW - timedelta(days=2)), standby_copy_fingerprint="same")
        self.assertEqual(self.run_tick("same"), [])
        self.assertEqual(self.run_tick("new", NOW + timedelta(hours=1)), [])  # daily: not looked at again yet
        self.assertEqual(self.run_tick("new", NOW + timedelta(hours=25)), ["box"])

    def test_a_sleeping_machine_is_never_woken_and_its_copy_waits_for_its_wake(self) -> None:
        self.stand_in(standby_copy_at=iso(NOW - timedelta(days=2)), standby_copy_fingerprint="same")
        self.run_tick("same")
        self.state.set_machine_state("box", "asleep", now=iso(NOW + timedelta(minutes=30)))
        self.assertEqual(self.run_tick("new", NOW + timedelta(hours=2)), [])
        self.state.set_machine_state("box", "on", now=iso(NOW + timedelta(hours=2, minutes=30)))
        self.assertEqual(self.run_tick("new", NOW + timedelta(hours=3)), ["box"])
        self.assertTrue(standby.status(self.paths)[0]["waiting"])


class SetupAndSwitchOff(Case):
    def test_setup_readies_the_machine_hands_over_the_hash_and_copies(self) -> None:
        calls: list[str] = []
        standby.save_passphrase("correct horse battery", self.paths)
        self.state.set_preferred_home("home")
        with patch.object(standby, "blockers", return_value=[]):
            standby.setup(
                self.box(),
                lambda _line: None,
                self.paths,
                ready_ssh=lambda _log: calls.append("ssh"),
                prepare=lambda *_a: calls.append("prepare"),
                send_hash=lambda _m, text, _p: calls.append("hash" if passphrase.valid_hash(text) else "bad"),
                kit=lambda *_a: calls.append("kit"),
                refresh=lambda *_a: calls.append("copy") or "",
            )
        self.assertEqual(calls, ["ssh", "prepare", "hash", "kit", "copy"])
        self.assertTrue(self.box().can_stand_in)

    def test_every_copy_first_lets_mu3lab_write_in_the_runtime_folder_of_both_machines(self) -> None:
        calls: list[str] = []
        layout = MagicMock(installed=())
        with (
            patch.object(standby, "items", return_value=[]),
            patch.object(standby.machine_layout, "gather", return_value=layout),
        ):
            standby.copy(
                self.stand_in(agent_version="v1"),
                lambda _line: None,
                self.paths,
                send=lambda *_a, **_k: calls.append("send"),
                fingerprint_of=lambda *_a, **_k: "now",
                open_root=lambda _paths, machines, _log: calls.append("open " + " ".join(m.id for m in machines)),
                taking_over=lambda _machine, _paths: False,
                combine=lambda machine, _paths, _log: calls.append("combine " + machine.id) or False,
                prepare=lambda machine, _paths, _log: calls.append("prepare " + machine.id),
            )
        self.assertEqual(calls, ["combine box", "open home box", "send", "prepare box"])
        self.assertEqual(self.box().standby_copy_fingerprint, "now")

    def test_after_an_update_the_stand_in_is_made_ready_for_the_new_version(self) -> None:
        """Its dashboard is built from its own checkout: a takeover would otherwise serve the old one."""
        prepared: list[str] = []

        def copy() -> None:
            with (
                patch.object(standby, "items", return_value=[]),
                patch.object(standby.machine_layout, "gather", return_value=MagicMock(installed=())),
            ):
                standby.copy(
                    self.box(),
                    lambda _line: None,
                    self.paths,
                    send=lambda *_a, **_k: None,
                    fingerprint_of=lambda *_a, **_k: "same",
                    open_root=lambda *_a: None,
                    taking_over=lambda _machine, _paths: False,
                    combine=lambda *_a: False,
                    prepare=lambda machine, _paths, _log: prepared.append(machine.agent_version),
                )

        def queued(moment: datetime) -> list[str]:
            with patch.object(standby.join, "queue"):
                return standby.tick(self.paths, now=moment, store=MagicMock(), fingerprint_of=lambda *_a, **_k: "same")

        self.stand_in(agent_version="v1")
        copy()
        copy()
        self.assertEqual(prepared, ["v1"])
        later = datetime.now(UTC) + timedelta(hours=1)
        self.assertEqual(queued(later), [])  # nothing changed
        self.state.set_machine("box", agent_version="v2")
        self.assertEqual(queued(later + timedelta(hours=1)), ["box"])
        copy()
        self.assertEqual(prepared, ["v1", "v2"])

    def test_a_machine_that_is_home_or_taking_over_is_never_copied_to(self) -> None:
        home = registry.home(self.paths)
        for machine, busy in ((home, False), (self.stand_in(), True)):
            with self.subTest(machine.id), self.assertRaises(standby.StandbyError):
                standby.copy(
                    machine,
                    lambda _line: None,
                    self.paths,
                    send=lambda *_a, **_k: self.fail("sent"),
                    fingerprint_of=lambda *_a, **_k: self.fail("looked"),
                    taking_over=lambda _machine, _paths, busy=busy: busy,
                )

    def test_setup_needs_a_passphrase_and_a_machine_that_can(self) -> None:
        with (
            patch.object(standby, "blockers", return_value=[]),
            self.assertRaisesRegex(standby.StandbyError, "passphrase"),
        ):
            standby.setup(self.box(), lambda _line: None, self.paths)
        with (
            patch.object(standby, "blockers", return_value=["Box needs updating first."]),
            self.assertRaisesRegex(standby.StandbyError, "updating"),
        ):
            standby.setup(self.box(), lambda _line: None, self.paths)
        with self.assertRaises(ValueError):
            standby.save_passphrase("short", self.paths)

    def test_switching_off_forgets_the_machine_and_takes_its_page_away(self) -> None:
        self.stand_in(standby_copy_fingerprint="x")
        sent: list[str] = []
        with patch.object(standby, "remove_kit") as remove_kit:
            standby.switch_off(
                self.box(), lambda _line: None, self.paths, send_hash=lambda _m, text, _p: sent.append(text)
            )
        self.assertEqual(sent, [""])
        self.assertFalse(self.box().can_stand_in)
        remove_kit.assert_called_once()


class Migration(unittest.TestCase):
    def test_an_installed_home_becomes_the_usual_home_in_generation_one(self) -> None:
        from ctl.store import db

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        conn = sqlite3.connect(Path(folder.name) / "old.db")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        files = sorted(db.MIGRATIONS.glob("[0-9]*.sql"))
        for file in files[:-1]:
            conn.executescript(file.read_text())
        conn.execute(
            "INSERT INTO machines (id, name, role, power, state, state_since, created_at, updated_at) "
            "VALUES ('home', 'Home', 'home', 'always_on', 'on', 'x', 'x', 'x')"
        )
        self.assertEqual(files[-1].name, "0014_home_handover.sql")
        conn.executescript(files[-1].read_text())
        self.assertEqual(conn.execute("SELECT preferred_home FROM machines").fetchone()[0], 1)
        epoch = conn.execute("SELECT generation, machine_id, reason FROM home_epoch").fetchone()
        self.assertEqual(tuple(epoch), (1, "home", "install"))


if __name__ == "__main__":
    unittest.main()
