"""Asking for the move of Mu3Lab's home, and the job itself: step order, rollback, the handover files (plan 14.6)."""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from ctl import power, power_wake
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, become_home, core_move, home_address, make_home
from ctl.machines.make_home import Choices, Effects, MakeHomePlan
from ctl.store.control_state import ControlState

NOW = "2026-12-03T10:00:00+00:00"
KEY = "ssh-ed25519 " + "A" * 60
CHANGE = home_address.AddressChange(
    "keep", old_dns_name="power-pc.t.ts.net", new_dns_name="dak-desktop.t.ts.net", done=()
)


def stub_plan(blockers: tuple[str, ...] = (), **backup: Any) -> MakeHomePlan:
    info = make_home.BackupInfo(True, "/srv/mu3lab/backups", "Backups", True, 1, "", "")
    return MakeHomePlan(
        "small",
        "Small",
        "big",
        "Big",
        (),
        0,
        (),
        (),
        0,
        info,
        (),
        "keep",
        "small",
        False,
        blockers,
        False,
        421,
    )


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        state = ControlState(self.paths.state / "mu3lab.db")
        state.ensure_home_machine("Big", "big")
        state.set_machine("big", dns_name="dak-desktop.t.ts.net", tailnet_ip="100.64.0.1")
        state.add_machine("small", "Small", NOW, node_id="n-small", tailnet_ip="100.64.0.2", dns_name="small.t.ts.net")
        state.set_machine_state("small", "on", now=NOW)
        state.add_machine("third", "Third", NOW, node_id="n-third", tailnet_ip="100.64.0.3", dns_name="third.t.ts.net")
        state.set_machine_state("third", "on", now=NOW)
        self.state = state


class RequestTests(Case):
    def request(self, choices: Choices | None = None, *, plan: MakeHomePlan | None = None, **options: Any):
        self.launched: list[list[str]] = []

        def launch(argv):
            self.launched.append(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(make_home, "plan", lambda *a, **k: plan or stub_plan()):
            return make_home.request(
                "small",
                choices or Choices("keep", "power-pc"),
                "dak",
                paths=self.paths,
                launch=options.pop("launch", launch),
                active=lambda: False,
                can_rename=options.pop("can_rename", lambda: True),
                **options,
            )

    def test_a_good_request_writes_the_record_and_starts_the_unit(self) -> None:
        shown = self.request()
        self.assertEqual((shown["state"], shown["step"], shown["target_name"]), ("running", "queued", "Small"))
        self.assertEqual(shown["address"], "https://dak-desktop.t.ts.net:8446")
        self.assertEqual(shown["minutes"], 8)
        (argv,) = self.launched
        self.assertEqual(argv[:4], ["systemd-run", "--user", "--collect", "--unit=mu3lab-make-home"])
        self.assertIn(f"--setenv=MU3LAB_RUNTIME_ROOT={self.paths.root}", argv)
        self.assertEqual(argv[-3:], ["-m", "ctl.machines.make_home", "run"])
        saved = make_home.read_record(self.paths)
        self.assertEqual(saved["choices"]["keep_name"], "power-pc")
        self.assertNotIn("choices", make_home.status(self.paths))  # not shown to anyone
        self.assertNotIn("ports", make_home.status(self.paths))

    def test_the_address_of_the_targets_own_name_is_what_people_use_after(self) -> None:
        shown = self.request(Choices("target"))
        self.assertEqual(shown["address"], "https://small.t.ts.net:8446")

    def test_a_blocker_of_the_plan_stops_it_and_nothing_is_written(self) -> None:
        with self.assertRaises(make_home.MakeHomeError) as caught:
            self.request(plan=stub_plan(("Small is asleep. Wake it first.",)))
        self.assertEqual(
            (str(caught.exception), caught.exception.code), ("Small is asleep. Wake it first.", "make_home_blocked")
        )
        self.assertEqual(self.launched, [])
        self.assertEqual(make_home.read_record(self.paths), {})

    def test_without_rename_permission_the_new_home_keeps_its_own_name(self) -> None:
        shown = self.request(Choices("keep", "power-pc"), can_rename=lambda: False)
        self.assertEqual(shown["address"], "https://small.t.ts.net:8446")
        self.assertEqual(make_home.read_record(self.paths)["choices"]["address"], "target")

    def test_the_old_home_takes_the_new_homes_name_when_none_is_given(self) -> None:
        self.request(Choices("keep", ""))
        self.assertEqual(make_home.read_record(self.paths)["choices"]["keep_name"], "small")

    def test_a_name_that_cannot_be_used_for_the_old_machine_is_refused(self) -> None:
        for name in ("Power PC", "dak-desktop"):
            with self.assertRaises(make_home.MakeHomeError, msg=name) as caught:
                self.request(Choices("keep", name))
            self.assertEqual(caught.exception.code, "invalid_name")

    def test_another_machine_that_is_asleep_must_be_woken_first(self) -> None:
        self.state.set_machine_state("third", "asleep", now=NOW)
        with self.assertRaisesRegex(make_home.MakeHomeError, "Third must be on first"):
            self.request()

    def test_a_move_already_running_is_refused(self) -> None:
        with (
            patch.object(make_home, "plan", lambda *a, **k: stub_plan()),
            self.assertRaisesRegex(make_home.MakeHomeError, "already moving"),
        ):
            make_home.request("small", Choices(), "dak", paths=self.paths, active=lambda: True)

    def test_a_unit_that_would_not_start_is_written_as_failed(self) -> None:
        with self.assertRaisesRegex(make_home.MakeHomeError, "couldn't start the move: exists"):
            self.request(launch=lambda argv: SimpleNamespace(returncode=1, stdout="", stderr="exists"))
        self.assertEqual(make_home.read_record(self.paths)["state"], "failed")

    def test_a_backup_choice_only_counts_when_the_backups_have_a_drive_of_their_own(self) -> None:
        plan = stub_plan()
        together = make_home.BackupInfo(True, "/srv/mu3lab/backups", "", False, 1, "", "")
        self.request(Choices("target", "", "new", "d"), plan=plan.__class__(**{**plan.__dict__, "backup": together}))
        self.assertEqual(make_home.read_record(self.paths)["choices"]["backup"], "")
        self.request(Choices("target", "", "copy", "d"))
        self.assertEqual(make_home.read_record(self.paths)["choices"]["backup"], "copy")


class Fakes(Effects):
    """Every outside effect, in the order it happens; ``fail`` names the call that raises."""

    def __init__(self, paths: RuntimePaths, *, fail: str = "", unsure: bool = False) -> None:
        self.paths, self.fail, self.unsure = paths, fail, unsure
        self.calls: list[str] = []
        self.sent: dict[str, Any] = {}
        self.stamp, self.last = 0, ""
        self.now = 0.0
        self.items = lambda target, choices, paths_, log: ([], {"choice": "new"}, ["immich"])
        self.ready_ssh = lambda log: self.note("ready_ssh")
        self.open_root = lambda paths_, machines, log: self.note(f"open_root {' '.join(m.id for m in machines)}")
        self.agent = self._agent
        self.agent_record = self._record
        self.combine = lambda target, paths_, log: False
        self.copy_core = lambda items, target, log, final: self.note(f"copy_core final={final}")
        self.receiving = lambda items, target, log: contextlib.nullcontext()
        self.compare_core = lambda *a: self.note("compare_core") or (["x differs"] if fail == "differs" else [])
        self.stop_core = lambda log, paths_: self.note("stop_core")
        self.start_core = lambda log, paths_, before_proxy=None: (
            self.note("start_core"),
            before_proxy and before_proxy(),
        )
        self.jobs_busy = lambda paths_: self.note("jobs_busy") or (1 if fail == "busy" else 0)
        self.prepare_wake = lambda paths_, log: self.note("prepare_wake")
        self.ports = lambda paths_: [19460, 8443]
        self.wake_start = lambda log: self.note("wake_start")
        self.wake_answers = lambda: True
        self.wake_stop = lambda log: self.note("wake_stop")
        self.write_helper = self._write_helper
        self.authorize_key = lambda paths_, ip: self.note(f"authorize_key {ip}")
        self.remove_key = lambda paths_: self.note("remove_key")
        self.start_handover = lambda paths_, ip, log: self.note("start_handover")
        self.stop_handover = lambda log: self.note("stop_handover")
        self.remove_helper = lambda paths_: self.note("remove_helper")
        self.tell_home = lambda machine, ip, paths_: self.note(f"tell_home {machine.id} {ip}")
        self.can_rename = lambda: True
        self.node_id = lambda: "nOLD"
        self.move_address = self._move
        self.undo_address = lambda change, log: self.note("undo_address")
        self.old_facts = lambda paths_: {
            "facts": {
                "tailnet_ip": "100.64.0.1",
                "ssh_user": "dak",
                "ssh_host_key": KEY + " root@box",
                "lan": {"ip": "192.168.1.5"},
            },
            "node_id": "nOLD",
            "version": "v1",
        }
        self.swap_state = lambda paths_: self.note("swap_state")
        self.finish_here = lambda paths_, log: self.note("finish_here")
        self.next_generation = lambda paths_: 2
        self.ready_stand_in = lambda paths_: self.note("ready_stand_in")
        self.dump = lambda paths_, log: self.note("dump") or fail != "no dump"
        self.keep_copy = lambda paths_, address, generation, log: self.note(f"keep_copy {address} {generation}")
        self.sleep = lambda seconds: setattr(self, "now", self.now + seconds)
        self.clock = lambda: self.now

    def note(self, call: str) -> None:
        self.calls.append(call)
        if call.split()[0] == self.fail:
            raise make_home.MakeHomeError(f"{self.fail} failed.")

    def _write_helper(self, paths_, mid, ip, dns):
        self.note(f"write_helper {mid} {ip}")
        (paths_.root / make_home.HELPER).mkdir(exist_ok=True)  # where the record is carried over
        return "t" * 64

    def _move(self, old, new, choice, log, **options):
        self.note("move_address")
        return CHANGE

    def _agent(self, machine, action, body, paths_):
        self.stamp += 1
        self.last = action
        self.sent[action] = body
        self.calls.append(f"agent {action}")
        if self.fail == f"agent_{action}":
            raise agent_client.MachineUnreachable(machine.name, "no answer")

    def _record(self, machine, paths_):
        if not self.last:
            return {}
        failed = self.fail == f"record_{self.last}"
        running = self.unsure and self.last == "start"
        return {
            "action": self.last,
            "updated_at": str(self.stamp),
            "state": "running" if running else "failed" if failed else "done",
            "error": "it broke" if failed else "",
            "detail": f"{self.last} going",
        }


class RunCase(Case):
    def setUp(self) -> None:
        super().setUp()
        make_home.write_record(
            self.paths,
            state="running",
            step="queued",
            target="small",
            target_name="Small",
            choices=Choices("keep", "power-pc", "new").__dict__,
            paused=False,
        )

    def go(self, **options: Any) -> Fakes:
        fx = Fakes(self.paths, **options)
        make_home.run(self.paths, lambda _line: None, fx)
        return fx

    def record(self) -> dict[str, Any]:
        return make_home.read_record(self.paths)


SUCCESS = [
    "ready_ssh",
    "open_root big small",
    "agent prepare",
    "copy_core final=False",
    "jobs_busy",
    "prepare_wake",
    "stop_core",
    "wake_start",
    "copy_core final=True",
    "compare_core",
    "write_helper big 100.64.0.2",
    "authorize_key 100.64.0.2",
    "start_handover",
    "tell_home third 100.64.0.2",
    "move_address",
    "agent start",
    "swap_state",
    "finish_here",
]


class StepOrderTests(RunCase):
    def test_the_steps_run_in_the_plans_order_and_the_record_says_done(self) -> None:
        fx = self.go()
        self.assertEqual(fx.calls, SUCCESS)
        record = self.record()
        self.assertEqual((record["state"], record["step"], record["paused"]), ("done", "done", False))
        self.assertEqual(record["address"], "https://dak-desktop.t.ts.net:8446")

    def test_the_moving_page_has_what_it_needs_while_paused(self) -> None:
        seen: list[dict[str, Any]] = []
        fx = Fakes(self.paths)
        fx.wake_start = lambda log: seen.append(power_wake.Wake(self.paths.root, self.paths.state).status())
        make_home.run(self.paths, lambda _line: None, fx)
        self.assertEqual((seen[0]["state"], seen[0]["target_name"], seen[0]["wake"]), ("moving", "Small", True))
        self.assertEqual(make_home.read_record(self.paths)["ports"], [19460, 8443])

    def test_the_start_carries_what_only_the_old_home_knows_and_the_choices(self) -> None:
        fx = self.go()
        sent = fx.sent["start"]
        become_home.check_input(sent)  # the new home accepts it
        self.assertEqual(sent["old_home"]["agent_token"], "t" * 64)  # the helper agent's token
        self.assertEqual(sent["old_home"]["ssh_host_key"], KEY)
        self.assertEqual(sent["old_home"]["fields"]["lan_ip"], "192.168.1.5")
        self.assertEqual(sent["stayed"], ["immich"])
        self.assertEqual(sent["backup"], {"choice": "new"})
        self.assertEqual(
            sent["address"],
            {"choice": "keep", "old_dns_name": "power-pc.t.ts.net", "new_dns_name": "dak-desktop.t.ts.net"},
        )
        self.assertNotIn("ssh_host_key", json.loads(sent["old_home"]["fields"]["facts_json"]))

    def test_the_target_s_progress_is_followed_and_its_failure_is_the_reason(self) -> None:
        self.go(fail="record_prepare")
        self.assertIn("Small couldn't finish: it broke", self.record()["error"])

    def test_a_target_that_never_answers_is_given_up_on_after_a_while(self) -> None:
        self.go(fail="agent_prepare")
        self.assertEqual(self.record()["state"], "rolled_back")
        self.assertIn("Small didn't answer", self.record()["error"])


class RollbackTests(RunCase):
    def test_without_an_ssh_server_nothing_is_asked_of_the_new_home_or_paused(self) -> None:
        fx = self.go(fail="ready_ssh")
        self.assertEqual(fx.calls, ["ready_ssh"])
        self.assertEqual((self.record()["state"], self.record()["paused"]), ("rolled_back", False))

    """A failure before the new home started puts back exactly what was done, newest first."""

    def calls_after(self, fx: Fakes, first: str) -> list[str]:
        return fx.calls[fx.calls.index(first) + 1 :]

    def test_a_failure_in_prepare_changes_nothing_here(self) -> None:
        fx = self.go(fail="agent_prepare")
        self.assertEqual(fx.calls, SUCCESS[:3])
        self.assertEqual(self.record()["state"], "rolled_back")
        self.assertTrue(self.record()["error"].startswith("Mu3Lab stayed on Big:"))

    def test_a_failure_in_the_first_copy_changes_nothing_here_either(self) -> None:
        fx = self.go(fail="copy_core")
        self.assertEqual(fx.calls, SUCCESS[:4])

    def test_a_failure_while_pausing_starts_the_core_again(self) -> None:
        fx = self.go(fail="stop_core")
        self.assertEqual(
            self.calls_after(fx, "stop_core"), ["start_core", "wake_stop", "wake_stop"]
        )  # the page lets go before Caddy, and once more to be sure

    def test_a_task_that_started_meanwhile_stops_the_move_before_anything_is_paused(self) -> None:
        fx = self.go(fail="busy")
        self.assertEqual(fx.calls[-1], "jobs_busy")
        self.assertIn("1 task started", self.record()["error"])

    def test_a_copy_that_does_not_match_rolls_back_the_pause(self) -> None:
        fx = self.go(fail="differs")
        self.assertEqual(self.calls_after(fx, "compare_core"), ["start_core", "wake_stop", "wake_stop"])
        self.assertIn("x differs", self.record()["error"])

    def test_a_failure_while_getting_this_machine_ready_removes_what_was_made_and_tells_the_others_back(self) -> None:
        fx = self.go(fail="start_handover")
        self.assertEqual(
            self.calls_after(fx, "start_handover"),
            ["stop_handover", "remove_key", "remove_helper", "start_core", "wake_stop", "wake_stop"],
        )

    def test_a_failure_telling_another_machine_puts_its_address_back_first(self) -> None:
        fx = self.go(fail="tell_home")
        # tell_home raised on the first call, so the machine is on the list and is told the old address again.
        self.assertEqual(
            self.calls_after(fx, "tell_home third 100.64.0.2"),
            [
                "tell_home third 100.64.0.1",
                "stop_handover",
                "remove_key",
                "remove_helper",
                "start_core",
                "wake_stop",
                "wake_stop",
            ],
        )

    def test_a_failure_moving_the_address_undoes_it_then_the_rest(self) -> None:
        fx = self.go(fail="move_address")
        # The fake raises before returning a change, so there is nothing to undo; the rest is put back.
        self.assertEqual(
            self.calls_after(fx, "move_address"),
            [
                "tell_home third 100.64.0.1",
                "stop_handover",
                "remove_key",
                "remove_helper",
                "start_core",
                "wake_stop",
                "wake_stop",
            ],
        )

    def test_a_failure_of_the_new_home_aborts_it_and_undoes_the_address_first(self) -> None:
        fx = self.go(fail="record_start")
        self.assertEqual(
            self.calls_after(fx, "agent start"),
            [
                "agent abort",
                "undo_address",
                "tell_home third 100.64.0.1",
                "stop_handover",
                "remove_key",
                "remove_helper",
                "start_core",
                "wake_stop",
                "wake_stop",
            ],
        )
        record = self.record()
        self.assertEqual((record["state"], record["paused"]), ("rolled_back", False))
        self.assertEqual(record["error"], "Mu3Lab stayed on Big: Small couldn't finish: it broke")

    def test_a_step_that_cannot_be_undone_does_not_stop_the_others_and_is_named(self) -> None:
        fx = Fakes(self.paths, fail="record_start")
        fx.undo_address = lambda change, log: (_ for _ in ()).throw(home_address.AddressError("rename failed"))
        make_home.run(self.paths, lambda _line: None, fx)
        self.assertIn("start_core", fx.calls)
        self.assertIn("Putting the machines' names back: rename failed", self.record()["error"])

    def test_a_new_home_that_does_not_say_whether_it_finished_is_not_rolled_back(self) -> None:
        fx = self.go(unsure=True)
        self.assertNotIn("start_core", fx.calls)
        self.assertNotIn("agent abort", fx.calls)
        record = self.record()
        self.assertEqual(record["state"], "failed")
        self.assertIn("Nothing was undone", record["error"])

    def test_a_failure_after_the_new_home_started_is_reported_not_rolled_back(self) -> None:
        fx = self.go(fail="finish_here")
        self.assertNotIn("start_core", fx.calls)
        record = self.record()
        self.assertEqual(record["state"], "failed")
        self.assertIn("Small is the home machine now, but finishing on Big failed", record["error"])
        self.assertIn("tailscale serve reset", record["error"])


class HelperFilesTests(Case):
    def test_the_helper_state_names_the_new_home_and_holds_a_fresh_token(self) -> None:
        token = make_home.write_helper(self.paths, "big", "100.64.0.2", "small.t.ts.net")
        folder = self.paths.root / "state.helper"
        settings = json.loads((folder / "agent.json").read_text())
        self.assertEqual(
            settings,
            {"home_dns_name": "small.t.ts.net", "home_tailnet_ip": "100.64.0.2", "machine_id": "big"},
        )
        self.assertEqual((folder / "agent.token").read_text().strip(), token)
        self.assertRegex(token, r"[0-9a-f]{64}")
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for name in ("agent.json", "agent.token"):
            self.assertEqual((folder / name).stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(make_home.write_helper(self.paths, "big", "100.64.0.2", "small.t.ts.net"), token)
        self.assertTrue((self.paths.state / "mu3lab.db").is_file())  # home's own state is untouched

    def test_the_agent_there_answers_from_the_helper_state_and_trusts_only_the_new_home(self) -> None:
        from ctl.machines.agent import Agent

        token = make_home.write_helper(self.paths, "big", "100.64.0.2", "small.t.ts.net")
        agent = Agent(make_home.helper_paths(self.paths), Path(self.paths.root / "ssh"))
        self.assertTrue(agent.allows("100.64.0.2", f"Bearer {token}"))
        self.assertFalse(agent.allows("100.64.0.1", f"Bearer {token}"))

    def test_homes_key_is_authorized_for_the_new_home_only_and_removed_again(self) -> None:
        ssh = self.paths.root / "ssh"
        ssh.mkdir()
        (ssh / "authorized_keys").write_text("ssh-ed25519 OTHER mine\n")
        make_home.authorize_key(self.paths, "100.64.0.2", ssh, KEY)
        lines = (ssh / "authorized_keys").read_text().splitlines()
        self.assertEqual(lines[0], "ssh-ed25519 OTHER mine")
        self.assertEqual(lines[1], f'restrict,from="100.64.0.2",command="docker system dial-stdio" {KEY} mu3lab-home')
        make_home.remove_key(self.paths, ssh)
        self.assertEqual((ssh / "authorized_keys").read_text(), "ssh-ed25519 OTHER mine\n")

    def test_the_temporary_agent_is_its_own_unit_reading_the_helper_state(self) -> None:
        argv = make_home.handover_argv(self.paths)
        self.assertIn("--unit=mu3lab-agent-handover", argv)
        self.assertEqual(argv[-4:], ["-m", "ctl.machines.agent", "--state", str(self.paths.root / "state.helper")])

    def test_the_swap_keeps_homes_state_aside_and_the_helper_state_takes_its_place(self) -> None:
        make_home.write_helper(self.paths, "big", "100.64.0.2", "small.t.ts.net")
        make_home._swap_state(self.paths)
        root = self.paths.root
        self.assertTrue((root / "state.previous-home" / "mu3lab.db").is_file())
        self.assertEqual((root / "state.previous-home").stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads((self.paths.state / "agent.json").read_text())["machine_id"], "big")
        self.assertFalse((root / "state.helper").exists())
        make_home.write_helper(self.paths, "big", "100.64.0.2", "x")
        with self.assertRaisesRegex(make_home.MakeHomeError, "left from an earlier move"):
            make_home._swap_state(self.paths)


class StartInputTests(unittest.TestCase):
    def test_a_host_key_that_cannot_be_read_stops_it(self) -> None:
        old = SimpleNamespace(id="big", tailnet_ip="100.64.0.1", dns_name="d.ts.net")
        with self.assertRaises(make_home.MakeHomeError):
            make_home.start_input(
                old,
                {"facts": {}},
                token="t",
                link_token="l",
                staying=[],
                change=CHANGE,
                backup={},  # type: ignore[arg-type]
            )

    def test_the_new_home_accepts_or_refuses_the_backup_and_address_fields(self) -> None:
        base = {
            "old_home": {
                "id": "big",
                "fields": {"tailnet_ip": "100.64.0.1"},
                "agent_token": "a",
                "ssh_host_key": "k",
            },
            "stayed": [],
        }
        good = [
            {},
            {"backup": {"choice": "new"}},
            {"backup": {"choice": "copy", "path": "/mnt/x/mu3lab-backups", "drive_name": "X"}},
            {"address": {"choice": "target", "old_dns_name": "a.ts.net", "new_dns_name": ""}},
        ]
        bad = [
            {"backup": {"choice": "maybe"}},
            {"backup": {"choice": "copy", "path": "relative"}},
            {"backup": {"choice": "copy", "path": "/mnt/../etc"}},
            {"backup": "new"},
            {"address": {"choice": "keep", "old_dns_name": "bad name; rm"}},
            {"address": {"choice": "swap"}},
        ]
        for extra in good:
            become_home.check_input({**base, **extra})
        for extra in bad:
            with self.assertRaises(become_home.BecomeHomeError, msg=extra):
                become_home.check_input({**base, **extra})


class WakePageMovingTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.wake = power_wake.Wake(Path("/unused"), self.state)

    def write(self, **record: Any) -> None:
        (self.state / power_wake.MOVE_RECORD).write_text(json.dumps(record))

    def test_the_page_names_the_target_and_the_minutes_and_follows_the_job(self) -> None:
        self.write(
            paused=True,
            state="running",
            step="final_copy",
            detail="Copying what changed",
            target_name="Small",
            minutes=8,
            ports=[19460],
            choices={"x": 1},
        )
        shown = self.wake.status()
        self.assertEqual(
            shown,
            {
                "state": "moving",
                "step": "final_copy",
                "detail": "Copying what changed",
                "target_name": "Small",
                "minutes": 8,
                "wake": True,
            },
        )
        self.assertIn("Mu3Lab is moving to ", power_wake.PAGE)  # the page's own wording
        self.assertIn("Back in about ", power_wake.PAGE)

    def test_there_is_no_turn_on_while_moving(self) -> None:
        self.write(paused=True)
        ok, message = self.wake.turn_on()
        self.assertFalse(ok)
        self.assertIn("moving", message)

    def test_a_record_that_is_not_paused_is_the_normal_page(self) -> None:
        self.write(paused=False, state="done")
        self.assertIsNone(self.wake.moving())
        self.assertEqual(self.wake.status(), {"state": "on", "wake": True})

    def test_the_page_reads_the_record_the_job_writes(self) -> None:
        self.assertEqual(power_wake.MOVE_RECORD, make_home.RECORD)

    def test_the_record_gives_the_page_its_ports(self) -> None:
        self.write(paused=True, ports=[8443, 19460])
        self.assertEqual(self.wake.moving()["ports"], [8443, 19460])  # type: ignore[index]


class CoreRestartHookTests(unittest.TestCase):
    def test_start_core_lets_the_page_go_just_before_the_front_door(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            paths = RuntimePaths(Path(folder) / "mu3lab")
            paths.state.mkdir(parents=True)
            stopped = [{"name": "c", "project": "mu3lab-caddy", "rank": power.PROXY, "level": 0}]
            (paths.state / core_move.STOPPED).write_text(json.dumps({"containers": stopped}))
            events: list[str] = []
            with (
                patch.object(
                    power, "start_levels", lambda items, log: events.append(f"start {[i['rank'] for i in items]}")
                ),
                patch.object(power, "wait_core_healthy"),
                patch.object(power, "_systemctl", lambda *a, log: True),
                patch.object(power, "_wait_until", lambda check, seconds: True),
            ):
                core_move.start_core(
                    lambda _line: None, paths, services=[], before_proxy=lambda: events.append("page lets go")
                )
        self.assertEqual(events[-2:], ["page lets go", f"start [{power.PROXY}]"])


class BackupChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.run_ = become_home.Run(self.paths, {}, lambda _line: None, Effects())  # type: ignore[arg-type]

    def apply(self, backup: dict[str, str]) -> None:
        self.run_.data = {"backup": backup}
        become_home.apply_backup(self.run_)

    def test_a_copy_becomes_the_backup_folder_with_the_copy_s_own_marker(self) -> None:
        from ctl.backup import backup_location

        copied = self.paths.root / "drive" / "mu3lab-backups"
        copied.mkdir(parents=True)
        (copied / backup_location.MARKER).write_text("abc123\n")
        self.apply({"choice": "copy", "path": str(copied), "drive_name": "Storage"})
        self.assertEqual(backup_location.folder(self.paths), copied)
        self.assertEqual(backup_location._pointer(self.paths)["id"], "abc123")
        self.assertEqual(backup_location._pointer(self.paths)["name"], "Storage")

    def test_a_copy_that_did_not_arrive_stops_the_start(self) -> None:
        with self.assertRaises(become_home.BecomeHomeError):
            self.apply({"choice": "copy", "path": str(self.paths.root / "nowhere")})

    def test_new_backups_clear_the_old_homes_place_so_the_usual_folder_is_used(self) -> None:
        from ctl.backup import backup_location

        (self.paths.state / backup_location.POINTER).write_text(json.dumps({"path": "/mnt/old", "id": "x"}))
        self.apply({"choice": "new"})
        self.assertEqual(backup_location.folder(self.paths), self.paths.backups)

    def test_no_choice_leaves_it_alone(self) -> None:
        from ctl.backup import backup_location

        (self.paths.state / backup_location.POINTER).write_text(json.dumps({"path": "/mnt/old", "id": "x"}))
        self.apply({})
        self.assertEqual(backup_location.folder(self.paths), Path("/mnt/old"))


if __name__ == "__main__":
    unittest.main()


class OldHomeStandsInTests(RunCase):
    """Plan 16.6: when the new home stood in for this one, this one stands in for it afterwards."""

    def test_the_old_home_gets_its_page_and_keeps_its_core_as_the_copy(self) -> None:
        self.state.set_machine("small", can_stand_in=1)
        fx = self.go()
        # Its databases are saved while it still has its state: standing in starts from those.
        self.assertEqual(
            fx.calls[-5:], ["ready_stand_in", "dump", "swap_state", "finish_here", "keep_copy 100.64.0.2 2"]
        )
        self.assertEqual(fx.sent["start"]["old_stands_in"], True)
        self.assertEqual(fx.sent["start"]["generation"], 2)

    def test_a_core_whose_databases_could_not_be_saved_is_kept_but_never_served_from(self) -> None:
        self.state.set_machine("small", can_stand_in=1)
        fx = self.go(fail="no dump")
        self.assertEqual(fx.calls[-1], "keep_copy  2")
        self.assertEqual(self.record()["state"], "done")

    def test_whatever_goes_wrong_saving_them_the_move_still_finishes(self) -> None:
        """The new home serves already: stopping here would leave two."""
        with patch.object(make_home.own_version, "write_dumps", side_effect=StopIteration):
            self.assertFalse(make_home._dump(self.paths, lambda _line: None))

    def test_a_plain_move_leaves_neither(self) -> None:
        fx = self.go()
        self.assertNotIn("ready_stand_in", fx.calls)
        self.assertEqual(fx.sent["start"]["old_stands_in"], False)

    def test_the_kept_core_waits_where_a_copy_would_land(self) -> None:
        (self.paths.root / make_home.PREVIOUS).mkdir()
        make_home._keep_copy(self.paths, "", 2, print)
        self.assertTrue((self.paths.root / "state.incoming").is_dir())
        self.assertFalse((self.paths.root / make_home.PREVIOUS).exists())

    def test_a_kept_core_that_could_not_be_made_ready_is_not_left_half_changed(self) -> None:
        (self.paths.root / make_home.PREVIOUS).mkdir()
        with patch.object(make_home.own_version, "become_copy", side_effect=RuntimeError("no such machine")):
            make_home._keep_copy(self.paths, "100.64.0.2", 2, lambda _line: None)
        self.assertEqual(list(self.paths.root.glob("state.incoming*")), [])
        self.assertFalse((self.paths.root / make_home.PREVIOUS).exists())  # nor in the next move's way

    def test_the_kept_core_replaces_an_older_copy_so_the_next_move_is_not_blocked(self) -> None:
        for name in (make_home.PREVIOUS, "state.incoming"):
            (self.paths.root / name).mkdir()
            (self.paths.root / name / "from").write_text(name)
        # Files of root's, which this user can't delete (found on the real machine, 2026-12-17).
        locked = self.paths.root / "state.incoming" / "kopia" / "cache"
        (locked / "inside").mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(lambda: [p.chmod(0o700) for p in self.paths.root.glob("state.incoming.old-*/kopia/cache")])
        removed: list[str] = []

        def mover(arguments, mounts, log, *, shell):
            removed.append(arguments[0])
            self.assertEqual(mounts, [(self.paths.root, "/runtime", False)])

        with patch.object(make_home.core_move.transfer, "mover", mover):
            make_home._keep_copy(self.paths, "", 2, print)
        self.assertFalse((self.paths.root / make_home.PREVIOUS).exists())
        self.assertEqual((self.paths.root / "state.incoming" / "from").read_text(), make_home.PREVIOUS)
        self.assertEqual(len(removed), 1)
        self.assertRegex(removed[0], r"^rm -rf -- /runtime/state\.incoming\.old-[0-9-]+$")

    def test_a_folder_left_from_an_earlier_move_stops_it_before_anything_is_done(self) -> None:
        (self.paths.root / make_home.PREVIOUS).mkdir()
        fx = self.go()
        self.assertNotIn("stop_core", fx.calls)
        self.assertIn("left from an earlier move", make_home.read_record(self.paths)["error"])

    def test_a_move_for_a_while_leaves_kopia_out(self) -> None:
        services = [SimpleNamespace(id="kopia-ui"), SimpleNamespace(id="authentik")]
        with patch.object(make_home.backup_service, "service_id", return_value="kopia-ui"):
            self.assertEqual([s.id for s in make_home.moving_services(services, False)], ["authentik"])
            self.assertEqual(len(make_home.moving_services(services, True)), 2)
