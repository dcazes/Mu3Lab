"""A computer that was replaced while it was off, and now serves alone, takes Mu3Lab's address back (plan 16.17).

Databases are real files; Tailscale and the other machine are fakes that remember each device's name.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import address_back, become_home, home_address, home_guard, readdress, registry, stand_in_page, upkeep
from ctl.sharing import tailscale_share
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

NOW = "2026-12-23T10:00:00+00:00"
ADDRESS = "mu3lab.t.ts.net"


class Case(unittest.TestCase):
    """Small is home in its own books. Big stood in while it was off and has the address; now Big is off."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Small", "small")
        self.state.set_machine("small", node_id="nSmall", tailnet_ip="100.64.0.2", dns_name=ADDRESS)
        self.state.add_machine("big", "Big", NOW, node_id="nBig", tailnet_ip="100.64.0.1", dns_name="mu3lab-1.t.ts.net")
        self.state.set_machine("big", can_stand_in=1)
        self.state.set_home_epoch("small", "stand_in", 4)
        records.put(*readdress.RENDERED, {"address": ADDRESS}, self.paths)
        self.may_rename(True)

        self.names = {"nSmall": "mu3lab-1", "nBig": "mu3lab"}
        self.online: dict[str, bool | None] = {"": True, "nBig": False}
        self.on_lan = False  # Big answers on the home network
        self.big_agent: dict[str, Any] = {}  # what Big's agent says about standing in; {} when none answers
        self.big_serves: dict[str, Any] = {}  # the generation Big serves; {} when it isn't home
        self.big_page: dict[str, Any] = {}  # Big's wake page
        self.refuse_after = 9  # Tailscale refuses once this many renames were done
        for target, name, fake in (
            (home_address, "_status", self.status),
            (tailscale_share, "rename_device", self.rename),
            (address_back, "tailnet_online", lambda node="": self.online.get(node)),
            (stand_in_page, "answers", lambda _ip, _port: self.on_lan),
            (urllib.request, "urlopen", self.answer),
            (home_address.time, "sleep", lambda _s: None),
        ):
            patcher = patch.object(target, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def may_rename(self, allowed: bool) -> None:
        key = {"client_id": "id", "client_secret": "not-a-secret", "renames": allowed}
        SecretStore(self.paths).put(tailscale_share.SCOPE, tailscale_share.NAME, key)

    def answer(self, url: str, timeout: float) -> io.BytesIO:
        """What Big says at each of its doors; nothing there when it is off or has nothing to say."""
        if url.endswith("/stand-in/status"):
            said = self.big_agent
        elif url.endswith("/api/v1/power"):
            self.assertTrue(url.startswith(f"https://{ADDRESS}"))
            said = self.big_page
        else:
            said = self.big_serves
        if not said:
            raise OSError("no answer")
        return io.BytesIO(json.dumps(said).encode())

    def status(self) -> str:
        own, big = ({"ID": node, "DNSName": f"{self.names[node]}.t.ts.net."} for node in ("nSmall", "nBig"))
        return json.dumps({"Self": own, "Peer": {"key": big}})

    def rename(self, node: str, name: str, _paths: Any = None) -> None:
        if self.refuse_after == 0:
            raise tailscale_share.TailscaleError("no internet")
        self.assertNotIn(name, [label for other, label in self.names.items() if other != node])  # names are unique
        self.refuse_after -= 1
        self.names[node] = name

    def take(self, **options: Any) -> str:
        return address_back.take_back(self.paths, lambda _line: None, **options)

    def generation(self) -> int:
        return int(self.state.home_epoch()["generation"])


class TakingBack(Case):
    def test_alone_it_serves_at_the_usual_address_again(self) -> None:
        self.assertEqual(self.take(), "back")
        self.assertEqual(self.names, {"nSmall": "mu3lab", "nBig": "mu3lab-1"})
        rows = {machine.id: machine.dns_name for machine in registry.all_machines(self.paths)}
        self.assertEqual(rows, {"small": ADDRESS, "big": "mu3lab-1.t.ts.net"})

    def test_the_machine_that_had_it_gives_way_when_they_meet(self) -> None:
        """Big serves generation 5 since it stood in; the one with the address must be the newer of the two."""
        self.take()
        self.assertGreater(self.generation(), 5)
        self.assertEqual(home_guard.read(self.paths.state), self.generation())
        self.assertEqual(self.take(), "")  # and that happens once
        self.assertEqual(self.generation(), 6)

    def test_with_its_own_address_nothing_is_touched(self) -> None:
        self.names = {"nSmall": "mu3lab", "nBig": "mu3lab-1"}
        self.assertEqual(self.take(), "")
        self.assertEqual(self.generation(), 4)

    def test_a_name_an_administrator_changed_by_hand_stays(self) -> None:
        self.names = {"nSmall": "attic", "nBig": "mu3lab-1"}
        self.assertEqual(self.take(), "")
        self.assertEqual(self.names["nSmall"], "attic")

    def test_a_machine_that_may_be_serving_keeps_the_address(self) -> None:
        for name, change in (
            ("on, and nothing answers yet", lambda: self.online.update(nBig=True)),
            ("this computer isn't connected itself", lambda: self.online.update({"": False})),
            ("it answers on the home network", lambda: setattr(self, "on_lan", True)),
            ("Tailscale can't say", lambda: self.online.update(nBig=None)),
            ("serving a newer home", lambda: self.big_serves.update(generation=5, machine_id="big")),
            ("taking over", lambda: (self.online.update(nBig=True), self.big_agent.update(taking_over=True))),
        ):
            with self.subTest(name):
                self.online, self.big_agent, self.big_serves = {"": True, "nBig": False}, {}, {}
                self.on_lan = False
                change()
                self.assertEqual(self.take(), "wait")
                self.assertEqual(self.names["nBig"], "mu3lab")

    def test_an_ordinary_machine_or_one_with_mu3lab_turned_off_hands_it_over(self) -> None:
        """This home is the newer one already, so its generation stays."""
        for agent, page in (({"taking_over": False}, {}), ({}, {"state": "off", "wake": True})):
            with self.subTest(page=page):
                self.names = {"nSmall": "mu3lab-1", "nBig": "mu3lab"}
                self.online["nBig"], self.big_agent, self.big_page = True, agent, page
                self.assertEqual(self.take(), "back")
                self.assertEqual(self.names["nSmall"], "mu3lab")
                self.assertEqual(self.generation(), 4)

    def test_without_permission_to_rename_it_serves_where_it_is(self) -> None:
        self.may_rename(False)
        self.assertEqual(self.take(), "")

    def test_a_takeover_that_is_starting_or_being_undone_is_left_alone(self) -> None:
        """Its worker runs before it is certain: taking the name back then fought the undo (found live, 2026-12-24)."""
        with patch.object(become_home, "starting", return_value=True):
            self.assertEqual(self.take(), "wait")
        (self.paths.state / become_home.COPY_DATABASE).write_text("x")  # cut off, and not undone yet
        with patch.object(become_home, "starting", return_value=False):
            self.assertEqual(self.take(), "wait")
        self.assertEqual((self.names["nBig"], self.generation()), ("mu3lab", 4))

    def test_cut_off_at_any_rename_it_finishes_the_next_time(self) -> None:
        for done in range(3):
            with self.subTest(done=done):
                self.names = {"nSmall": "mu3lab-1", "nBig": "mu3lab"}
                self.state.set_home_epoch("small", "stand_in", 4)
                self.refuse_after = done
                self.assertEqual(self.take(), "wait")
                self.refuse_after = 9
                self.take()
                self.assertEqual(self.names["nSmall"], "mu3lab")

    def test_a_wake_page_takes_the_address_but_does_not_count_as_serving(self) -> None:
        self.assertEqual(self.take(serving=False), "back")
        self.assertEqual(self.generation(), 4)


class WhenItHappens(Case):
    def test_before_the_dashboard_starts(self) -> None:
        with (
            patch("ctl.host.runtime.RuntimePaths", return_value=self.paths),
            patch.object(home_guard, "_wait_online"),
        ):
            self.assertEqual(home_guard.main(["check"]), 0)
        self.assertEqual(self.names["nSmall"], "mu3lab")

    def test_a_fault_never_keeps_a_lone_home_off(self) -> None:
        with (
            patch("ctl.host.runtime.RuntimePaths", return_value=self.paths),
            patch.object(home_guard, "_wait_online"),
            patch.object(address_back, "take_back", side_effect=ValueError("broken")),
        ):
            self.assertEqual(home_guard.main(["check"]), 0)

    def test_a_computer_that_starts_turned_off_shows_its_wake_page_there(self) -> None:
        with patch("ctl.engine.service_state.tailnet_online", lambda: True):
            self.assertFalse(home_guard.rejoin(self.paths, lambda _line: None, sleep=lambda _s: None))
        self.assertEqual((self.names["nSmall"], self.generation()), ("mu3lab", 4))

    def follow(self, times: int = 1) -> tuple[int, int]:
        """(how often the dashboard was restarted, how often the apps were set up for the other address)."""
        with (
            patch.object(readdress, "due", lambda _paths: self.names["nSmall"] != "mu3lab"),
            patch.object(upkeep, "queue_readdress") as readdressed,
            patch("ctl.power._systemctl") as systemctl,
        ):
            for _ in range(times):
                upkeep.follow_address(self.memory, self.paths)
        return systemctl.call_count, readdressed.call_count

    def test_while_it_runs_the_apps_wait_for_the_address_to_come_back(self) -> None:
        """No internet at the start, say: setting every app up for the other address would be for nothing."""
        self.memory = upkeep.Memory()
        self.refuse_after = 0
        self.assertEqual(self.follow(times=3), (0, 0))
        self.refuse_after = 9
        self.assertEqual(self.follow(times=3), (1, 0))

    def test_an_address_that_never_comes_back_is_given_up_on(self) -> None:
        self.memory = upkeep.Memory()
        self.refuse_after = 0
        self.assertEqual(self.follow(times=upkeep.ADDRESS_TRIES + 1), (0, 1))


if __name__ == "__main__":
    unittest.main()
