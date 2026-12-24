"""The machines routes: who may call them, and the refusals in PATCH (plan 8.6)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctl.api import create_app
from ctl.engine import machine_layout
from ctl.host.runtime import RuntimePaths
from ctl.machines import join, link, placement, registry, sync
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore
from tests.test_app_security import HOUSEHOLD, OPERATOR, PROXY_TOKEN

WRITE = OPERATOR | {"host": "testserver", "origin": "https://testserver", "x-mu3lab-csrf": "bound"}
LAN = "192.168.1.0/24"
# The registry reads the live state folder by default; these tests point it at a temporary one.
GET, HOME, ALL = registry.get, registry.home, registry.all_machines
RECORD = records.get
PREVIOUS = registry.previous_home_record
CREATE, STATUS, CANCEL = join.create, join.status, join.cancel
FROM_JOIN_PORT = link.from_join_port


class MachineRoutesCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", lan_cidr=LAN, dns_name="home.ts.net")
        now = registry.now()
        self.state.add_machine(
            "box",
            "Box",
            now,
            node_id="n1",
            lan_cidr=LAN,
            facts_json=json.dumps({"wol": "enabled", "cores": 8}),
        )
        patches = [
            patch("ctl.api.security.ingress_token", return_value=PROXY_TOKEN),
            patch("ctl.api.security.csrf_token", return_value="bound"),
            patch("ctl.machines.registry.get", lambda machine_id, paths=None: GET(machine_id, self.paths)),
            patch("ctl.machines.registry.home", lambda paths=None: HOME(self.paths)),
            patch("ctl.machines.registry.all_machines", lambda paths=None, **kw: ALL(self.paths, **kw)),
            patch("ctl.api.runtime.control_state", lambda: self.state),
            patch(
                "ctl.machines.registry.previous_home_record",
                lambda machine_id, paths=None: PREVIOUS(machine_id, self.paths),
            ),
            patch("ctl.machines.leaving._state", lambda paths: self.state),
            patch("ctl.machines.leaving.remote.libraries_on", lambda machine, paths: []),
            patch("ctl.api.routes.machines.service_snapshot", lambda person: SimpleNamespace(services=[])),
            patch("ctl.engine.service_state.home_address", lambda: None),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.client = TestClient(create_app())

    def patch(self, body: dict, machine: str = "box", headers: dict | None = None):
        return self.client.patch(f"/api/v1/machines/{machine}", headers=headers or WRITE, json=body)


class JobsCase(MachineRoutesCase):
    """The machines routes with a job store, to see what they queue."""

    def setUp(self) -> None:
        super().setUp()
        self.jobs = JobStore.runtime(self.paths)
        for item in (
            patch("ctl.api.runtime.job_store", lambda: self.jobs),
            patch("ctl.machines.join.machine_job_active", lambda paths=None: self.busy),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.busy = False
        self.state.set_machine_state("box", "joining", now=registry.now())

    def queued(self) -> list[dict]:
        return [job for job in self.jobs.jobs_for_service("system:machines") if job["state"] == "queued"]


class SyncAnswerTests(JobsCase):
    def answer(self, **answers: str):
        path = "/api/v1/machines/box/sync-answers"
        real = sync.answer
        with patch.object(sync, "answer", lambda machine, chosen: real(machine, chosen, self.paths)):
            return self.client.post(path, headers=WRITE, json={"answers": answers})

    def test_the_choice_is_kept_and_the_two_are_combined_once_the_machine_is_on(self) -> None:
        asked = {"state": "needs_answer", "people": [{"email": "a@example.test", "reason": "password"}]}
        records.put("machines", "sync:box", asked, self.paths)
        self.state.set_machine_state("box", "offline", now=registry.now())
        self.assertEqual(self.answer(**{"a@example.test": "ours"}).status_code, 409)
        self.state.set_machine_state("box", "on", now=registry.now())
        self.assertEqual(self.answer().status_code, 409)
        self.assertEqual(self.answer(**{"a@example.test": "both"}).status_code, 422)
        response = self.answer(**{"a@example.test": "ours"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([job["action"] for job in self.queued()], ["stand-in-copy"])
        self.assertEqual(records.get("machines", "sync:box", self.paths)["answers"], {"a@example.test": "ours"})


class StandingInSettingsTests(JobsCase):
    def change(self, **body: object) -> dict:
        with patch("ctl.machines.standby.JobStore.runtime", lambda _paths: self.jobs):
            response = self.client.patch("/api/v1/machines/home-settings", headers=WRITE, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["settings"]

    def test_taking_over_by_itself_copies_often_and_the_stand_in_is_told_now(self) -> None:
        self.state.set_machine("box", can_stand_in=1)
        self.state.set_machine_state("box", "on", now=registry.now())
        saved = self.change(stand_in_start="auto")
        self.assertEqual((saved["stand_in_start"], saved["copy_every"]), ("auto", "15m"))
        self.assertEqual([job["action"] for job in self.queued()], ["stand-in-copy"])
        # How often it copies stays the administrator's choice afterwards.
        self.assertEqual(self.change(copy_every="daily")["copy_every"], "daily")
        self.change(stand_in_start="ask")  # the copy is still queued: no error, no second one
        self.assertEqual(len(self.queued()), 1)


class StartOverTests(JobsCase):
    """Retrying a set-up, and removing or forgetting a computer (plan 8.10, 15.4)."""

    def test_retry_queues_the_setup_job_for_a_machine_still_joining(self) -> None:
        response = self.client.post("/api/v1/machines/box/retry-setup", headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        (job,) = self.queued()
        self.assertEqual((job["action"], json.loads(job["params_json"])), ("setup", {"machine": "box"}))

    def test_delete_queues_the_remove_job_for_a_machine_still_joining(self) -> None:
        response = self.client.delete("/api/v1/machines/box", headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        (job,) = self.queued()
        self.assertEqual(job["action"], "remove")

    def test_a_machines_page_carries_its_stand_in_job_and_why_it_stopped(self) -> None:
        self.state.set_machine_state("box", "on", now=registry.now())
        self.assertNotIn("stand_in_job", self.client.get("/api/v1/machines/box", headers=OPERATOR).json())
        job = join.queue(self.jobs, "stand-in-setup", "box", "dak", "Setting Box up to stand in.")
        self.jobs.transition(job["id"], "running", actor="t")
        running = self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["stand_in_job"]
        self.assertEqual((running["job_id"], running["state"]), (job["id"], "running"))
        self.jobs.transition(job["id"], "failed", actor="t", detail="Box didn't answer.", error_code="standby_failed")
        failed = self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["stand_in_job"]
        self.assertEqual((failed["state"], failed["detail"]), ("failed", "Box didn't answer."))

    def test_a_machine_still_joining_carries_its_latest_job_and_failure_sentence(self) -> None:
        self.assertNotIn("setup", self.client.get("/api/v1/machines/home", headers=OPERATOR).json())
        self.assertNotIn("setup", self.client.get("/api/v1/machines/box", headers=OPERATOR).json())
        job = self.client.post("/api/v1/machines/box/retry-setup", headers=WRITE).json()["job"]
        queued = self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["setup"]
        self.assertEqual((queued["job_id"], queued["action"], queued["state"]), (job["id"], "setup", "queued"))
        self.jobs.transition(job["id"], "running", actor="t")
        self.jobs.transition(
            job["id"], "failed", actor="t", detail="Docker said no.", error_code="machine_setup_failed"
        )
        failed = self.client.get("/api/v1/machines", headers=OPERATOR).json()["machines"][1]["setup"]
        self.assertEqual((failed["state"], failed["detail"]), ("failed", "Docker said no."))
        self.state.set_machine_state("box", "on", now=registry.now())
        self.assertNotIn("setup", self.client.get("/api/v1/machines/box", headers=OPERATOR).json())

    def test_a_set_up_is_not_retried_for_a_machine_that_finished_joining(self) -> None:
        self.state.set_machine_state("box", "on", now=registry.now())
        response = self.client.post("/api/v1/machines/box/retry-setup", headers=WRITE)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "not_joining"))
        self.assertFalse(self.queued())

    def test_a_machine_that_finished_joining_is_removed_only_when_it_holds_no_apps(self) -> None:
        self.state.set_machine_state("box", "on", now=registry.now())
        self.state.place_app("mealie", "box", None)
        response = self.client.delete("/api/v1/machines/box", headers=WRITE)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "cannot_remove"))
        self.assertIn("Move Mealie off Box first.", response.json()["message"])
        self.assertEqual(
            self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["cannot_remove"],
            response.json()["message"],
        )
        self.assertFalse(self.queued())
        self.state.unplace_app("mealie")
        self.assertEqual(self.client.delete("/api/v1/machines/box", headers=WRITE).status_code, 200)
        self.assertEqual([job["action"] for job in self.queued()], ["remove"])

    def test_only_a_machine_that_is_not_answering_is_forgotten(self) -> None:
        self.state.set_machine_state("box", "on", now=registry.now())
        response = self.client.post("/api/v1/machines/box/forget", headers=WRITE)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "cannot_forget"))
        self.state.set_machine_state("box", "offline", now=registry.now())
        self.assertEqual(self.client.post("/api/v1/machines/box/forget", headers=WRITE).status_code, 200)
        self.assertEqual([job["action"] for job in self.queued()], ["forget"])
        self.assertEqual(self.client.post("/api/v1/machines/home/forget", headers=WRITE).status_code, 409)

    def test_both_are_refused_while_a_machine_job_runs(self) -> None:
        self.busy = True
        for response in (
            self.client.post("/api/v1/machines/box/retry-setup", headers=WRITE),
            self.client.delete("/api/v1/machines/box", headers=WRITE),
        ):
            self.assertEqual((response.status_code, response.json()["code"]), (409, "machine_busy"))
        self.assertFalse(self.queued())

    def test_the_home_machine_and_unknown_machines_are_never_touched(self) -> None:
        self.assertEqual(self.client.delete("/api/v1/machines/home", headers=WRITE).status_code, 409)
        self.assertEqual(self.client.delete("/api/v1/machines/nope", headers=WRITE).status_code, 404)

    def test_only_an_administrator_with_a_csrf_token_may_ask(self) -> None:
        self.assertEqual(self.client.post("/api/v1/machines/box/retry-setup", headers=OPERATOR).status_code, 403)
        self.assertEqual(self.client.delete("/api/v1/machines/box", headers=OPERATOR).status_code, 403)
        self.assertFalse(self.queued())


class LostAppTests(JobsCase):
    """An app whose machine was forgotten is restored from its newest backup onto a machine the person picks."""

    def test_an_app_that_is_not_lost_is_refused(self) -> None:
        for response in (
            self.client.get("/api/v1/machines/lost-apps/mealie", headers=OPERATOR),
            self.client.post("/api/v1/machines/lost-apps/mealie/restore", headers=WRITE, json={"machine": "home"}),
        ):
            self.assertEqual((response.status_code, response.json()["code"]), (409, "not_lost"))

    def test_the_plan_lists_the_machines_and_the_newest_backup_and_the_restore_is_queued_with_both(self) -> None:
        backup = {"id": "a" * 32, "time": "2026-12-01T03:30:00Z", "version": "1.0", "size": 9, "complete": True}
        choices = [{"id": "home", "name": "Home", "allowed": True, "reason": ""}]
        with (
            patch("ctl.lifecycle.restore_onto.is_lost", lambda app_id, paths=None: True),
            patch("ctl.lifecycle.restore_onto.newest_backup", lambda *a, **k: backup),
            patch("ctl.lifecycle.restore_onto.choices", lambda app_id, paths=None: choices),
            patch("ctl.lifecycle.restore_onto.refusal", lambda app_id, machine, paths=None: ""),
        ):
            plan = self.client.get("/api/v1/machines/lost-apps/mealie", headers=OPERATOR).json()
            queued = self.client.post(
                "/api/v1/machines/lost-apps/mealie/restore", headers=WRITE, json={"machine": "home"}
            )
        self.assertEqual((plan["machines"], plan["backup"]["id"]), (choices, "a" * 32))
        self.assertEqual(queued.status_code, 200, queued.text)
        job = self.jobs.get(queued.json()["job"]["id"])
        self.assertEqual(
            (job["service_id"], job["action"], json.loads(job["params_json"])),
            ("mealie", "restore", {"snapshot_id": "a" * 32, "machine": "home"}),
        )

    def test_a_machine_that_cannot_take_it_is_refused_with_the_reason(self) -> None:
        with (
            patch("ctl.lifecycle.restore_onto.is_lost", lambda app_id, paths=None: True),
            patch(
                "ctl.lifecycle.restore_onto.refusal",
                lambda app_id, machine, paths=None: "Box is asleep. Wake it first.",
            ),
        ):
            response = self.client.post(
                "/api/v1/machines/lost-apps/mealie/restore", headers=WRITE, json={"machine": "box"}
            )
        self.assertEqual((response.status_code, response.json()["message"]), (409, "Box is asleep. Wake it first."))

    def test_removing_a_lost_app_needs_its_name_and_queues_a_job(self) -> None:
        with patch("ctl.lifecycle.restore_onto.is_lost", lambda app_id, paths=None: True):
            wrong = self.client.post("/api/v1/machines/lost-apps/mealie/remove", headers=WRITE, json={"confirm": "x"})
            right = self.client.post(
                "/api/v1/machines/lost-apps/mealie/remove", headers=WRITE, json={"confirm": " mealie "}
            )
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(right.status_code, 200, right.text)
        job = self.jobs.get(right.json()["job"]["id"])
        self.assertEqual((job["service_id"], job["action"]), ("mealie", "remove_lost"))
        missing = self.client.post(
            "/api/v1/machines/lost-apps/mealie/remove", headers=WRITE, json={"confirm": "mealie"}
        )
        self.assertEqual((missing.status_code, missing.json()["code"]), (409, "not_lost"))


class PreviousHomeTests(JobsCase):
    """The old state Make home leaves on the old home shows with a machine's old copies and is deleted by a job."""

    def setUp(self) -> None:
        super().setUp()
        self.state.set_machine_state("box", "on", now=registry.now())

    def test_the_old_state_make_home_left_is_listed_on_the_machine_and_deleted_by_a_job(self) -> None:
        registry.note_previous_home("box", self.paths)
        with patch(
            "ctl.api.routes.machines.moves.previous_home_copy", return_value={"bytes": 4096, "moved_at": "2026-12-03"}
        ):
            detail = self.client.get("/api/v1/machines/box", headers=OPERATOR).json()
        self.assertEqual(detail["old_copies"], [{"kind": "home", "app": "", "bytes": 4096, "moved_at": "2026-12-03"}])
        response = self.client.post("/api/v1/machines/box/previous-home/delete", headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        (job,) = self.jobs.jobs_for_service("system:machines")
        self.assertEqual((job["action"], json.loads(job["params_json"])), ("delete-previous-home", {"machine": "box"}))

    def test_without_a_note_there_is_no_previous_home_to_delete_and_only_administrators_ask(self) -> None:
        self.assertEqual(self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["old_copies"], [])
        none = self.client.post("/api/v1/machines/box/previous-home/delete", headers=WRITE)
        self.assertEqual((none.status_code, none.json()["code"]), (409, "no_old_copy"))
        registry.note_previous_home("box", self.paths)
        refused = self.client.post("/api/v1/machines/box/previous-home/delete", headers=HOUSEHOLD)
        self.assertGreaterEqual(refused.status_code, 400)
        self.assertEqual(self.jobs.jobs_for_service("system:machines"), [])


class PatchTests(MachineRoutesCase):
    def test_a_machine_that_can_wake_may_be_set_to_sleep(self) -> None:
        response = self.patch({"power": "sleeps", "idle_minutes": 30, "name": "Big Box", "icon": "desktop"})
        self.assertEqual(response.status_code, 200, response.text)
        saved = registry.get("box", self.paths)
        self.assertEqual(
            (saved.power, saved.idle_minutes, saved.name, saved.icon), ("sleeps", 30, "Big Box", "desktop")
        )

    def test_the_home_machine_cannot_sleep(self) -> None:
        response = self.patch({"power": "sleeps"}, machine="home")
        self.assertEqual((response.status_code, response.json()["code"]), (409, "home_stays_on"))

    def test_a_machine_that_cannot_wake_over_the_network_cannot_sleep(self) -> None:
        self.state.set_machine("box", facts_json=json.dumps({"wol": "none"}))
        response = self.patch({"power": "sleeps"})
        self.assertEqual((response.status_code, response.json()["code"]), (409, "no_wake_on_lan"))

    def test_a_machine_on_another_home_network_cannot_sleep(self) -> None:
        self.state.set_machine("box", lan_cidr="10.0.0.0/24")
        response = self.patch({"power": "sleeps"})
        self.assertEqual((response.status_code, response.json()["code"]), (409, "different_network"))
        self.assertEqual(registry.get("box", self.paths).power, "always_on")

    def test_always_on_is_never_refused(self) -> None:
        self.assertEqual(self.patch({"power": "always_on"}, machine="home").status_code, 200)

    def test_bad_values_and_unknown_fields_are_refused(self) -> None:
        for body in ({"idle_minutes": 5}, {"icon": "toaster"}, {"role": "home"}, {"name": ""}):
            with self.subTest(body):
                self.assertEqual(self.patch(body).status_code, 422)

    def test_an_unknown_machine_is_not_found(self) -> None:
        self.assertEqual(self.patch({"name": "x"}, machine="nope").status_code, 404)

    def test_only_an_administrator_with_a_csrf_token_may_change_a_machine(self) -> None:
        self.assertEqual(self.patch({"name": "x"}, headers=OPERATOR).status_code, 403)
        self.assertEqual(
            self.patch({"name": "x"}, headers=HOUSEHOLD | WRITE | {"x-authentik-groups": "household"}).status_code, 403
        )


class JoinRouteTests(MachineRoutesCase):
    BODY: ClassVar[dict] = {
        "code": "AAAA-AAAA-AAAA-AAAA",
        "protocol": 1,
        "version": "v1",
        "node_id": "n9",
        "agent_token": "a" * 64,
        "facts": {},
    }

    def setUp(self) -> None:
        super().setUp()
        self.join_key = link.join_token(self.paths)
        patcher = patch.object(link, "from_join_port", lambda supplied: FROM_JOIN_PORT(supplied, self.paths))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_joining_is_refused_without_the_join_key(self) -> None:
        with patch.object(join, "accept") as accept:
            # The front door's key doesn't stand in for the join key.
            for headers in ({}, {"x-mu3lab-join-token": "wrong"}, {"x-mu3lab-proxy-token": PROXY_TOKEN}):
                response = self.client.post("/api/v1/machines/join", headers=headers, json=self.BODY)
                self.assertEqual(response.status_code, 401, response.text)
        accept.assert_not_called()

    def test_with_the_join_key_the_code_decides(self) -> None:
        answer = {
            "machine_id": "n9",
            "home_ssh_key": "k",
            "link_token": "t",
            "home_tailnet_ip": "100.64.0.1",
            "home_dns_name": "home.ts.net",
        }
        headers = {"x-mu3lab-join-token": self.join_key}
        with patch.object(join, "accept", return_value=answer) as accept:
            response = self.client.post("/api/v1/machines/join", headers=headers, json=self.BODY)
        self.assertEqual(response.json(), answer)
        self.assertEqual(accept.call_args.args[0], self.BODY["code"])
        refused = join.JoinRefused("That code isn't right.", 401)
        with patch.object(join, "accept", side_effect=refused):
            response = self.client.post("/api/v1/machines/join", headers=headers, json=self.BODY)
        self.assertEqual((response.status_code, response.json()["message"]), (401, "That code isn't right."))

    def test_codes_are_made_checked_and_cancelled_by_administrators_only(self) -> None:
        with (
            patch.object(join, "create", lambda actor: CREATE(actor, self.paths)),
            patch.object(join, "status", lambda join_id: STATUS(join_id, self.paths)),
            patch.object(join, "cancel", lambda join_id: CANCEL(join_id, self.paths)),
            patch("ctl.machines.join.release", lambda root=None: "v1"),
            patch("ctl.machines.join.link.refresh", return_value="unchanged"),
        ):
            made = self.client.post("/api/v1/machines/joins", headers=WRITE)
            self.assertEqual(made.status_code, 200, made.text)
            join_id = made.json()["id"]
            waiting = self.client.get(f"/api/v1/machines/joins/{join_id}", headers=OPERATOR)
            self.assertEqual(waiting.json()["state"], "waiting")
            self.assertEqual(self.client.get(f"/api/v1/machines/joins/{join_id}", headers=HOUSEHOLD).status_code, 403)
            ended = self.client.delete(f"/api/v1/machines/joins/{join_id}", headers=WRITE)
            self.assertEqual(ended.json()["state"], "expired")
            self.assertEqual(self.client.get("/api/v1/machines/joins/nope", headers=OPERATOR).status_code, 404)


class ReadTests(MachineRoutesCase):
    def test_the_list_names_the_home_machine_first(self) -> None:
        body = self.client.get("/api/v1/machines", headers=OPERATOR).json()
        self.assertEqual(body["home"], "home")
        self.assertEqual([m["id"] for m in body["machines"]], ["home", "box"])
        self.assertEqual(body["machines"][1]["facts"]["cores"], 8)

    def test_a_member_without_an_app_there_sees_only_home(self) -> None:
        member = OPERATOR | {"x-authentik-groups": "mu3lab-household"}
        body = self.client.get("/api/v1/machines", headers=member).json()
        self.assertEqual([m["id"] for m in body["machines"]], ["home"])

    def test_a_machine_page_is_for_administrators(self) -> None:
        self.assertEqual(self.client.get("/api/v1/machines/box", headers=OPERATOR).json()["agent_version"], "")
        self.assertEqual(self.client.get("/api/v1/machines/box", headers=HOUSEHOLD).status_code, 403)

    def test_another_machines_system_is_its_last_stored_report(self) -> None:
        self.assertEqual(self.client.get("/api/v1/machines/box/system", headers=OPERATOR).status_code, 404)
        report = {
            "ok": True,
            "cpu_percent": 3.0,
            "docker_ready": True,
            "runtime_root": "/srv/mu3lab",
            "memory": {"total": 8, "used": 4, "percent": 50.0},
            "disk": {"total": 8, "used": 4, "percent": 50.0},
            "observed_at": "2026-12-02T10:00:00+00:00",
        }
        records.put("status", "system:box", report, self.paths)
        with patch("ctl.api.routes.machines.records.get", lambda scope, name, *_: RECORD(scope, name, self.paths)):
            body = self.client.get("/api/v1/machines/box/system", headers=OPERATOR).json()
        self.assertEqual((body["cpu_percent"], body["observed_at"]), (3.0, report["observed_at"]))


class InstallPlanTests(MachineRoutesCase):
    """The install dialog's machine list (plan 9.5)."""

    def setUp(self) -> None:
        super().setUp()
        gather = machine_layout.gather
        patcher = patch("ctl.api.routes.install_batches.machine_layout.gather", lambda: gather(self.paths))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_each_app_gets_a_suggestion_and_every_machine_with_its_reason(self) -> None:
        response = self.client.get("/api/v1/install-plan?ids=mealie", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        (app,) = response.json()["apps"]
        self.assertEqual((app["id"], app["machine"]), ("mealie", "home"))
        self.assertEqual(
            app["machines"],
            [
                {"id": "home", "name": "Home", "allowed": True, "reason": ""},
                {
                    "id": "box",
                    "name": "Box",
                    "allowed": False,
                    "reason": "Box is still joining. Finish adding it first.",
                },
            ],
        )

    def test_an_unknown_app_is_a_404(self) -> None:
        response = self.client.get("/api/v1/install-plan?ids=nope", headers=OPERATOR)
        self.assertEqual(response.status_code, 404)


class MoveRouteTests(MachineRoutesCase):
    """Moving an app: the plan, queueing the move, and deleting an old copy (plan 8.6 and 10)."""

    def setUp(self) -> None:
        super().setUp()
        self.state.set_machine_state("box", "on", now=registry.now())
        self.jobs = JobStore.runtime(self.paths)
        self.plan = placement.MovePlan(
            app_id="radarr",
            target="box",
            group=("radarr",),
            blockers=(),
            warnings=("Nothing on Home is deleted. The old copy stays for two weeks, or until you delete it.",),
            data=(placement.DataItem("radarr", "folder", "/srv/mu3lab/data/radarr", "Files in radarr", 7),),
            total_bytes=7,
            target_free_bytes=100,
            gpu_switch="",
            home_port_changes=(),
            downtime_seconds=60,
        )
        self.asked: list[tuple[str, bool]] = []

        def plan(app_id: str, machine: str, *, measure: bool = True, drives=None):
            self.asked.append((machine, measure))
            self.drives_asked = drives
            if machine == "nowhere":
                raise LookupError("There is no machine 'nowhere'.")
            return self.plan

        for item in (
            patch("ctl.api.runtime.job_store", lambda: self.jobs),
            patch("ctl.api.routes.services.moves.move_plan", plan),
            patch("ctl.machines.registry.machine_of", lambda app_id, paths=None: registry.home(self.paths)),
        ):
            item.start()
            self.addCleanup(item.stop)

    def test_the_plan_is_for_administrators_and_lists_what_moves(self) -> None:
        response = self.client.get("/api/v1/services/radarr/move-plan?machine=box", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            (body["app"], body["target"], body["group"], body["total_bytes"]), ("radarr", "box", ["radarr"], 7)
        )
        self.assertEqual(
            body["data"][0],
            {
                "app": "radarr",
                "kind": "folder",
                "place": "/srv/mu3lab/data/radarr",
                "label": "Files in radarr",
                "bytes": 7,
            },
        )
        self.assertEqual(self.asked, [("box", True)])
        self.assertEqual(
            self.client.get("/api/v1/services/radarr/move-plan?machine=box", headers=HOUSEHOLD).status_code, 403
        )

    def test_the_plan_lists_each_library_with_the_drives_it_can_go_to(self) -> None:
        library = placement.LibraryMove(
            id="media-movies",
            title="Movies",
            bytes=5,
            apps=("radarr",),
            machine="home",
            drive_name="Main drive",
            path="/srv/mu3lab/media/movies",
            choices=(
                placement.DriveChoice("main", "Main drive", "", 100, True, ""),
                placement.DriveChoice("/mnt/big", "Big", "/mnt/big", 3, False, "Big has 3 B free."),
            ),
            default="main",
            default_reason="Main drive is where Mu3Lab keeps its files.",
            drive="main",
        )
        self.plan = placement.MovePlan(**{**self.plan.__dict__, "libraries": (library,)})
        body = self.client.get("/api/v1/services/radarr/move-plan?machine=box", headers=OPERATOR).json()
        (found,) = body["libraries"]
        self.assertEqual(
            (found["id"], found["machine_name"], found["default_drive"], found["drive"]),
            ("media-movies", "Home", "main", "main"),
        )
        self.assertEqual(
            found["choices"][1],
            {"id": "/mnt/big", "name": "Big", "free_bytes": 3, "allowed": False, "reason": "Big has 3 B free."},
        )

    def test_the_drives_picked_are_checked_and_queued_with_the_job(self) -> None:
        library = placement.LibraryMove(
            id="media-movies",
            title="Movies",
            bytes=5,
            apps=("radarr",),
            machine="home",
            drive_name="Main drive",
            path="/x",
            choices=(),
            default="main",
            default_reason="",
            drive="/mnt/big",
        )
        self.plan = placement.MovePlan(**{**self.plan.__dict__, "libraries": (library,)})
        response = self.client.post(
            "/api/v1/services/radarr/move",
            headers=WRITE,
            json={"machine": "box", "libraries": {"media-movies": "/mnt/big"}},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.drives_asked, {"media-movies": "/mnt/big"})
        (job,) = self.jobs.jobs_for_service("system:machines")
        self.assertEqual(json.loads(json.loads(job["params_json"])["libraries"]), {"media-movies": "/mnt/big"})
        refused = self.client.post(
            "/api/v1/services/radarr/move", headers=WRITE, json={"machine": "box", "libraries": {"nope": "main"}}
        )
        self.assertEqual((refused.status_code, refused.json()["code"]), (409, "move_blocked"))

    def test_an_unknown_machine_or_app_is_a_404(self) -> None:
        self.assertEqual(
            self.client.get("/api/v1/services/radarr/move-plan?machine=nowhere", headers=OPERATOR).status_code, 404
        )
        self.assertEqual(
            self.client.get("/api/v1/services/nope/move-plan?machine=box", headers=OPERATOR).status_code, 404
        )

    def test_moving_queues_one_job_that_holds_the_whole_group(self) -> None:
        self.plan = placement.MovePlan(**{**self.plan.__dict__, "group": ("radarr", "sonarr")})
        response = self.client.post("/api/v1/services/radarr/move", headers=WRITE, json={"machine": "box"})
        self.assertEqual(response.status_code, 200, response.text)
        (job,) = [item for item in self.jobs.jobs_for_service("system:machines") if item["state"] == "queued"]
        self.assertEqual(job["action"], "move-app")
        self.assertEqual(
            json.loads(job["params_json"]),
            {"app": "radarr", "apps": "radarr,sonarr", "source": "home", "target": "box", "libraries": "{}"},
        )
        self.assertEqual(self.asked, [("box", False)])  # a quick check; the job measures

    def test_a_blocker_refuses_the_move_with_its_sentence(self) -> None:
        self.plan = placement.MovePlan(**{**self.plan.__dict__, "blockers": ("Box is asleep. Wake it first.",)})
        response = self.client.post("/api/v1/services/radarr/move", headers=WRITE, json={"machine": "box"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["message"], "Box is asleep. Wake it first.")
        self.assertEqual(self.jobs.jobs_for_service("system:machines"), [])

    def test_a_second_machine_job_waits_and_only_an_administrator_with_a_token_may_ask(self) -> None:
        self.client.post("/api/v1/services/radarr/move", headers=WRITE, json={"machine": "box"})
        again = self.client.post("/api/v1/services/sonarr/move", headers=WRITE, json={"machine": "box"})
        self.assertEqual((again.status_code, again.json()["code"]), (409, "machine_busy"))
        self.assertEqual(
            self.client.post("/api/v1/services/radarr/move", headers=OPERATOR, json={"machine": "box"}).status_code, 403
        )

    def test_an_old_copy_is_deleted_by_a_job_on_its_machine(self) -> None:
        self.state.place_app("radarr", "box", {"machine": "home", "paths": [], "bytes": 0, "moved_at": registry.now()})
        response = self.client.post("/api/v1/services/radarr/old-copy/delete", headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        (job,) = self.jobs.jobs_for_service("system:machines")
        self.assertEqual(
            (job["action"], json.loads(job["params_json"])), ("delete-old-copy", {"app": "radarr", "machine": "home"})
        )

    def test_without_an_old_copy_or_after_moving_back_it_is_refused(self) -> None:
        none = self.client.post("/api/v1/services/radarr/old-copy/delete", headers=WRITE)
        self.assertEqual((none.status_code, none.json()["code"]), (409, "no_old_copy"))
        self.state.place_app("radarr", "home", {"machine": "home", "paths": [], "bytes": 0, "moved_at": registry.now()})
        back = self.client.post("/api/v1/services/radarr/old-copy/delete", headers=WRITE)
        self.assertEqual((back.status_code, back.json()["code"]), (409, "in_use"))
        self.assertEqual(self.jobs.jobs_for_service("system:machines"), [])


class SleepRoutesTests(MachineRoutesCase):
    """Sleeping, the sleep-and-wake test and keeping a machine awake (plan 8.6)."""

    def setUp(self) -> None:
        super().setUp()
        self.jobs = JobStore.runtime(self.paths)
        self.busy = False
        for item in (
            patch("ctl.api.runtime.job_store", lambda: self.jobs),
            patch("ctl.machines.join.machine_job_active", lambda paths=None: False),
            patch("ctl.machines.power.jobs_busy", lambda machine, store, state: self.busy),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.state.set_machine_state("box", "on", now=registry.now())

    def post(self, action: str, machine: str = "box", **body):
        return self.client.post(f"/api/v1/machines/{machine}/{action}", headers=WRITE, json=body or None)

    def queued(self) -> list[str]:
        return [job["action"] for job in self.jobs.jobs_for_service("system:machines")]

    def test_sleep_queues_its_job_for_a_machine_that_is_on(self) -> None:
        self.assertEqual(self.post("sleep").status_code, 200)
        self.assertEqual(self.queued(), ["sleep"])

    def test_the_sleep_and_wake_test_queues_its_job(self) -> None:
        self.assertEqual(self.post("test-wake").status_code, 200)
        self.assertEqual(self.queued(), ["test-wake"])

    def test_each_refusal_is_a_sentence(self) -> None:
        refused = self.post("sleep", "home")
        self.assertEqual((refused.status_code, refused.json()["code"]), (409, "home_stays_on"))
        self.state.set_machine("box", facts_json=json.dumps({"wol": "none"}))
        self.assertEqual(self.post("sleep").json()["code"], "no_wake_on_lan")
        self.state.set_machine("box", facts_json=json.dumps({"wol": "enabled"}))
        self.state.set_machine_state("box", "asleep", now=registry.now())
        self.assertEqual(self.post("sleep").json()["message"], "Box isn't on.")
        self.state.set_machine_state("box", "on", now=registry.now())
        self.busy = True
        busy = self.post("test-wake")
        self.assertEqual(
            (busy.status_code, busy.json()["message"]), (409, "Box is busy with a job, so it can't sleep now.")
        )
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.client.post("/api/v1/machines/box/sleep", headers=OPERATOR).status_code, 403)

    def test_keep_awake_takes_a_time_always_or_nothing(self) -> None:
        later = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
        stored = self.post("keep-awake", until=later.isoformat())
        self.assertEqual((stored.status_code, stored.json()["until"]), (200, later.isoformat()))
        self.assertEqual(registry.get("box", self.paths).keep_awake_until, later.isoformat())
        self.assertEqual(self.post("keep-awake", until="always").json()["until"], "always")
        self.assertEqual(registry.get("box", self.paths).keep_awake_until, "always")
        self.assertNotIn("until", self.post("keep-awake", until=None).json())
        self.assertIsNone(registry.get("box", self.paths).keep_awake_until)

    def test_keep_awake_refuses_what_is_not_a_time_or_has_passed(self) -> None:
        for bad in ("tonight", (datetime.now(UTC) - timedelta(hours=1)).isoformat()):
            refused = self.post("keep-awake", until=bad)
            self.assertEqual((refused.status_code, refused.json()["code"]), (422, "invalid_time"), bad)
        self.assertEqual(self.post("keep-awake", "nowhere", until="always").status_code, 404)


class AsleepPageTests(MachineRoutesCase):
    """The page Caddy shows for an app on another machine that doesn't answer (plan 12.3)."""

    def setUp(self) -> None:
        super().setUp()
        for item in (
            patch("ctl.machines.registry.machine_of", self.machine_of),
            patch("ctl.api.routes.machines.tailnet_dns_name", lambda: "home.ts.net"),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.state.place_app("immich", "box", None)
        self.state.set_machine_state("box", "asleep", now=registry.now())

    def machine_of(self, app_id: str, paths=None) -> registry.Machine:
        return registry.Machine.from_row(self.state.placed_on(app_id) or self.state.home_machine())

    def page(self, app: str = "immich", back: str | None = None, headers: dict | None = None):
        headers = {"x-mu3lab-proxy-token": PROXY_TOKEN} if headers is None else headers
        return self.client.get(
            "/machine-asleep", params={"app": app}, headers=headers | ({"x-mu3lab-return": back} if back else {})
        )

    def test_it_needs_the_front_doors_key_but_no_person(self) -> None:
        self.assertEqual(self.page(headers={}).status_code, 401)
        self.assertEqual(self.page(headers={"x-mu3lab-proxy-token": "wrong"}).status_code, 401)
        self.assertEqual(self.page().status_code, 502)

    def test_an_asleep_machine_and_one_that_is_offline_say_different_things(self) -> None:
        asleep = self.page()
        self.assertIn("Immich is asleep", asleep.text)
        self.assertIn("Immich runs on Box, which is asleep to save power.", asleep.text)
        self.state.set_machine_state("box", "offline", now=registry.now())
        gone = self.page()
        self.assertIn("Box isn&#x27;t answering.", gone.text)
        self.assertNotIn("is asleep", gone.text)
        self.assertIn("Open Mu3Lab to wake it", gone.text)

    def test_the_button_opens_the_dashboards_page_and_keeps_only_an_address_of_ours(self) -> None:
        good = "https://home.ts.net:8450/albums?x=1"
        link = self.page(back=good).text
        self.assertIn(
            "https://home.ts.net:8446/asleep/box?app=immich&amp;return=https%3A%2F%2Fhome.ts.net%3A8450%2Falbums%3Fx%3D1",
            link,
        )
        for foreign in (
            "https://evil.example/x",
            "http://home.ts.net:8450/x",
            "https://home.ts.net.evil.example/x",
            "https://evil.example@home.ts.net/x",
            "https://home.ts.net@evil.example/x",
            "https://home.ts.net:8450\\@evil.example/",
            "//evil.example/x",
            "javascript:alert(1)",
            "https://home.ts.net:abc/x",
        ):
            text = self.page(back=foreign).text
            self.assertIn("/asleep/box?app=immich", text, foreign)
            self.assertNotIn("return=", text, foreign)

    def test_everything_is_escaped_and_nothing_can_run(self) -> None:
        self.state.set_machine("box", name="<b>Box</b>")
        answer = self.page(back='https://home.ts.net/"><script>alert(1)</script>')
        self.assertNotIn("<script", answer.text)
        self.assertNotIn("<b>Box", answer.text)
        self.assertIn("&lt;b&gt;Box&lt;/b&gt;", answer.text)
        self.assertIn("default-src 'none'", answer.headers["content-security-policy"])
        self.assertNotIn("script-src", answer.headers["content-security-policy"])

    def test_an_unknown_app_or_one_on_home_gets_a_plain_short_page(self) -> None:
        for app in ("nothing-like-it", "paperless-ngx", ""):
            answer = self.page(app)
            self.assertEqual(answer.status_code, 502)
            self.assertIn("This app isn&#x27;t available right now.", answer.text)
            self.assertNotIn("Open Mu3Lab", answer.text)


class MakeHomePlanRouteTests(MachineRoutesCase):
    """GET /machines/{id}/make-home: operators only, and what was asked reaches the plan (plan 14.6)."""

    def setUp(self) -> None:
        super().setUp()
        self.asked: list[tuple[str, dict]] = []

        def plan(machine_id, **options):
            from ctl.machines import make_home

            self.asked.append((machine_id, options))
            return make_home.MakeHomePlan(
                target="box",
                target_name="Box",
                old_home="home",
                old_name="Home",
                moves=(make_home.MoveItem("state", "Mu3Lab's settings and accounts", "", 5),),
                total_bytes=5,
                stays=(make_home.StayingApp("immich", "Immich"),),
                drives=(make_home.TargetDrive("main", "Main drive", "/", None, ""),),
                target_free_bytes=0,
                backup=make_home.BackupInfo(True, "/srv/mu3lab/backups", "", False, 0, "", ""),
                addresses=(make_home.AddressChoice("keep", "Keep", "x"), make_home.AddressChoice("target", "Use", "y")),
                address=options["address"],
                keep_name_default="box",
                can_rename=False,
                blockers=("Box is asleep. Wake it first.",),
                backup_stale=False,
                downtime_seconds=300,
            )

        patcher = patch("ctl.machines.make_home.plan", plan)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_administrator_gets_the_plan_in_the_models_shape(self) -> None:
        response = self.client.get("/api/v1/machines/box/make-home?backup=new&address=target", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(
            (body["target_name"], body["blockers"], body["address"]),
            ("Box", ["Box is asleep. Wake it first."], "target"),
        )
        self.assertEqual(
            body["moves"], [{"kind": "state", "label": "Mu3Lab's settings and accounts", "app_id": "", "bytes": 5}]
        )
        self.assertEqual(body["stays"], [{"id": "immich", "name": "Immich"}])
        self.assertEqual(
            self.asked, [("box", {"backup": "new", "backup_drive": "", "address": "target", "usual": False})]
        )

    def test_a_member_is_refused_and_so_is_a_choice_that_does_not_exist(self) -> None:
        self.assertEqual(self.client.get("/api/v1/machines/box/make-home", headers=HOUSEHOLD).status_code, 403)
        self.assertEqual(
            self.client.get("/api/v1/machines/box/make-home?backup=maybe", headers=OPERATOR).status_code, 422
        )
        self.assertEqual(self.client.get("/api/v1/machines/box/make-home?address=x", headers=OPERATOR).status_code, 422)
        self.assertEqual(self.asked, [])

    def test_an_unknown_machine_is_not_found(self) -> None:
        self.assertEqual(self.client.get("/api/v1/machines/nope/make-home", headers=OPERATOR).status_code, 404)


class MakeHomeJobRouteTests(MachineRoutesCase):
    """POST /machines/{id}/make-home, GET /machines/make-home and the rename permission (plan 14.6)."""

    def setUp(self) -> None:
        super().setUp()
        from ctl.machines import make_home

        self.make_home = make_home
        self.asked: list[tuple] = []

        def request(machine_id, choices, actor, **options):
            self.asked.append((machine_id, choices, actor))
            if self.refuse:
                raise make_home.MakeHomeError(self.refuse, "make_home_blocked")
            return {"state": "running", "step": "queued", "target": machine_id, "target_name": "Box"}

        self.refuse = ""
        for item in (
            patch("ctl.machines.make_home.request", request),
            patch(
                "ctl.machines.make_home.status",
                lambda paths=None: {"state": "running", "step": "pause", "detail": "Pausing", "steps": ["a"]},
            ),
        ):
            item.start()
            self.addCleanup(item.stop)

    def post(self, body: dict, headers: dict | None = None):
        return self.client.post("/api/v1/machines/box/make-home", headers=headers or WRITE, json=body)

    def test_an_administrator_starts_it_and_the_choices_reach_the_job(self) -> None:
        response = self.post({"address": "keep", "keep_name": "power-pc", "backup": "copy", "backup_drive": "/mnt/s"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["step"], "queued")
        machine, choices, _actor = self.asked[0]
        self.assertEqual(
            (machine, choices.address, choices.keep_name, choices.backup, choices.backup_drive),
            ("box", "keep", "power-pc", "copy", "/mnt/s"),
        )

    def test_a_blocker_is_a_sentence_with_a_conflict_status(self) -> None:
        self.refuse = "Box is asleep. Wake it first."
        response = self.post({})
        self.assertEqual((response.status_code, response.json()["message"]), (409, "Box is asleep. Wake it first."))

    def test_a_member_cannot_start_it_and_a_choice_that_does_not_exist_is_refused(self) -> None:
        household = WRITE | {"x-authentik-groups": "mu3lab-household"}
        self.assertEqual(self.post({}, household).status_code, 403)
        self.assertEqual(self.post({"address": "x"}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/machines/nope/make-home", headers=WRITE, json={}).status_code, 404)
        self.assertEqual(self.asked, [])

    def test_every_signed_in_member_can_read_how_it_is_going(self) -> None:
        member = OPERATOR | {"x-authentik-groups": "mu3lab-household"}
        for headers in (member, OPERATOR):
            response = self.client.get("/api/v1/machines/make-home", headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual((response.json()["state"], response.json()["detail"]), ("running", "Pausing"))
        self.assertEqual(self.client.get("/api/v1/machines/make-home").status_code, 403)  # nobody signed in

    def test_allowing_rename_asks_tailscale_and_says_whether_it_is_allowed_now(self) -> None:
        from ctl.sharing import tailscale_share

        given: list[tuple] = []
        with (
            patch("ctl.api.routes.machines.tailnet_node_id", lambda: "nOLD"),
            patch("ctl.sharing.tailscale_share.allow_rename", lambda node, name: given.append((node, name))),
            patch("ctl.sharing.tailscale_share.can_rename_devices", lambda: True),
        ):
            response = self.client.post("/api/v1/machines/make-home/allow-rename", headers=WRITE)
        self.assertEqual((response.status_code, response.json()), (200, {"allowed": True, "message": ""}))
        self.assertEqual(given, [("nOLD", "home")])  # the home machine's own name: nothing changes
        with (
            patch("ctl.api.routes.machines.tailnet_node_id", lambda: "nOLD"),
            patch(
                "ctl.sharing.tailscale_share.allow_rename",
                side_effect=tailscale_share.TailscaleError("No write access."),
            ),
        ):
            response = self.client.post("/api/v1/machines/make-home/allow-rename", headers=WRITE)
        self.assertEqual(response.json(), {"allowed": False, "message": "No write access."})
        household = WRITE | {"x-authentik-groups": "mu3lab-household"}
        self.assertEqual(
            self.client.post("/api/v1/machines/make-home/allow-rename", headers=household).status_code, 403
        )
