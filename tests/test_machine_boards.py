"""Each machine has its own boards, and the wake routes the dashboard's asleep tiles use (plan 11.4, 8.6)."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.home import home_board
from ctl.machines import jobs as machine_jobs
from ctl.machines import registry
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore
from tests.test_app_security import OPERATOR
from tests.test_machine_api import WRITE, MachineRoutesCase

GET, PUT, DELETE = records.get, records.put, records.delete
MEMBER = OPERATOR | {"x-authentik-groups": "mu3lab-household"}
MEMBER_WRITE = WRITE | {"x-authentik-groups": "mu3lab-household"}
OLD_BOARD = {"tabs": [{"id": "home", "name": "Home", "columns": 12, "widgets": [{"id": "a", "kind": "clock"}]}]}


class BoardCase(MachineRoutesCase):
    def setUp(self) -> None:
        super().setUp()
        patches = [
            patch("ctl.home.home_board.records.get", lambda scope, name, paths=None: GET(scope, name, self.paths)),
            patch(
                "ctl.home.home_board.records.put",
                lambda scope, name, value, paths=None: PUT(scope, name, value, self.paths),
            ),
            patch(
                "ctl.home.home_board.records.delete", lambda scope, name, paths=None: DELETE(scope, name, self.paths)
            ),
            patch("ctl.home.home_board._thermostat", return_value=[]),
            # Which apps are installed: this test's own, not what another test left in the shared state.
            patch.object(ControlState, "runtime", lambda paths=None: self.state),
            patch("ctl.api.runtime.job_store", lambda: JobStore.runtime(self.paths)),
            patch("ctl.api.routes.machines.service_snapshot", lambda person: self.snapshot),
            patch("ctl.api.service_view.service_snapshot", lambda person: self.snapshot),
        ]
        self.snapshot = SimpleNamespace(services=[])
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def kinds(self, headers: dict, machine: str = "") -> list[str]:
        body = self.client.get(f"/api/v1/home/board?machine={machine}", headers=headers)
        self.assertEqual(body.status_code, 200, body.text)
        return [widget["kind"] for widget in body.json()["widgets"]]


class RecordTests(BoardCase):
    def test_an_old_record_reads_as_the_home_machines_and_is_written_in_the_new_shape(self) -> None:
        PUT("home_board", "u", OLD_BOARD, self.paths)
        self.assertEqual([w["kind"] for w in home_board.load("u", is_admin=True).widgets], ["clock"])
        self.assertEqual(home_board.load("u", is_admin=True, machine="box").customized, False)
        home_board.show("u", "home", "box")  # changes nothing: box has no boards
        self.assertNotIn("machines", GET("home_board", "u", self.paths))
        home_board.save("u", [{"id": "b", "kind": "weather"}], is_admin=True, machine="box")
        saved = GET("home_board", "u", self.paths)
        self.assertEqual(set(saved), {"machines"})
        self.assertEqual(set(saved["machines"]), {"home", "box"})
        self.assertEqual([w["kind"] for w in home_board.load("u", is_admin=True).widgets], ["clock"])

    def test_a_board_saved_before_home_was_recorded_stays_home_once_it_is(self) -> None:
        PUT("home_board", "u", {"machines": {"home": OLD_BOARD}}, self.paths)
        with patch("ctl.home.home_board._home_id", return_value="pc"):
            self.assertEqual([w["kind"] for w in home_board.load("u", is_admin=True).widgets], ["clock"])

    def test_resetting_one_machine_keeps_the_others(self) -> None:
        home_board.save("u", [{"id": "a", "kind": "clock"}], is_admin=True)
        home_board.save("u", [{"id": "b", "kind": "weather"}], is_admin=True, machine="box")
        home_board.reset("u", machine="box")
        self.assertEqual(set(GET("home_board", "u", self.paths)["machines"]), {"home"})

    def test_a_first_visit_to_another_machine_starts_with_its_apps_and_resources(self) -> None:
        self.assertEqual(self.kinds(OPERATOR, "box"), ["apps", "resources", "machine"])
        self.assertEqual(self.kinds(OPERATOR), ["weather", "calendar", "ask", "apps"])

    def test_the_machine_widget_is_for_administrators(self) -> None:
        self.snapshot = SimpleNamespace(services=[SimpleNamespace(id="x", installed=True, machine="box")])
        self.assertEqual(self.kinds(MEMBER, "box"), ["apps", "resources"])

    def test_the_apps_widget_takes_this_machine_or_all(self) -> None:
        self.assertEqual(home_board.settings("apps", {"machine": "all"}), {"machine": "all"})
        self.assertEqual(home_board.settings("apps", {"machine": "elsewhere"}), {"machine": "board"})
        self.assertEqual(home_board.settings("resources", {"machine": "box"}), {"machine": "box"})


class BoardRoutesTests(BoardCase):
    def test_each_machine_keeps_its_own_board_and_tabs(self) -> None:
        body = {"widgets": [{"id": "c", "kind": "clock"}]}
        self.assertEqual(self.client.put("/api/v1/home/board?machine=box", headers=WRITE, json=body).status_code, 200)
        self.assertEqual(self.kinds(OPERATOR, "box"), ["clock"])
        self.assertEqual(self.kinds(OPERATOR), ["weather", "calendar", "ask", "apps"])
        self.assertEqual(self.kinds(OPERATOR, "home"), ["weather", "calendar", "ask", "apps"])
        tabs = {"tabs": [{"id": "home", "name": "Power"}, {"name": "Extra"}]}
        saved = self.client.put("/api/v1/home/board/tabs?machine=box", headers=WRITE, json=tabs).json()["tabs"]
        self.assertEqual([tab["name"] for tab in saved], ["Power", "Extra"])
        shown = self.client.put("/api/v1/home/board/shown?machine=box", headers=WRITE, json={"tab": saved[1]["id"]})
        self.assertEqual(shown.status_code, 200)
        self.assertEqual(
            self.client.get("/api/v1/home/board?machine=box", headers=OPERATOR).json()["tab"], saved[1]["id"]
        )
        self.assertEqual(self.client.get("/api/v1/home/board", headers=OPERATOR).json()["tabs"][0]["name"], "Today")

    def test_an_unknown_machine_is_a_404_with_a_sentence(self) -> None:
        for call in (
            self.client.get("/api/v1/home/board?machine=nope", headers=OPERATOR),
            self.client.put("/api/v1/home/board?machine=nope", headers=WRITE, json={"widgets": []}),
            self.client.get("/api/v1/home/board/data?machine=nope", headers=OPERATOR),
        ):
            self.assertEqual(call.status_code, 404)
            self.assertEqual(call.json()["message"], "There is no such machine.")

    def test_a_member_may_only_use_machines_they_can_see(self) -> None:
        self.assertEqual(self.client.get("/api/v1/home/board?machine=box", headers=MEMBER).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/home/board?machine=home", headers=MEMBER).status_code, 200)
        self.snapshot = SimpleNamespace(services=[SimpleNamespace(id="x", installed=True, machine="box")])
        self.assertEqual(self.client.get("/api/v1/home/board?machine=box", headers=MEMBER).status_code, 200)

    def test_the_household_board_is_per_machine(self) -> None:
        self.client.put(
            "/api/v1/home/board?machine=box", headers=WRITE, json={"widgets": [{"id": "c", "kind": "clock"}]}
        )
        shared = self.client.post("/api/v1/home/board/household?machine=box", headers=WRITE)
        self.assertEqual(shared.status_code, 200, shared.text)
        self.assertTrue(shared.json()["household"])
        self.assertFalse(self.client.get("/api/v1/home/board", headers=OPERATOR).json()["household"])
        self.assertEqual(
            self.kinds(MEMBER | {"x-authentik-uid": "other"}, "home"), ["weather", "calendar", "ask", "apps"]
        )
        self.snapshot = SimpleNamespace(services=[SimpleNamespace(id="x", installed=True, machine="box")])
        self.assertEqual(self.kinds(MEMBER | {"x-authentik-uid": "other"}, "box"), ["clock"])
        stopped = self.client.delete("/api/v1/home/board/household?machine=box", headers=WRITE)
        self.assertFalse(stopped.json()["household"])
        self.assertIsNone(home_board.household("box"))

    def test_an_old_household_record_is_the_home_machines(self) -> None:
        PUT("home_board", "household", {"widgets": [{"id": "c", "kind": "clock"}], "columns": 12}, self.paths)
        self.assertEqual(self.kinds(OPERATOR), ["clock"])
        self.assertIsNone(home_board.household("box"))


class WakeTests(BoardCase):
    def setUp(self) -> None:
        super().setUp()
        self.state.set_machine_state("box", "asleep", now=registry.now())
        self.alert = MagicMock()
        patcher = patch("ctl.api.routes.machines.alert_checks.wake_requested", self.alert)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.snapshot = SimpleNamespace(
            services=[SimpleNamespace(id="jf", name="Jellyfin", installed=True, machine="box")]
        )

    def test_waking_queues_the_wake_job_and_refuses_home_and_a_machine_that_is_on(self) -> None:
        job = self.client.post("/api/v1/machines/box/wake", headers=WRITE)
        self.assertEqual(job.status_code, 200, job.text)
        (queued,) = JobStore.runtime(self.paths).jobs_for_service("system:machines")
        self.assertEqual((queued["action"], queued["id"]), ("wake", job.json()["job"]["id"]))
        for machine in ("home",):
            refused = self.client.post(f"/api/v1/machines/{machine}/wake", headers=WRITE)
            self.assertEqual((refused.status_code, refused.json()["message"]), (409, "The home machine is always on."))
        self.state.set_machine_state("box", "on", now=registry.now())
        self.assertEqual(
            self.client.post("/api/v1/machines/box/wake", headers=WRITE).json()["message"], "Box is already on."
        )
        self.assertEqual(self.client.post("/api/v1/machines/box/wake", headers=MEMBER_WRITE).status_code, 403)

    def test_a_member_asks_once_and_the_administrators_hear_of_it_once(self) -> None:
        first = self.client.post("/api/v1/machines/box/wake-requests", headers=MEMBER_WRITE, json={"app": "jf"})
        self.assertEqual(first.json(), {"ok": True, "asked": True, "already": False})
        again = self.client.post("/api/v1/machines/box/wake-requests", headers=MEMBER_WRITE, json={"app": "jf"})
        self.assertEqual((again.json()["asked"], again.json()["already"]), (False, True))
        self.alert.assert_called_once_with("box", "Box", "subject", "owner", "jf", "Jellyfin")

    def test_a_request_needs_a_machine_the_person_can_see_that_is_not_on(self) -> None:
        self.snapshot = SimpleNamespace(services=[])
        self.assertEqual(
            self.client.post("/api/v1/machines/box/wake-requests", headers=MEMBER_WRITE, json={}).status_code, 404
        )
        self.assertEqual(
            self.client.post("/api/v1/machines/home/wake-requests", headers=MEMBER_WRITE, json={}).status_code, 409
        )

    def test_a_job_the_worker_cannot_do_yet_fails_with_a_sentence(self) -> None:
        store = MagicMock()
        machine_jobs.execute_claimed(store, {"id": "j", "action": "make-home", "actor": "a"}, "w", Path("/nonexistent"))
        failed = store.transition.call_args_list[-1]
        self.assertEqual(failed.args[1], "failed")
        self.assertEqual(failed.kwargs["detail"], "Mu3Lab can't do that to a machine yet.")


if __name__ == "__main__":
    unittest.main()
