"""Old copies a move left go by themselves, only when old enough and only once a good backup exists."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ctl.drives import libraries
from ctl.host.runtime import RuntimePaths
from ctl.machines import jobs, moves, old_copies, registry
from ctl.store import db, records
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore

MOVED = datetime(2026, 12, 1, tzinfo=UTC)
LATER = MOVED + timedelta(days=15)


class OldCopies(unittest.TestCase):
    """Jellyfin moved from home to Power PC with the movies; its old copy is on home."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(db.database(self.paths))
        self.state.ensure_home_machine("Home", "home")
        self.state.add_machine("power-pc", "Power PC", registry.now())
        self.turn("on")
        self.movies = str(self.paths.media / "movies")
        self.move("jellyfin", library=True)
        (self.paths.state / libraries.LOCATIONS).write_text(
            json.dumps(
                {
                    "media-movies": {
                        "machine": "power-pc",
                        "old": [{"path": self.movies, "machine": "home", "moved_at": MOVED.isoformat()}],
                    }
                }
            )
        )
        self.checked(MOVED + timedelta(days=10))
        self.snapshots = {name: [self.snapshot()] for name in ("jellyfin", "media")}
        self.folders = ["movies", "shows"]
        for target, value in (
            ("snapshots", lambda source, paths: self.snapshots.get(source, [])),
            ("folders_in", lambda _id, _log, _paths: self.folders),
        ):
            patcher = patch.object(old_copies.backups, target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def turn(self, state: str) -> None:
        self.state.set_machine_state("power-pc", state, now=registry.now())

    def move(self, app: str, *, library: bool = False) -> None:
        paths = [{"kind": "folder", "place": str(self.paths.data / app), "bytes": 1}]
        if library:
            paths.append({"kind": "library", "library": "media-movies", "place": self.movies, "bytes": 9})
        old = {"machine": "home", "bytes": 10, "moved_at": MOVED.isoformat(), "paths": paths}
        self.state.place_app(app, "power-pc", old)

    def checked(self, when: datetime, ok: bool = True) -> None:
        records.put("backup", "repository", {"ok": ok, "structure_checked_at": when.isoformat()}, self.paths)

    def snapshot(self, day: int = 5, machine: str = "power-pc", complete: bool = True) -> dict:
        when = (MOVED + timedelta(days=day)).isoformat()
        return {"id": "s1", "time": when, "machine_id": machine, "complete": complete}

    def due(self, now: datetime = LATER) -> list[tuple[str, str]]:
        return [(item.kind, item.id) for item in old_copies.due(self.paths, lambda _line: None, now=now)]

    def test_it_goes_after_two_weeks_with_its_library_as_one(self):
        self.assertEqual(self.due(MOVED + timedelta(days=13)), [])
        self.assertEqual(self.due(), [("app", "jellyfin")])

    def test_the_backup_must_be_complete_checked_newer_than_the_move_and_from_the_new_place(self):
        for name, wrong in (
            ("incomplete", self.snapshot(complete=False)),
            ("before the move", self.snapshot(day=-1)),
            ("of the old copy", self.snapshot(machine="")),
            ("not checked yet", self.snapshot(day=11)),
        ):
            for source in ("jellyfin", "media"):
                with self.subTest(name, source=source):
                    self.snapshots[source] = [wrong]
                    self.assertEqual(self.due(), [])
                    self.snapshots[source] = [self.snapshot()]
        self.assertEqual(self.due(), [("app", "jellyfin")])
        self.checked(MOVED + timedelta(days=10), ok=False)
        self.assertEqual(self.due(), [])

    def test_the_media_backup_must_hold_that_library(self):
        self.folders = ["shows"]
        self.assertEqual(self.due(), [])

    def test_no_answer_from_the_backups_keeps_everything(self):
        with patch.object(old_copies.backups, "snapshots", side_effect=old_copies.backups.BackupError("locked")):
            self.assertEqual(self.due(), [])

    def test_a_machine_that_is_off_keeps_it(self):
        self.turn("asleep")
        self.assertEqual(self.due(), [])

    def test_an_app_that_came_back_or_is_never_backed_up_keeps_it(self):
        self.move("ollama")
        self.snapshots["ollama"] = [self.snapshot()]
        self.state.place_app("jellyfin", "home", self.state.old_copies()["jellyfin"])
        self.assertEqual([item for item in self.due() if item[0] == "app"], [])

    def test_a_library_moved_between_drives_goes_by_its_own_record(self):
        self.state.clear_old_copy("jellyfin")
        self.assertEqual(self.due(), [("library", "media-movies")])

    def test_a_garbled_date_never_makes_a_copy_old(self):
        self.state.place_app("jellyfin", "power-pc", {**self.state.old_copies()["jellyfin"], "moved_at": "soon"})
        self.assertEqual(self.due(), [])

    def test_data_on_home_also_needs_its_backup_on_another_machine(self):
        """Grocy came from Power PC to home, where the backups are as well."""
        old = {"machine": "power-pc", "moved_at": MOVED.isoformat(), "paths": []}
        old["paths"] = [{"kind": "folder", "place": str(self.paths.data / "grocy"), "bytes": 1}]
        self.state.place_app("grocy", "home", old)
        self.snapshots["grocy"] = [self.snapshot(machine="")]
        self.assertNotIn(("app", "grocy"), self.due())
        for newest, expected in ((4, False), (5, True)):  # the backup is from day 5
            stamp = (MOVED + timedelta(days=newest)).isoformat()
            copied = {"machine": "power-pc", "copied_at": stamp, "newest": stamp, "ok": True}
            records.put("backup", "second-copy", copied, self.paths)
            self.assertEqual(("app", "grocy") in self.due(), expected)

    def test_the_job_deletes_what_is_due_and_says_what_failed(self):
        self.move("radarr")
        self.snapshots["radarr"] = [self.snapshot()]
        store = JobStore(db.database(self.paths))
        with patch.object(old_copies, "aged", side_effect=lambda paths, now=None: AGED(paths, now=LATER)):
            old_copies.queue(store, self.paths, lambda _line: None)
            job = store.claim("worker")
            self.assertEqual((job["action"], jobs.resources(job)), ("clear-old-copies", ("platform",)))
            with (
                patch.object(old_copies, "RuntimePaths", return_value=self.paths),
                patch.object(moves, "delete_old_copy", side_effect=["Done.", moves.MoveFailed("it is busy")]) as delete,
            ):
                jobs.execute_claimed(store, job, "worker", Path("."))
        self.assertEqual([call.args[0] for call in delete.call_args_list], ["jellyfin", "radarr"])
        finished = store.get(job["id"])
        self.assertEqual((finished["state"], finished["detail"]), ("failed", "Cleared 1, but not radarr: it is busy"))

    def test_nothing_due_queues_no_job(self):
        store = JobStore(db.database(self.paths))
        self.snapshots.clear()
        old_copies.queue(store, self.paths, lambda _line: None)
        self.assertEqual(store.active_jobs(), [])


AGED = old_copies.aged

if __name__ == "__main__":
    unittest.main()
