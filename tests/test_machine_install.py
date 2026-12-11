"""Install, uninstall, update and compute switch on another machine (docs/multi-machine-plan.md, 9.5 and 9.6).

Docker, the agent and the link are never run: their calls are patched, as in test_machine_links.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctl.engine import install, machine_layout
from ctl.engine.download_manager import DownloadManager
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import app_releases, compute_switch, restore, update
from ctl.lifecycle.uninstall import uninstall_application
from ctl.machines import agent_client, registry
from ctl.machines.versions import home_version
from ctl.store import db
from ctl.store.control_state import ControlState
from ctl.tasks.install_batches import InstallBatchStore
from ctl.tasks.jobs import JobStore
from tests.support import runtime_paths
from tests.test_engine_install import InstallTests

REAL_DOWNLOAD_IMAGES = install.download_images  # the engine's own tests replace it on the module
IDENTITY = {"owner_uid": "uid", "username": "operator", "email": "o@test", "display_name": "Operator"}


def add_power_pc(state: ControlState, **facts: object) -> None:
    state.add_machine(
        "power-pc",
        "Power PC",
        registry.now(),
        node_id="n1",
        tailnet_ip="100.64.0.7",
        facts_json=json.dumps(facts),
        agent_version=home_version(),
    )
    state.set_machine_state("power-pc", "on", now=registry.now())


class OnAnotherMachine(InstallTests):
    """The install flow of the engine's own tests, with Power PC joined."""

    def setUp(self) -> None:
        super().setUp()
        # Machines are read from the runtime database, which the engine's own job store doesn't use.
        self.state = ControlState(db.database(self.paths))
        self.state.ensure_home_machine("Home", "home")
        add_power_pc(self.state)
        self.refreshed: list[bool] = []
        for target, value in (
            ("ctl.engine.machine_layout.cached", MagicMock(return_value=self.registry.catalog)),
            ("ctl.engine.project.agent_client.sync_project", MagicMock()),
            ("ctl.engine.install.link.refresh_all", MagicMock(side_effect=lambda *a, **k: self.refreshed.append(True))),
        ):
            patcher = patch(target, value)
            self.mocks[target] = patcher.start()
            self.addCleanup(patcher.stop)

    def install_on(self, machine: str = "", action: str = "install") -> dict:
        job = self.store.create(
            kind="lifecycle",
            service_id=self.app.id,
            action=action,
            actor="owner",
            params={"machine": machine} if machine else None,
        )
        claimed = self.store.claim("worker")
        install.run_install(self.store, self.state, claimed, self.service, self.registry, "owner", self.root)
        return self.store.get(job["id"])

    def test_machine_the_app_is_placed_and_linked_before_it_is_checked(self) -> None:
        job = self.install_on("power-pc")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(self.state.app_machine(self.app.id), "power-pc")
        self.assertEqual(self.refreshed, [True])

    def test_machine_without_a_choice_the_app_stays_on_home_and_nothing_is_recorded(self) -> None:
        job = self.install_on()
        self.assertEqual(job["state"], "succeeded")
        self.assertIsNone(self.state.placed_on(self.app.id))
        self.assertEqual(self.refreshed, [])

    def test_machine_without_a_choice_an_app_still_placed_goes_back_there(self) -> None:
        self.state.place_app(self.app.id, "power-pc", None)  # removed with its data kept there
        job = self.install_on()
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(self.state.app_machine(self.app.id), "power-pc")

    def test_machine_choosing_home_over_its_old_machine_forgets_that_placement(self) -> None:
        self.state.place_app(self.app.id, "power-pc", None)
        job = self.install_on("home")
        self.assertEqual(job["state"], "succeeded")
        self.assertIsNone(self.state.placed_on(self.app.id))

    def test_machine_a_machine_that_is_asleep_is_refused_with_its_reason(self) -> None:
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        job = self.install_on("power-pc")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["error_code"], "machine_not_allowed")
        self.assertEqual(job["detail"], "Power PC is asleep. Wake it first.")
        self.assertIsNone(self.state.placed_on(self.app.id))

    def test_machine_a_failed_install_keeps_its_machine_for_the_retry(self) -> None:
        self.mocks["wait_healthy"].return_value = (False, "no answer")
        job = self.install_on("power-pc")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.state.app_machine(self.app.id), "power-pc")

    def test_machine_a_failed_retry_keeps_the_app_where_it_was(self) -> None:
        self.state.place_app(self.app.id, "power-pc", None)
        self.mocks["wait_healthy"].return_value = (False, "no answer")
        job = self.install_on(action="retry_setup")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.state.app_machine(self.app.id), "power-pc")

    def test_machine_images_are_downloaded_into_the_apps_machine(self) -> None:
        folder = self.paths.projects / self.app.id
        with (
            patch("ctl.engine.install.actions.project_context", return_value="mu3lab-power-pc"),
            patch("ctl.engine.install.actions.compose_image_list", return_value=(0, ["example/app:1"])),
            patch("ctl.engine.install.image_fetch.fetch_images") as fetch,
        ):
            REAL_DOWNLOAD_IMAGES(
                folder, self.app.id, "job", lambda _line: None, compose=MagicMock(overrides=lambda: [])
            )
        self.assertEqual(fetch.call_args.kwargs["context"], "mu3lab-power-pc")


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    """Only this module's own tests: the engine's tests it builds on run in their own module."""
    suite = loader.loadTestsFromTestCase(OnAnotherMachine)
    own = [test for test in suite if test._testMethodName.startswith("test_machine_")]  # type: ignore[attr-defined]
    others = [loader.loadTestsFromTestCase(case) for case in (Choosing, Batches, Leaving, Guards)]
    return unittest.TestSuite([*own, *others])


class Household(unittest.TestCase):
    """A temporary runtime with home and Power PC recorded."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root)
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(db.database(self.paths))
        self.state.ensure_home_machine("Home", "home")
        add_power_pc(self.state, gpu_kind="nvidia", gpu_memory_bytes=8 * 1024**3)


class Choosing(Household):
    """Which machine a new install starts on, and which it may go to."""

    def setUp(self) -> None:
        super().setUp()
        catalog = MagicMock()
        catalog.get.return_value.manifest.home_only = False
        catalog.get.return_value.manifest.service.uses_gpu = False
        catalog.group.return_value = {"mealie"}
        catalog.apps = []
        patcher = patch("ctl.engine.machine_layout.cached", return_value=catalog)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_app_with_no_choice_goes_to_home(self) -> None:
        self.assertEqual(machine_layout.chooser(self.paths)("mealie", ""), "home")

    def test_a_picked_machine_that_is_on_is_accepted(self) -> None:
        self.assertEqual(machine_layout.chooser(self.paths)("mealie", "power-pc"), "power-pc")

    def test_a_picked_machine_that_is_asleep_is_refused_with_its_reason(self) -> None:
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        with self.assertRaisesRegex(ValueError, "Power PC is asleep. Wake it first."):
            machine_layout.chooser(self.paths)("mealie", "power-pc")

    def test_an_unknown_machine_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "no machine 'nope'"):
            machine_layout.chooser(self.paths)("mealie", "nope")

    def test_an_app_installed_on_another_machine_is_not_installed_again_elsewhere(self) -> None:
        app = MagicMock()
        app.id, app.manifest.tier = "mealie", "optional"
        machine_layout.cached.return_value.apps = [app]
        project = self.paths.projects / "mealie"
        project.mkdir(parents=True)
        (project / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        self.state.place_app("mealie", "power-pc", None)
        with self.assertRaisesRegex(ValueError, "already installed on Power PC"):
            machine_layout.chooser(self.paths)("mealie", "home")
        self.assertEqual(machine_layout.chooser(self.paths)("mealie", ""), "power-pc")

    def test_before_a_home_machine_is_recorded_everything_is_home(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            fresh = RuntimePaths(Path(empty))
            fresh.state.mkdir(parents=True)
            self.assertEqual(machine_layout.chooser(fresh)("mealie", "power-pc"), "")

    def test_the_install_plan_lists_every_machine_with_its_reason(self) -> None:
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        choices = machine_layout.machine_choices("mealie", machine_layout.gather(self.paths))
        self.assertEqual(
            choices,
            [
                {"id": "home", "name": "Home", "allowed": True, "reason": ""},
                {
                    "id": "power-pc",
                    "name": "Power PC",
                    "allowed": False,
                    "reason": "Power PC is asleep. Wake it first.",
                },
            ],
        )


class Batches(Household):
    """A batch carries one machine per app, and downloads into it."""

    def setUp(self) -> None:
        super().setUp()
        database = db.database(self.paths)
        self.jobs, self.batches = JobStore(database), InstallBatchStore(database)
        for target in (
            "ctl.tasks.install_batches.workflow_secrets.save_job_identity",
            "ctl.tasks.install_batches.workflow_secrets.delete_by_job",
        ):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("ctl.tasks.install_batches.workflow_secrets.job_identity", return_value=IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def create(self, choose, machines: dict[str, str] | None = None) -> dict:
        from ctl.catalog.registry import load

        return self.batches.create(
            load(),
            ["mealie"],
            actor="operator",
            owner_uid="uid",
            identity=IDENTITY,
            idempotency_key="",
            jobs=self.jobs,
            control=self.state,
            machines=machines,
            choose_machine=choose,
        )

    def test_each_item_and_its_job_carry_the_machine(self) -> None:
        batch = self.create(lambda app, picked: picked or "home", {"mealie": "power-pc"})
        self.assertEqual([item["machine"] for item in batch["items"]], ["power-pc"])
        self.batches.set_download_state(batch["id"], 0, "ready")
        self.batches.continue_batch(batch["id"], self.jobs)
        job = self.jobs.get(self.batches.get(batch["id"])["items"][0]["job_id"])
        self.assertEqual(json.loads(job["params_json"]), {"machine": "power-pc"})

    def test_a_refused_machine_makes_no_batch(self) -> None:
        def refuse(_app: str, _picked: str) -> str:
            raise ValueError("Power PC is asleep. Wake it first.")

        with self.assertRaisesRegex(ValueError, "asleep"):
            self.create(refuse, {"mealie": "power-pc"})
        self.assertIsNone(self.batches.latest("uid"))

    def test_the_download_goes_into_the_batchs_machine(self) -> None:
        item = {"batch_id": "b", "ordinal": 0, "service_id": "mealie", "machine": "power-pc"}
        power = registry.Machine.from_row(self.state.machine("power-pc") or {})
        with patch("ctl.engine.download_manager.registry.get", return_value=power) as get:
            context = DownloadManager._context(item, "mealie")
        self.assertEqual(context, "mu3lab-power-pc")
        get.assert_called_once_with("power-pc")


class Leaving(Household):
    """Uninstalling an app that runs on Power PC."""

    def run_uninstall(self, *, delete: bool, machine_state: str = "on", client: MagicMock | None = None):
        from ctl.catalog.registry import load

        self.state.place_app("mealie", "power-pc", None)
        self.state.set_machine_state("power-pc", machine_state, now=registry.now())
        project = self.paths.projects / "mealie"
        project.mkdir(parents=True)
        (project / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        (self.paths.data / "mealie").mkdir(parents=True)
        client = client or MagicMock()
        with (
            runtime_paths(self.paths),
            patch("ctl.machines.registry.RuntimePaths", return_value=self.paths),
            patch("ctl.lifecycle.uninstall._release_chat_connectors", return_value=True),
            patch("ctl.lifecycle.uninstall._connector_projects", return_value=["mcp-mealie-adapter"]),
            patch("ctl.lifecycle.uninstall.Authentik.runtime"),
            patch("ctl.lifecycle.uninstall.actions.compose_down", return_value=(0, "")),
            patch("ctl.lifecycle.uninstall.actions.compose_image_list", return_value=(0, [])),
            patch("ctl.lifecycle.uninstall.actions.project_context", return_value="mu3lab-power-pc"),
            patch("ctl.engine.routes.withdraw", return_value=(True, "removed")),
            patch("ctl.lifecycle.uninstall.actions.docker_cmd", return_value=(0, "")) as docker,
            patch("ctl.lifecycle.uninstall.agent_client.AgentClient", client),
            patch("ctl.lifecycle.uninstall.link.refresh_all") as refresh,
        ):
            result = uninstall_application(
                load().get("mealie"),
                load(),
                Path(__file__).resolve().parents[1],
                lambda _l: None,
                lambda *_a: None,
                delete=delete,
            )
        return result, client.return_value, refresh, docker

    def test_keeping_data_removes_the_project_there_and_keeps_the_placement(self) -> None:
        (ok, _stage, detail), agent, refresh, docker = self.run_uninstall(delete=False)
        self.assertTrue(ok, detail)
        self.assertEqual(
            [call.args[0] for call in agent.delete_project.call_args_list], ["mealie", "mcp-mealie-adapter"]
        )
        self.assertEqual(self.state.app_machine("mealie"), "power-pc")  # a reinstall goes back to its data
        refresh.assert_called_once()
        docker.assert_not_called()

    def test_deleting_data_runs_the_file_mover_on_that_machine(self) -> None:
        (ok, _stage, detail), _agent, refresh, docker = self.run_uninstall(delete=True)
        self.assertTrue(ok, detail)
        self.assertIn("mu3lab-power-pc", [call.kwargs.get("context") for call in docker.call_args_list])
        self.assertIsNone(self.state.placed_on("mealie"))
        refresh.assert_called_once()

    def test_a_machine_that_is_off_is_not_touched_and_keeps_its_placement(self) -> None:
        (ok, stage, detail), agent, _refresh, _docker = self.run_uninstall(delete=False, machine_state="asleep")
        self.assertFalse(ok)
        self.assertEqual(stage, "remove_containers")
        self.assertIn("Power PC isn't available", detail)
        agent.delete_project.assert_not_called()
        self.assertEqual(self.state.app_machine("mealie"), "power-pc")

    def test_an_unreachable_agent_fails_the_job_and_keeps_the_placement_for_the_retry(self) -> None:
        client = MagicMock()
        client.return_value.delete_project.side_effect = agent_client.MachineUnreachable("Power PC", "timed out")
        (ok, stage, detail), *_ = self.run_uninstall(delete=False, client=client)
        self.assertFalse(ok)
        self.assertEqual(stage, "remove_project")
        self.assertIn("could not be removed from Power PC", detail)
        self.assertEqual(self.state.app_machine("mealie"), "power-pc")


class Guards(Household):
    """What isn't done yet on another machine (updates), and the compute switch."""

    def setUp(self) -> None:
        super().setUp()
        self.state.place_app("mealie", "power-pc", None)
        for target in ("ctl.machines.registry.RuntimePaths", "ctl.lifecycle.compute_switch.RuntimePaths"):
            patcher = patch(target, return_value=self.paths)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_an_update_waits_while_the_machine_is_being_brought_up_to_date(self) -> None:
        from ctl.catalog.registry import load

        self.state.set_machine("power-pc", agent_version="0.0.1")
        with self.assertRaises(update.UpdateFailed) as caught:
            update.update(
                load().get("mealie"), Path("."), "1", print, print, job_id="j", running=True, paths=self.paths
            )
        self.assertEqual(
            str(caught.exception), "Nothing changed: Power PC is being brought up to date. Try again in a few minutes."
        )

    def test_the_backup_step_looks_for_the_apps_data_on_its_machine_not_on_home(self) -> None:
        data = restore.Data(registry.machine_of("mealie", self.paths), self.paths)
        folders = [self.paths.data / "mealie", self.paths.data / "mealie-db"]
        with patch.object(restore.Data, "exists", side_effect=lambda name: name == "mealie"):
            self.assertEqual(update._present(folders, data, self.paths), folders[:1])

    def test_the_restore_is_no_longer_refused_for_another_machine_but_waits_for_it_to_be_on(self) -> None:
        from ctl.catalog.registry import load

        self.assertFalse(hasattr(app_releases, "OTHER_MACHINE_RESTORE"))
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        with self.assertRaisesRegex(restore.RestoreFailed, "Power PC isn't on"):
            restore.restore(
                load().get("mealie"), Path("."), "snap", print, print, job_id="j", running=True, paths=self.paths
            )

    def snapshot_update(self, machine: registry.Machine | None) -> dict:
        from ctl.catalog.registry import load
        from ctl.engine import service_state

        release = {"installed_version": "1", "approved_version": "2", "update_available": True}
        with (
            patch("ctl.lifecycle.app_releases.status", return_value=release),
            patch.object(service_state, "_compose_state", return_value="absent"),
            patch("ctl.lifecycle.compute_switch.info", return_value={}),
        ):
            return service_state.status(load().get("mealie"), "", Path("."), set(), {}, machine=machine)["update"]

    def test_the_snapshot_does_not_offer_an_update_while_its_machine_is_behind(self) -> None:
        self.state.set_machine("power-pc", agent_version="0.0.1")
        update_state = self.snapshot_update(registry.machine_of("mealie", self.paths))
        self.assertFalse(update_state["update_available"])
        self.assertIn("being brought up to date", update_state["blocked_reason"])

    def test_the_snapshot_offers_an_update_for_an_app_on_another_machine_that_matches_home(self) -> None:
        from ctl.machines.versions import home_version

        self.state.set_machine("power-pc", agent_version=home_version())
        update_state = self.snapshot_update(registry.machine_of("mealie", self.paths))
        self.assertTrue(update_state["update_available"])
        self.assertEqual(update_state["blocked_reason"], "")

    def test_the_snapshot_still_offers_an_update_for_an_app_on_home(self) -> None:
        update_state = self.snapshot_update(None)
        self.assertTrue(update_state["update_available"])
        self.assertEqual(update_state["blocked_reason"], "")

    def test_an_app_without_a_release_record_takes_its_machines_graphics_card(self) -> None:
        self.assertEqual(registry.card_of("mealie", self.paths), "nvidia")
        self.state.unplace_app("mealie")
        self.assertIsNone(registry.card_of("mealie", self.paths))

    def test_the_compose_overrides_follow_the_machines_card_when_the_app_has_no_record(self) -> None:
        from ctl.lifecycle import compose_settings

        with patch("ctl.host.compute.resolved_mode", return_value="cpu") as resolved:
            compose_settings.compose_overrides("mealie", self.paths.projects / "mealie", self.paths)
        resolved.assert_called_once_with("nvidia")

    def test_libraries_are_not_made_on_home_for_an_app_on_another_machine(self) -> None:
        from ctl.engine import project

        app = MagicMock()
        app.manifest.media = [MagicMock()]
        app.manifest.media[0].name = "Movies"
        power = registry.machine_of("mealie", self.paths)
        project._media_folders(app, project.Facts("", self.paths, MagicMock(), power))
        self.assertFalse((self.paths.media / "Movies").exists())
        project._media_folders(app, project.Facts("", self.paths, MagicMock()))
        self.assertTrue((self.paths.media / "Movies").is_dir())

    def test_the_alert_for_an_update_covers_apps_on_other_machines_but_not_lost_ones(self) -> None:
        from ctl.alerts import checks

        self.state.set_installation("mealie", "running", job_id="j")
        asked: list[str] = []
        release = {"update_available": False, "files_only": False}
        with patch("ctl.alerts.checks.app_releases.status", side_effect=lambda s, *a: asked.append(s.id) or release):
            checks.updates(self.paths)
        self.assertIn("mealie", asked)
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        self.state.forget_machine("power-pc", now=registry.now())
        asked.clear()
        with patch("ctl.alerts.checks.app_releases.status", side_effect=lambda s, *a: asked.append(s.id) or release):
            checks.updates(self.paths)
        self.assertNotIn("mealie", asked)

    def test_the_compute_switch_follows_the_machines_graphics_card(self) -> None:
        service = MagicMock(uses_gpu=True)
        service.id = "mealie"
        service.compose_path.return_value = Path("/nonexistent")
        with patch("ctl.lifecycle.compute_switch.resolved_mode", return_value="nvidia") as resolved:
            compute_switch.wanted(service, Path("."), self.paths)
        resolved.assert_called_once_with("nvidia")

    def test_the_compute_switch_on_home_follows_the_compute_mode(self) -> None:
        self.state.unplace_app("mealie")
        service = MagicMock(uses_gpu=True)
        service.id = "mealie"
        service.compose_path.return_value = Path("/nonexistent")
        with patch("ctl.lifecycle.compute_switch.resolved_mode", return_value="cpu") as resolved:
            compute_switch.wanted(service, Path("."), self.paths)
        resolved.assert_called_once_with(None)


if __name__ == "__main__":
    unittest.main()
