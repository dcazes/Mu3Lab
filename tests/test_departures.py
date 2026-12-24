"""Leaving for good: an export holds each app's part and Mu3Lab's own settings, deleting removes
them, and bringing someone back puts each app's part back once their account there exists."""

from __future__ import annotations

import ast
import io
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from ctl.engine.hooks import AppHooks, NotYet
from ctl.host.runtime import RuntimePaths
from ctl.household import departures, people
from ctl.store import records


class Photos(AppHooks):
    person_data = "Photos and videos"

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.restored: list[tuple[str, str]] = []
        self.ready = False

    def export_person(self, ctx, person, folder: Path) -> str:
        folder.mkdir(parents=True)
        (folder / "beach.jpg").write_bytes(b"jpeg")
        return "1 photo."

    def delete_person(self, ctx, person) -> str:
        self.deleted.append(person["email"])
        return "Deleted."

    def restore_person(self, ctx, person, folder: Path) -> str:
        if not self.ready:
            raise NotYet("not opened yet")
        self.restored.append((person["uid"], (folder / "beach.jpg").read_text()))
        return "1 photo is back."


class Broken(AppHooks):
    person_data = "Notes"

    def export_person(self, ctx, person, folder: Path) -> str:
        raise RuntimeError("Notes is stopped.")


def _app(app_id: str) -> SimpleNamespace:
    return SimpleNamespace(id=app_id, manifest=SimpleNamespace(name=app_id.title()))


class DepartureTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.photos = Photos()
        self.apps: list[tuple[SimpleNamespace, AppHooks]] = [(_app("photos"), self.photos)]
        self.someone: dict[str, Any] = {
            "uid": "old-uid",
            "username": "sam",
            "name": "Sam",
            "email": "sam@example.com",
            "role": "member",
            "active": False,
        }
        self.back = {**self.someone, "uid": "new-uid"}
        records.put(departures.SCOPE, departures.PENDING, {})
        records.put(departures.SCOPE, departures.DELETING, {})
        for patcher in (
            patch.object(departures, "_apps", lambda paths: self.apps),
            patch.object(departures, "_context", lambda app, log, paths: None),
            patch.object(departures.backup_location, "drive", lambda paths: None),
            patch.object(departures.people, "delete_person", lambda username: None),
            patch.object(departures.people, "add_person", lambda *args: {"person": self.back, "link": "invite"}),
            patch.object(departures.alerts, "tell", lambda *args, **kwargs: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.person = patch.object(departures, "_person", lambda username: self.someone)
        self.person.start()
        self.addCleanup(self.person.stop)

    def test_export_delete_and_bring_back(self) -> None:
        records.put("appearance", "old-uid", {"theme": "ocean"})
        export_id, said = departures.export("sam", print, self.paths)
        self.assertEqual(said, "Everything of Sam's is exported.")
        folder = departures.place(self.paths) / export_id
        manifest = json.loads((folder / departures.MANIFEST).read_text())
        self.assertEqual(manifest["person"]["email"], "sam@example.com")
        self.assertEqual(departures.exports(self.paths)[0]["state"], "complete")
        self.assertTrue((folder / "photos" / "beach.jpg").is_file())

        departures.delete("sam", export_id, print, self.paths)
        self.assertEqual(self.photos.deleted, ["sam@example.com"])
        self.assertEqual(records.get("appearance", "old-uid"), {})

        departures.bring_back(export_id, "https://sign-in", self.paths)
        # Mu3Lab's own settings come back at once, under their new id.
        self.assertEqual(records.get("appearance", "new-uid"), {"theme": "ocean"})
        self.someone = self.back
        departures.upkeep(print, self.paths)
        self.assertEqual(self.photos.restored, [])  # they haven't opened the app yet
        self.photos.ready = True
        departures.upkeep(print, self.paths)
        self.assertEqual(self.photos.restored, [("new-uid", "jpeg")])
        self.assertEqual(records.get(departures.SCOPE, departures.PENDING), {})

    def test_a_part_that_failed_marks_the_export_partial(self) -> None:
        self.apps.append((_app("notes"), Broken()))
        export_id, said = departures.export("sam", print, self.paths)
        self.assertEqual(said, "Sam's export is missing Notes.")
        listed = departures.exports(self.paths)[0]
        self.assertEqual((listed["id"], listed["state"]), (export_id, "partial"))

    def test_an_app_on_a_machine_that_is_off_is_deleted_once_it_is_back(self) -> None:
        export_id, _said = departures.export("sam", print, self.paths)
        with patch.object(departures, "_away", lambda app, paths: True):
            said = departures.delete("sam", export_id, print, self.paths)
        self.assertEqual(said, "Sam is deleted; what they kept in Photos goes once that machine is back on.")
        self.assertEqual(self.photos.deleted, [])
        with patch.object(departures, "_away", lambda app, paths: True):
            departures.finish_deleting(print, self.paths)
        self.assertEqual(self.photos.deleted, [])  # still off
        with patch.object(departures, "_away", lambda app, paths: False):
            departures.finish_deleting(print, self.paths)
        self.assertEqual(self.photos.deleted, ["sam@example.com"])
        self.assertEqual(records.get(departures.SCOPE, departures.DELETING), {})

    def test_bringing_someone_back_cancels_a_delete_still_waiting(self) -> None:
        export_id, _said = departures.export("sam", print, self.paths)
        with patch.object(departures, "_away", lambda app, paths: True):
            departures.delete("sam", export_id, print, self.paths)
        departures.bring_back(export_id, "https://sign-in", self.paths)
        self.assertEqual(records.get(departures.SCOPE, departures.DELETING), {})

    def test_an_export_downloads_as_one_zip(self) -> None:
        export_id, _said = departures.export("sam", print, self.paths)
        name, pieces = departures.zipped(export_id, self.paths)
        self.assertEqual(name, f"{export_id}.zip")
        with zipfile.ZipFile(io.BytesIO(b"".join(pieces))) as archive:
            self.assertEqual(archive.read(f"{export_id}/photos/beach.jpg"), b"jpeg")
            self.assertIn(f"{export_id}/export.json", archive.namelist())

    def test_an_export_id_is_never_a_path(self) -> None:
        with self.assertRaises(departures.DepartureError):
            departures.remove_export("../../etc", self.paths)


class RommArchiveTests(unittest.TestCase):
    def test_nothing_in_an_archive_lands_outside_the_persons_folder(self):
        # The script runs inside RomM and imports it, so only this function is taken from it.
        script = Path(__file__).resolve().parents[1] / "apps/romm/scripts/person-data.py"
        tree = ast.parse(script.read_text(encoding="utf-8"))
        tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "landing"]
        found: dict = {"os": os}
        exec(compile(tree, str(script), "exec"), found)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "users" / "ab"
            root.mkdir(parents=True)
            (root / "out").symlink_to(folder)
            self.assertEqual(found["landing"](str(root), "files/saves/a.sav"), str(root / "saves/a.sav"))
            for name in ("files//etc/passwd", "files/../../x", "files/", "meta.json", "files/out/x"):
                self.assertIsNone(found["landing"](str(root), name), name)


class EmailTests(unittest.TestCase):
    def test_addresses_are_recognised_and_a_hostile_one_is_refused_at_once(self):
        for email in ("alex@example.com", "a.b+c@mail.example.co.uk", "mu3lab@x.invalid"):
            self.assertTrue(people.valid_email(email), email)
        for email in ("alex", "alex@example", "a@b@c.d", "a b@c.d", "a@b..c", "a@b.c."):
            self.assertFalse(people.valid_email(email), email)
        started = time.monotonic()
        self.assertFalse(people.valid_email("a@" + "a." * 50_000 + "@"))
        self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
