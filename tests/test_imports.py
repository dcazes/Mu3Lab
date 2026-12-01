"""Move in: an export from the person's own files goes into their own apps, and nothing else."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl import imports
from ctl.engine.compose import ScriptResult
from ctl.engine.hooks import load_app_hooks
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import cached

PERSON = {"uid": "laura-uid", "username": "laura", "email": "laura@example.test", "name": "Laura"}


class FakeSession:
    username = "laura"

    def __init__(self, *_args):
        pass

    def browse(self, folder):
        return {
            "Takeout": [{"name": "takeout-001.zip", "kind": "file"}, {"name": "notes.txt", "kind": "file"}],
        }.get(folder, [])


class FakeStore:
    def __init__(self):
        self.created = []
        self.jobs = []

    def create(self, **kwargs):
        self.created.append(kwargs)
        return {"id": "j1", "state": "queued"}

    def jobs_for_service(self, service_id, limit=30):
        return self.jobs


class StartTests(unittest.TestCase):
    def setUp(self):
        stack = [
            patch("ctl.imports._installed", return_value=True),
            patch("ctl.imports.nextcloud_shares.Session", FakeSession),
        ]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_an_export_in_the_persons_files_is_queued_for_them(self):
        store = FakeStore()
        imports.start(store, PERSON, "immich", "google-photos", ["Takeout/takeout-001.zip"])
        (created,) = store.created
        self.assertEqual(created["service_id"], imports.SERVICE_ID)
        self.assertEqual(created["actor_subject"], "laura-uid")
        self.assertEqual(json.loads(created["params"]["files"]), ["Takeout/takeout-001.zip"])
        self.assertEqual(created["params"]["files_user"], "laura")

    def test_only_zip_files_that_are_there_and_inside_their_files(self):
        for files, message in (
            (["Takeout/notes.txt"], "not a .zip"),
            (["Takeout/missing.zip"], "not in your Nextcloud"),
            (["../other/x.zip"], "not a path inside your files"),
        ):
            with self.subTest(files=files), self.assertRaisesRegex(imports.ImportFailed, message):
                imports.start(FakeStore(), PERSON, "immich", "google-photos", files)

    def test_an_app_without_that_importer_is_refused(self):
        with self.assertRaisesRegex(imports.ImportFailed, "can't import"):
            imports.start(FakeStore(), PERSON, "immich", "files", ["Takeout/takeout-001.zip"])

    def test_people_see_only_their_own_imports(self):
        store = FakeStore()
        mine = {"uid": "laura-uid", "app": "immich", "import": "google-photos", "files": "[]"}
        theirs = {**mine, "uid": "owner-uid"}
        store.jobs = [
            {"id": "1", "state": "succeeded", "params_json": json.dumps(mine)},
            {"id": "2", "state": "running", "params_json": json.dumps(theirs)},
        ]
        self.assertEqual([item["id"] for item in imports.recent(store, "laura-uid")], ["1"])


class Compose:
    """Records the database scripts the Immich importer runs."""

    def __init__(self):
        self.calls = []

    def run_script(self, service, interpreter, script, log, *, args=(), timeout=300):
        self.calls.append(list(args))
        if args[0] == "create":
            return ScriptResult(ok=True, outputs={"api_key": "SECRETKEY123"})
        return ScriptResult(ok=True, outputs={"removed": "yes"})


class ImmichImportTests(unittest.TestCase):
    def ctx(self, logged):
        return SimpleNamespace(app=cached().get("immich"), compose=Compose(), log=logged.append)

    def test_the_key_is_made_for_the_import_never_logged_and_always_removed(self):
        logged: list[str] = []
        ctx = self.ctx(logged)
        hooks = load_app_hooks(cached().get("immich"))

        def tool(argv, log, *, timeout, env):
            log("connecting with key SECRETKEY123")
            log("Uploaded: 1234")
            self.assertEqual(env["MU3LAB_IMPORT_FOLDER"], "/files/laura")
            self.assertEqual(argv[-1], "/takeout/Takeout/takeout-001.zip")
            return 0, ""

        with patch("ctl.host.actions.docker_cmd_stream", side_effect=tool):
            done = hooks.run_import(ctx, "google-photos", Path("/files/laura"), ["Takeout/takeout-001.zip"], PERSON)
        self.assertEqual([call[0] for call in ctx.compose.calls], ["create", "remove"])
        self.assertIn("1234 photos and videos", done)
        self.assertFalse(any("SECRETKEY123" in line for line in logged))

    def test_a_failed_import_still_removes_the_key(self):
        logged: list[str] = []
        ctx = self.ctx(logged)
        hooks = load_app_hooks(cached().get("immich"))
        with (
            patch("ctl.host.actions.docker_cmd_stream", return_value=(1, "")),
            self.assertRaisesRegex(RuntimeError, "stopped"),
        ):
            hooks.run_import(ctx, "google-photos", Path("/files/laura"), ["a.zip"], PERSON)
        self.assertEqual([call[0] for call in ctx.compose.calls], ["create", "remove"])


class NextcloudFolderTests(unittest.TestCase):
    def test_a_persons_files_follow_nextclouds_library_to_another_drive(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = RuntimePaths(Path(folder))
            (paths.projects / "nextcloud").mkdir(parents=True)
            (paths.projects / "nextcloud" / "docker-compose.yml").write_text("services: {}\n")
            app = cached().get("nextcloud")
            hooks = load_app_hooks(app)
            self.assertEqual(
                hooks.person_folder(app, "laura", paths), paths.data / "nextcloud" / "html" / "data" / "laura" / "files"
            )
            moved = {"nextcloud-files": {"path": "/mnt/big/mu3lab-libraries/nextcloud-files", "marker": "m"}}
            with patch("ctl.drives.libraries.locations", return_value=moved):
                self.assertEqual(
                    hooks.person_folder(app, "laura", paths),
                    Path("/mnt/big/mu3lab-libraries/nextcloud-files/laura/files"),
                )
