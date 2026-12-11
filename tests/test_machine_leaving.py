"""Keeping machines on home's version, removing and forgetting them, and restoring lost apps (plan 15.2 and 15.4).

Docker, the agent and Kopia are never run: their calls are patched or replaced by plain fakes.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctl.drives import libraries
from ctl.engine import service_ops
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import restore_onto, uninstall
from ctl.lifecycle.restore import RestoreFailed
from ctl.machines import jobs, join, leaving, link, registry, upkeep, versions
from ctl.machines.agent_client import MachineUnreachable
from ctl.machines.versions import home_version
from ctl.status import display
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobStore, job_params


def _quiet(_line: str) -> None:
    return None


def _quiet2(_stage: str, _detail: str) -> None:
    return None


REAL_GET, REAL_PLACE, REAL_UNDO = registry.get, restore_onto.place, restore_onto.undo


class Fleet(unittest.TestCase):
    """Home and Power PC (on, on home's version) in a temporary runtime folder."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        now = registry.now()
        self.state.add_machine(
            "power-pc", "Power PC", now, node_id="n1", tailnet_ip="100.64.0.7", agent_version=home_version()
        )
        self.state.set_machine_state("power-pc", "on", now=now)
        SecretStore(self.paths).put("machine:power-pc", "agent_token", "t" * 64)
        SecretStore(self.paths).put("machine:power-pc", "kopia_password", "secret")

    def machine(self, machine_id: str = "power-pc") -> registry.Machine:
        return registry.get(machine_id, self.paths)


class AgentVersion(Fleet):
    """15.2: a machine that differs from home is updated, once, and work waits for it."""

    class Agent:
        def __init__(self, version: str | None) -> None:
            self.version = version

        def health(self) -> dict:
            return {"ok": True} | ({"version": self.version} if self.version is not None else {})

        def system(self) -> dict:
            return {}

    def look(self, version: str | None, memory: upkeep.Memory, clock: float = 1000.0) -> None:
        upkeep.look(self.machine(), memory, self.paths, client=lambda _m: self.Agent(version), clock=lambda: clock)

    def queued(self) -> list[dict]:
        return [job for job in JobStore.runtime(self.paths).jobs() if job["action"] == "update-agent"]

    def test_a_different_version_queues_one_update_even_when_looked_at_again(self) -> None:
        memory = upkeep.Memory()
        self.look("0.0.9", memory)
        self.look("0.0.9", memory, clock=1020.0)
        self.assertEqual(len(self.queued()), 1)
        self.assertEqual(self.machine().agent_version, "0.0.9")  # what it reported is recorded

    def test_the_same_version_or_none_reported_queues_nothing(self) -> None:
        memory = upkeep.Memory()
        self.look(home_version(), memory)
        self.look(None, memory)
        self.assertEqual(self.queued(), [])

    def test_a_failed_update_is_not_tried_again_for_an_hour(self) -> None:
        memory = upkeep.Memory()
        self.look("0.0.9", memory)
        store = JobStore.runtime(self.paths)
        store.transition(str(self.queued()[0]["id"]), "failed", actor="test", detail="x")
        self.look("0.0.9", memory, clock=1000.0 + 600)
        self.assertEqual(len(self.queued()), 1)
        self.look("0.0.9", memory, clock=1000.0 + versions.UPDATE_RETRY_SECONDS + 1)
        self.assertEqual(len(self.queued()), 2)

    def test_work_for_a_machine_that_differs_is_refused_with_a_sentence(self) -> None:
        self.assertEqual(versions.refusal(self.machine()), "")
        self.state.set_machine("power-pc", agent_version="0.0.9")
        self.assertEqual(
            versions.refusal(self.machine()), "Power PC is being brought up to date. Try again in a few minutes."
        )
        with patch.object(versions, "update_failed", return_value=frozenset({"power-pc"})):
            self.assertIn("couldn't be updated", versions.refusal(self.machine()))
        self.state.set_machine("power-pc", agent_version=home_version())
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        self.assertEqual(versions.refusal(self.machine()), "Power PC isn't on. Wake it first.")
        self.assertEqual(versions.refusal(registry.home(self.paths)), "")

    def test_the_machines_view_says_which_version_it_runs_and_whether_it_matches(self) -> None:
        from ctl.api import machine_view

        self.state.set_machine("power-pc", agent_version="0.0.9")
        shown = machine_view.view(self.machine(), 0)
        self.assertEqual((shown.version, shown.up_to_date), ("0.0.9", False))
        home = machine_view.view(registry.home(self.paths), 0)
        self.assertEqual((home.version, home.up_to_date), (home_version(), True))

    def run_update(self, answers: list[object]) -> list[str]:
        """Run ``update_agent`` with an agent that answers ``health`` from ``answers`` (an Exception is raised)."""
        agent = MagicMock()

        def health() -> dict:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return {"version": answer}

        agent.health.side_effect = health
        log: list[str] = []
        ticks = iter(range(0, 100000, 100))
        with patch.object(link, "refresh_all") as refreshed:
            try:
                versions.update_agent(
                    self.machine(),
                    log.append,
                    self.paths,
                    client=lambda _m, _p: agent,
                    root=Path("."),
                    sleep=lambda _s: None,
                    clock=lambda: float(next(ticks)),
                )
            finally:
                self.update_calls = agent.update.call_args_list
                self.refreshed = refreshed.call_count
        return log

    def test_the_update_job_waits_for_the_new_version_links_again_and_leaves_it_on(self) -> None:
        self.state.set_machine("power-pc", agent_version="0.0.9")
        with patch.object(versions, "release_ref", return_value="v0.2.0"):
            self.run_update([MachineUnreachable("Power PC", "restarting"), home_version()])
        self.assertEqual([call.args for call in self.update_calls], [(home_version(),)])
        self.assertEqual(self.refreshed, 1)
        self.assertEqual((self.machine().state, self.machine().agent_version), ("on", home_version()))

    def test_an_update_that_never_arrives_fails_and_leaves_the_machine_on(self) -> None:
        self.state.set_machine("power-pc", agent_version="0.0.9")
        with patch.object(versions, "release_ref", return_value="v0.2.0"), self.assertRaises(versions.UpdateFailed):
            self.run_update(["0.0.9"] * 500)
        self.assertEqual(self.machine().state, "on")

    def test_the_worker_runs_the_job_and_a_failure_raises_the_alert(self) -> None:
        store = JobStore.runtime(self.paths)
        queued = join.queue(store, "update-agent", "power-pc", "machine-upkeep", "Updating.")
        claimed = store.get(queued["id"])
        with (
            patch("ctl.machines.jobs.RuntimePaths", lambda: self.paths),
            patch("ctl.machines.jobs.registry.get", lambda machine_id: REAL_GET(machine_id, self.paths)),
            patch.object(versions, "update_agent", side_effect=versions.UpdateFailed("It didn't come back.")),
            patch("ctl.machines.jobs.alert_checks.machine_trouble") as alert,
        ):
            jobs.execute_claimed(store, claimed, "worker", Path("."))
        self.assertEqual(store.get(queued["id"])["state"], "failed")
        alert.assert_called_once_with("version", "power-pc", "Power PC", self.paths)

    def test_placement_refuses_a_machine_that_differs_with_the_same_sentence(self) -> None:
        from ctl.engine import machine_layout

        self.state.set_machine("power-pc", agent_version="0.0.9")
        with patch("ctl.engine.machine_layout.libraries.locations", return_value={}):
            layout = machine_layout.gather(self.paths)
        ok, reason = machine_layout.placement.allowed("mealie", "power-pc", layout)
        self.assertFalse(ok)
        self.assertEqual(reason, "Power PC is being brought up to date. Try again in a few minutes.")


class Departures(Fleet):
    """15.4: remove while it answers, forget when it is gone."""

    def setUp(self) -> None:
        super().setUp()
        for prefix in registry.PER_MACHINE_PREFIXES:
            folder = self.paths.projects / f"{prefix}power-pc"
            folder.mkdir(parents=True)
            (folder / "docker-compose.yml").write_text("services: {}\n")
        self.calls: list[str] = []
        for target, value in (
            ("ctl.machines.leaving.actions.compose_down", self.compose_down),
            ("ctl.machines.leaving.remote.remove_machine_user", self.kopia_user),
            ("ctl.machines.leaving.link.refresh_all", lambda *a, **k: self.calls.append("link-refresh")),
            ("ctl.machines.join._docker", lambda log, argv, context=None, **k: (0, "")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.agent = MagicMock()
        self.agent.forget_home.side_effect = lambda: self.calls.append("forget-home")
        self.agent.delete_project.side_effect = lambda name: self.calls.append(f"delete:{name}")

    def compose_down(self, folder: Path, log, **options) -> tuple[int, str]:
        self.calls.append(f"down:{folder.name}")
        return 0, ""

    def kopia_user(self, machine_id: str, log=None, paths=None) -> None:
        self.calls.append(f"kopia-user:{machine_id}")
        SecretStore(self.paths).delete(f"machine:{machine_id}", "kopia_password")

    def remove(self) -> None:
        leaving.remove(self.machine(), lambda _line: None, self.paths, client=lambda _m, _p: self.agent)

    def test_a_machine_with_apps_is_refused_naming_them_and_nothing_is_touched(self) -> None:
        self.state.place_app("mealie", "power-pc", None)
        with self.assertRaisesRegex(leaving.Refused, r"Move Mealie off Power PC first\."):
            self.remove()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.machine().state, "on")

    def test_it_succeeds_once_the_apps_have_moved_and_cleans_up_everything(self) -> None:
        self.state.place_app("mealie", "power-pc", None)
        self.state.unplace_app("mealie")  # the move finished
        self.remove()
        self.assertEqual(
            self.calls[:9],
            [
                "down:mu3lab-link-power-pc",
                "delete:mu3lab-link-power-pc",
                "down:tailnet-relay-power-pc",
                "delete:tailnet-relay-power-pc",
                "down:backup-client-power-pc",
                "delete:backup-client-power-pc",
                "down:media-share-power-pc",
                "delete:media-share-power-pc",
                "forget-home",
            ],
        )
        self.assertIn("kopia-user:power-pc", self.calls)
        self.assertEqual(SecretStore(self.paths).list_names("machine:power-pc"), [])
        for prefix in registry.PER_MACHINE_PREFIXES:
            self.assertFalse((self.paths.projects / f"{prefix}power-pc").exists())
        self.assertIn("link-refresh", self.calls)  # the other machines stop reaching it
        # The row stays (the foreign key), marked, and is listed nowhere.
        self.assertIsNotNone(self.state.machine("power-pc")["forgotten_at"])
        self.assertEqual([m.id for m in registry.all_machines(self.paths)], ["home"])
        with self.assertRaises(LookupError):
            registry.get("power-pc", self.paths)

    def test_old_copies_there_are_deleted_first_and_named_for_the_dialog(self) -> None:
        self.state.place_app("mealie", "home", {"machine": "power-pc", "bytes": 5, "moved_at": "x"})
        self.assertEqual(leaving.removal_deletes(self.machine(), self.paths), ["Mealie"])

        def delete(app: str, log, paths=None) -> str:
            self.calls.append(f"old-copy:{app}")
            self.state.clear_old_copy(app)
            return "done"

        with patch("ctl.machines.leaving.moves.delete_old_copy", delete):
            self.remove()
        self.assertEqual(self.calls[0], "old-copy:mealie")
        self.assertIn("forget-home", self.calls)
        self.assertIsNotNone(self.state.machine("power-pc")["forgotten_at"])

    def test_old_copies_of_libraries_there_are_deleted_too_and_their_records_go(self) -> None:
        old = {"machine": "power-pc", "path": "/srv/mu3lab/media/audiobooks", "drive_name": "the main drive"}
        libraries.save({"media-audiobooks": {"old": [old]}}, self.paths)
        self.assertEqual(leaving.library_copies_on(self.machine(), self.paths), [("media-audiobooks", old["path"])])
        self.assertIn("media-audiobooks library", leaving.removal_deletes(self.machine(), self.paths))
        deleted: list[tuple[str, str]] = []
        with patch.object(libraries, "delete_old", lambda library, path, _log, _paths: deleted.append((library, path))):
            self.remove()
        self.assertEqual(deleted, [("media-audiobooks", old["path"])])
        self.assertEqual(libraries.locations(self.paths), {})  # the record is gone with the machine

    def test_an_old_copy_that_cannot_be_deleted_stops_the_removal_before_anything_comes_down(self) -> None:
        self.state.place_app("mealie", "home", {"machine": "power-pc", "bytes": 5, "moved_at": "x"})
        with (
            patch("ctl.machines.leaving.moves.delete_old_copy", side_effect=leaving.moves.MoveFailed("It is busy.")),
            self.assertRaisesRegex(leaving.Refused, "old copy of Mealie on Power PC couldn't be deleted"),
        ):
            self.remove()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.machine().state, "on")

    def test_a_machine_that_is_not_on_cannot_be_removed(self) -> None:
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        with self.assertRaisesRegex(leaving.Refused, "forget it"):
            self.remove()

    def test_a_machine_that_no_longer_answers_the_leave_request_is_still_removed(self) -> None:
        self.agent.forget_home.side_effect = MachineUnreachable("Power PC", "gone")
        self.remove()
        self.assertIsNotNone(self.state.machine("power-pc")["forgotten_at"])

    def test_a_failed_teardown_leaves_the_machine_on(self) -> None:
        self.agent.delete_project.side_effect = MachineUnreachable("Power PC", "gone")
        with self.assertRaises(leaving.Refused):
            self.remove()
        self.assertEqual(self.machine().state, "on")
        self.assertIsNone(self.state.machine("power-pc")["forgotten_at"])

    def forget(self) -> None:
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        leaving.forget(self.machine(), lambda _line: None, self.paths)

    def test_only_a_machine_that_is_not_answering_can_be_forgotten(self) -> None:
        with self.assertRaisesRegex(leaving.Refused, "answering or asleep"):
            leaving.forget(self.machine(), lambda _line: None, self.paths)

    def test_forgetting_never_contacts_the_machine_and_does_the_same_cleanup(self) -> None:
        self.state.place_app("mealie", "power-pc", None)
        records.put("backup", "client:power-pc", {"sources": {}}, self.paths)
        self.forget()
        self.assertEqual(self.calls, ["kopia-user:power-pc", "link-refresh"])
        self.agent.forget_home.assert_not_called()
        self.assertEqual(SecretStore(self.paths).list_names("machine:power-pc"), [])
        self.assertEqual(records.get("backup", "client:power-pc", self.paths), {})
        self.assertFalse((self.paths.projects / "mu3lab-link-power-pc").exists())

    def test_its_apps_become_lost_and_the_machine_disappears_from_every_list(self) -> None:
        from ctl.api import machine_view
        from ctl.engine import machine_layout

        self.state.place_app("mealie", "power-pc", None)
        self.forget()
        self.assertEqual(self.state.lost_apps(), {"mealie": "power-pc"})
        # The app list names where it ran and shows it as needing attention.
        every = {m.id: m for m in registry.all_machines(self.paths, include_forgotten=True)}
        placements = machine_view.Placements(every["home"], every, self.state.placements())
        lost = placements.machine_of("mealie")
        self.assertTrue(lost.forgotten)
        shown = display.projection({"state": "ready", "machine_state": "lost", "machine_name": lost.name})
        self.assertEqual(shown["display_state"], "needs_attention")
        self.assertIn("Restore it from a backup onto another machine", shown["reason"])
        # Not in lists, the switcher, placements, upkeep or the link.
        self.assertEqual(machine_view.summaries(registry.all_machines(self.paths), [], is_admin=True)[0].id, "home")
        with patch("ctl.engine.machine_layout.libraries.locations", return_value={}):
            layout = machine_layout.gather(self.paths)
        self.assertEqual([m.id for m in layout.machines], ["home"])
        self.assertNotIn("mealie", layout.installed)  # it runs nowhere until restored
        asked: list[str] = []
        self.assertEqual(upkeep.run_once(upkeep.Memory(), self.paths, client=lambda m: asked.append(m.id)), 0)
        self.assertEqual(asked, [])
        from ctl.manifest.catalog import cached

        self.assertEqual(list(link.apps_by_machine(self.paths, cached())), ["home"])

    def test_the_same_computer_can_join_again_afterwards(self) -> None:
        self.forget()
        self.state.add_machine("power-pc-2", "Power PC", registry.now(), node_id="n1")  # same Tailscale node

    def test_the_worker_runs_remove_and_forget_jobs_for_a_joined_machine(self) -> None:
        store = JobStore.runtime(self.paths)
        queued = join.queue(store, "remove", "power-pc", "owner", "Removing.")
        claimed = store.get(queued["id"])
        with (
            patch("ctl.machines.jobs.RuntimePaths", lambda: self.paths),
            patch("ctl.machines.jobs.registry.get", lambda machine_id: REAL_GET(machine_id, self.paths)),
            patch("ctl.machines.jobs.leaving.remove") as remove,
        ):
            jobs.execute_claimed(store, claimed, "worker", Path("."))
        remove.assert_called_once()
        self.assertEqual(store.get(queued["id"])["state"], "succeeded")
        again = join.queue(store, "forget", "power-pc", "owner", "Forgetting.")
        with (
            patch("ctl.machines.jobs.RuntimePaths", lambda: self.paths),
            patch("ctl.machines.jobs.registry.get", lambda machine_id: REAL_GET(machine_id, self.paths)),
            patch("ctl.machines.jobs.leaving.forget", side_effect=leaving.Refused("It answers.")),
        ):
            jobs.execute_claimed(store, store.get(again["id"]), "worker", Path("."))
        done = store.get(again["id"])
        self.assertEqual((done["state"], done["detail"]), ("failed", "It answers."))
        self.assertEqual(job_params(done)["machine"], "power-pc")


class LostLibraries(Fleet):
    """Forgetting sends a machine's media libraries home, flagged; a restore or a fresh start clears the flag."""

    def setUp(self) -> None:
        super().setUp()
        for target, value in (
            ("ctl.machines.leaving.remote.remove_machine_user", lambda *a, **k: None),
            ("ctl.machines.leaving.link.refresh_all", lambda *a, **k: None),
            ("ctl.machines.join._docker", lambda log, argv, context=None, **k: (0, "")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        libraries.save(
            {
                "media-movies": {
                    "machine": "power-pc",
                    "path": "/mnt/big/movies",
                    "marker": "m",
                    "old": [{"path": "/x", "machine": "power-pc"}, {"path": "/y", "machine": "home"}],
                },
                "media-shows": {"machine": "other", "path": "/mnt/shows"},
                "media-music": {},
            },
            self.paths,
        )

    def lost(self) -> dict:
        return libraries.locations(self.paths)

    def forget(self) -> None:
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        leaving.forget(self.machine(), _quiet, self.paths)

    def test_forgetting_points_the_library_at_homes_own_folder_and_flags_it(self) -> None:
        self.forget()
        places = self.lost()
        self.assertEqual(places["media-movies"], {"lost_from": "power-pc", "old": [{"path": "/y", "machine": "home"}]})
        self.assertEqual(places["media-shows"], {"machine": "other", "path": "/mnt/shows"})  # not on that machine
        self.assertEqual(libraries.record_machine(places["media-movies"], self.paths), "home")

    def test_the_overview_says_what_to_do(self) -> None:
        self.forget()
        with patch("ctl.drives.libraries.catalog", return_value=[self.library()]):
            shown = libraries.overview(self.paths)
        self.assertEqual(shown[0]["attention"], "Its machine was removed. Restore it from a backup.")
        self.assertEqual(shown[0]["path"], str(self.paths.media / "movies"))

    def library(self) -> libraries.Library:
        return libraries.Library("media-movies", "Movies", self.paths.media / "movies", ("jellyfin",))

    def snapshot(self, snapshot_id: str, time: str, machine: str, **changes: object) -> dict:
        return {
            "id": snapshot_id,
            "time": time,
            "machine_id": machine,
            "complete": True,
            "paths": ["/data/movies", "/data/shows"],
        } | changes

    def test_a_restore_takes_the_newest_complete_media_backup_made_on_that_machine(self) -> None:
        self.forget()
        listing = [
            self.snapshot("e" * 32, "2026-12-03T00:00:00Z", ""),  # home's own, newer
            self.snapshot("d" * 32, "2026-12-02T00:00:00Z", "power-pc", complete=False),
            self.snapshot("c" * 32, "2026-12-01T00:00:00Z", "power-pc"),
            self.snapshot("b" * 32, "2026-11-20T00:00:00Z", "power-pc"),
            self.snapshot("a" * 32, "2026-11-19T00:00:00Z", "power-pc", paths=["/data/shows"]),
        ]
        with (
            patch("ctl.backup.backups.snapshots", return_value=listing) as listed,
            patch("ctl.backup.backups.restore_folder") as restored,
        ):
            done = libraries.restore_lost("media-movies", _quiet, self.paths)
        listed.assert_called_once()
        self.assertEqual(listed.call_args.args[0], "media")
        restored.assert_called_once_with("c" * 32, "movies", self.paths.media / "movies", _quiet, self.paths)
        self.assertIn("2026-12-01", done)
        self.assertNotIn("lost_from", self.lost()["media-movies"])

    def test_a_failed_restore_keeps_the_flag(self) -> None:
        from ctl.backup import backups

        self.forget()
        with (
            patch("ctl.backup.backups.snapshots", return_value=[self.snapshot("c" * 32, "t", "power-pc")]),
            patch("ctl.backup.backups.restore_folder", side_effect=backups.BackupError("damaged")),
            self.assertRaises(libraries.LibraryError),
        ):
            libraries.restore_lost("media-movies", _quiet, self.paths)
        self.assertEqual(self.lost()["media-movies"]["lost_from"], "power-pc")

    def test_without_a_backup_it_says_so_and_starting_empty_clears_the_flag(self) -> None:
        self.forget()
        with (
            patch("ctl.backup.backups.snapshots", return_value=[self.snapshot("e" * 32, "t", "")]),
            self.assertRaisesRegex(libraries.LibraryError, "no backup of this library.*Start it empty"),
        ):
            libraries.restore_lost("media-movies", _quiet, self.paths)
        self.assertIn("lost_from", self.lost()["media-movies"])
        libraries.start_empty("media-movies", self.paths)
        self.assertEqual(self.lost()["media-movies"], {"old": [{"path": "/y", "machine": "home"}]})
        with self.assertRaises(libraries.LibraryError):
            libraries.start_empty("media-movies", self.paths)


class LostAppRemoval(Fleet):
    """A lost app can be forgotten: its records at home go and its backups stay."""

    def setUp(self) -> None:
        super().setUp()
        self.state.place_app("mealie", "power-pc", None)
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        self.state.forget_machine("power-pc", now=registry.now())
        self.state.set_installation("mealie", "running")
        self.project = self.paths.projects / "mealie"
        self.project.mkdir(parents=True)
        (self.project / ".env").write_text("A=1\n")

    def drop(self) -> None:
        service = MagicMock(id="mealie")
        service.name = "Mealie"
        with (
            patch("ctl.engine.routes.withdraw", return_value=(True, "")),
            patch("ctl.lifecycle.uninstall._remove_sign_in") as sign_in,
            patch("ctl.lifecycle.uninstall._drop_connector_records") as connectors,
            patch("ctl.backup.backups.wipe") as wiped,
        ):
            uninstall.drop_lost_app(service, MagicMock(), Path("."), _quiet, self.paths)
        sign_in.assert_called_once()
        connectors.assert_called_once_with("mealie", self.paths)
        wiped.assert_not_called()  # its backups are never touched

    def test_the_records_go_and_the_app_is_not_installed_or_lost_any_more(self) -> None:
        self.assertIn("mealie", self.state.lost_apps())
        self.drop()
        self.assertEqual(self.state.lost_apps(), {})
        self.assertIsNone(self.state.installation("mealie"))
        self.assertIsNone(self.state.placed_on("mealie"))
        self.assertFalse(self.project.exists())

    def test_the_job_removes_a_lost_app_and_refuses_one_that_is_not_lost(self) -> None:
        store = JobStore.runtime(self.paths)
        service = MagicMock(id="mealie")
        service.name = "Mealie"

        def run() -> dict:
            job = store.create(
                kind="lifecycle", service_id="mealie", action="remove_lost", actor="o", namespace="services.actions"
            )
            service_ops._remove_lost(store, self.state, store.get(job["id"]), service, MagicMock(), "o", Path("."))
            return store.get(job["id"])

        with (
            patch("ctl.engine.service_ops.drop_lost_app") as dropped,
            patch("ctl.engine.service_ops._sync_chat_assistants"),
            patch("ctl.engine.service_ops.rewire_consumers"),
            patch("ctl.engine.service_ops.setup_checks"),
        ):
            self.assertEqual(run()["state"], "succeeded")
            dropped.assert_called_once()
            self.state.unplace_app("mealie")
            self.assertEqual(run()["state"], "failed")
            dropped.assert_called_once()


class RestoreOnto(Fleet):
    """A lost app is restored onto a machine that is on, and the new placement is recorded."""

    def setUp(self) -> None:
        super().setUp()
        self.state.place_app("mealie", "power-pc", None)
        self.state.set_machine_state("power-pc", "offline", now=registry.now())
        leaving.forget_refusal(self.machine())
        with (
            patch("ctl.machines.leaving.remote.remove_machine_user"),
            patch("ctl.machines.join._docker", lambda *a, **k: (0, "")),
            patch("ctl.machines.leaving.link.refresh_all"),
        ):
            leaving.forget(self.machine(), lambda _line: None, self.paths)
        # A second machine to restore onto.
        now = registry.now()
        self.state.add_machine(
            "spare", "Spare", now, node_id="n2", tailnet_ip="100.64.0.8", agent_version=home_version()
        )
        self.state.set_machine_state("spare", "on", now=now)
        for target, value in (
            ("ctl.engine.machine_layout.libraries.locations", MagicMock(return_value={})),
            ("ctl.lifecycle.restore_onto.agent_client.sync_project", MagicMock()),
            ("ctl.lifecycle.restore_onto.link.refresh_all", MagicMock()),
            ("ctl.lifecycle.restore_onto.actions.docker_cmd", MagicMock(return_value=(0, ""))),
            ("ctl.lifecycle.restore_onto.compose_settings.settings", MagicMock(return_value=({}, []))),
        ):
            patcher = patch(target, value)
            self.mocks = getattr(self, "mocks", {}) | {target: patcher.start()}
            self.addCleanup(patcher.stop)
        from ctl.catalog.registry import load

        self.service = load().get("mealie")

    def test_only_a_lost_app_can_be_restored_onto_a_machine(self) -> None:
        self.assertTrue(restore_onto.is_lost("mealie", self.paths))
        self.assertFalse(restore_onto.is_lost("immich", self.paths))

    def test_the_choices_leave_out_the_forgotten_machine_and_say_why_one_is_not_allowed(self) -> None:
        self.state.set_machine_state("spare", "asleep", now=registry.now())
        found = {choice["id"]: choice for choice in restore_onto.choices("mealie", self.paths)}
        self.assertEqual(set(found), {"home", "spare"})
        self.assertTrue(found["home"]["allowed"])
        self.assertFalse(found["spare"]["allowed"])
        self.assertEqual(restore_onto.refusal("mealie", "spare", self.paths), "Spare is asleep. Wake it first.")

    def test_the_chosen_machine_gets_the_placement_and_the_app_is_linked_there(self) -> None:
        lost_on = restore_onto.place(self.service, "spare", Path("."), lambda _line: None, self.paths)
        self.assertEqual(lost_on, "power-pc")
        self.assertEqual(self.state.app_machine("mealie"), "spare")
        self.assertEqual(self.state.lost_apps(), {})
        self.mocks["ctl.lifecycle.restore_onto.agent_client.sync_project"].assert_called_once()
        self.mocks["ctl.lifecycle.restore_onto.link.refresh_all"].assert_called_once()

    def test_restoring_onto_home_clears_the_placement(self) -> None:
        restore_onto.place(self.service, "home", Path("."), lambda _line: None, self.paths)
        self.assertIsNone(self.state.placed_on("mealie"))
        self.assertEqual(self.state.lost_apps(), {})

    def test_a_refused_machine_changes_nothing(self) -> None:
        self.state.set_machine_state("spare", "asleep", now=registry.now())
        with self.assertRaises(RestoreFailed):
            restore_onto.place(self.service, "spare", Path("."), lambda _line: None, self.paths)
        self.assertEqual(self.state.lost_apps(), {"mealie": "power-pc"})

    def test_a_failed_preparation_puts_the_app_back_on_the_lost_machine(self) -> None:
        self.mocks["ctl.lifecycle.restore_onto.actions.docker_cmd"].return_value = (1, "no space")
        with self.assertRaisesRegex(RestoreFailed, "couldn't prepare"):
            restore_onto.place(self.service, "spare", Path("."), lambda _line: None, self.paths)
        self.assertEqual(self.state.lost_apps(), {"mealie": "power-pc"})

    def test_the_restore_job_places_first_restores_the_chosen_backup_and_goes_back_when_it_fails(self) -> None:
        from ctl.lifecycle import maintenance

        job = {"params_json": json.dumps({"snapshot_id": "abcd1234", "machine": "spare"})}

        def run(**restore_options) -> str:
            with (
                patch(
                    "ctl.lifecycle.maintenance.restore_onto.place",
                    lambda s, m, r, log: REAL_PLACE(s, m, r, log, self.paths),
                ),
                patch(
                    "ctl.lifecycle.maintenance.restore_onto.undo", lambda a, m, log: REAL_UNDO(a, m, log, self.paths)
                ),
                patch("ctl.lifecycle.maintenance.restore.restore", **restore_options) as restored,
            ):
                self.restored = restored
                return maintenance._restore(self.service, Path("."), job, _quiet, _quiet2, "j1", False)

        self.assertEqual(run(return_value="Restored."), "Restored.")
        self.assertEqual(self.restored.call_args.args[2], "abcd1234")
        self.assertEqual(self.state.app_machine("mealie"), "spare")  # the new placement is recorded
        self.state.place_app("mealie", "power-pc", None)  # lost again
        with self.assertRaises(RestoreFailed):
            run(side_effect=RestoreFailed("no"))
        self.assertEqual(self.state.lost_apps(), {"mealie": "power-pc"})


class Placeholders(unittest.TestCase):
    def test_every_required_setting_of_a_platform_project_gets_a_stand_in_for_stopping_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(__file__).resolve().parents[1]
            for source in ("platform/machine-link", "platform/tailnet-relay", "platform/backup-client"):
                folder = Path(tmp) / source.split("/")[-1]
                folder.mkdir()
                text = (root / source / "docker-compose.yml").read_text(encoding="utf-8")
                (folder / "docker-compose.yml").write_text(text)
                found = leaving._placeholders(folder)
                self.assertTrue(found)
                self.assertTrue(all(f"${{{name}:?" in text for name in found))
            self.assertEqual(leaving._placeholders(Path(tmp) / "missing"), {})


class AgentUpdate(unittest.TestCase):
    """The agent's side of ``update-agent``: only a release or commit, fetched first, installed in the background."""

    def setUp(self) -> None:
        from ctl.machines.agent import Agent

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.agent = Agent(RuntimePaths(Path(folder.name) / "mu3lab"))
        self.ran: list[list[str]] = []
        self.agent.launch = self.launch  # type: ignore[method-assign]
        self.agent.later = lambda work: work()
        self.found = 0

    def launch(self, argv: list[str]):
        self.ran.append(argv)
        return MagicMock(returncode=self.found if "rev-parse" in argv and "--verify" in argv else 0, stdout="abc\n")

    def test_something_that_is_not_a_version_is_refused_before_anything_runs(self) -> None:
        from ctl.machines.agent import BadRequest

        for ref in ("", "main; rm -rf /", "--upload-pack=x", "v1.2"):
            with self.assertRaises(BadRequest):
                self.agent.update(ref)
        self.assertEqual(self.ran, [])

    def test_a_release_is_fetched_checked_out_installed_and_the_agent_restarts(self) -> None:
        with patch("ctl.host.toolchain.sync_python", return_value=(0, "")), patch("ctl.machines.agent.time.sleep"):
            self.assertEqual(self.agent.update("v0.2.0"), {"ok": True})
        words = [" ".join(argv) for argv in self.ran]
        self.assertTrue(any("fetch --tags" in line for line in words))
        self.assertTrue(any("checkout --quiet --detach v0.2.0" in line for line in words))
        self.assertEqual(self.ran[-1], ["systemctl", "--user", "restart", "mu3lab-agent"])

    def test_a_version_this_machine_cannot_find_is_refused(self) -> None:
        from ctl.machines.agent import BadRequest

        self.found = 1
        with self.assertRaises(BadRequest):
            self.agent.update("v9.9.9")

    def test_failed_packages_put_the_running_version_back_and_do_not_restart(self) -> None:
        with patch("ctl.host.toolchain.sync_python", return_value=(1, "no network")):
            self.agent.update("v0.2.0")
        self.assertNotIn(["systemctl", "--user", "restart", "mu3lab-agent"], self.ran)
        self.assertEqual(self.ran[-1][-1], "abc")  # checked out the commit it ran before


if __name__ == "__main__":
    unittest.main()
