"""R12: rollback returns the exact previous deployment. R15: backup status is per app and truthful.

Updates and restores that use these copies are tested in test_maintenance.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ctl.backup import backups
from ctl.catalog.app_settings import AppSettings
from ctl.catalog.registry import load
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import deployments
from ctl.store import records


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = RuntimePaths(Path(self.temp.name))
        self.paths.state.mkdir(parents=True)
        self.service = load().get("mealie")
        self.project = self.paths.projects / "mealie"
        (self.project / "config").mkdir(parents=True)
        (self.project / "docker-compose.yml").write_text("old compose\n", encoding="utf-8")
        (self.project / "config" / "app.ini").write_text("old=1\n", encoding="utf-8")
        self.settings = AppSettings("mealie", self.paths)
        self.settings.set_config({"currency": "EUR"})
        self.settings.set_generated({"DB_PASSWORD": "secret"})

    def capture(self) -> str:
        return deployments.capture(self.service, "b1", release_id="r1", storage=["mealie"], paths=self.paths)

    def test_restore_returns_every_file_and_setting_and_removes_added_ones(self):
        self.capture()
        (self.project / "docker-compose.yml").write_text("new compose\n", encoding="utf-8")
        (self.project / "docker-compose.nvidia.yml").write_text("added\n", encoding="utf-8")
        self.settings.set_config({"currency": "USD", "added": "x"})
        self.settings.replace_generated({"DB_PASSWORD": "rotated"})
        deployments.restore(self.service, "b1", self.paths)
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "old compose\n")
        self.assertEqual((self.project / "config" / "app.ini").read_text(), "old=1\n")
        self.assertFalse((self.project / "docker-compose.nvidia.yml").exists())
        self.assertEqual(self.settings.config(), {"currency": "EUR"})
        self.assertEqual(self.settings.generated(), {"DB_PASSWORD": "secret"})

    def test_restore_gives_each_file_its_permissions_back(self):
        # Another container's user reads some project files (the voice agent's people.json).
        shared = self.project / "voice-tools" / "people.json"
        shared.parent.mkdir()
        shared.write_text("{}", encoding="utf-8")
        shared.chmod(0o644)
        (self.project / "docker-compose.yml").chmod(0o600)
        self.capture()
        shared.chmod(0o600)
        deployments.restore(self.service, "b1", self.paths)
        self.assertEqual(shared.stat().st_mode & 0o777, 0o644)
        self.assertEqual((self.project / "docker-compose.yml").stat().st_mode & 0o777, 0o600)

    def test_a_damaged_bundle_is_refused_before_anything_changes(self):
        self.capture()
        bundle = self.paths.state / "deployments" / "mealie" / "b1" / "files" / "docker-compose.yml"
        bundle.write_text("tampered\n", encoding="utf-8")
        (self.project / "docker-compose.yml").write_text("new compose\n", encoding="utf-8")
        with self.assertRaisesRegex(deployments.BundleError, "damaged"):
            deployments.restore(self.service, "b1", self.paths)
        self.assertEqual((self.project / "docker-compose.yml").read_text(), "new compose\n")

    def test_bundles_are_private_and_kept_per_release(self):
        self.capture()
        deployments.capture(self.service, "b2", release_id="r1", storage=["mealie"], paths=self.paths)
        deployments.capture(self.service, "b3", release_id="r2", storage=["mealie"], paths=self.paths)
        base = self.paths.state / "deployments" / "mealie"
        # Private at every level, the shared parent included (review B-L3).
        for folder in (base.parent, base, base / "b1"):
            self.assertEqual(folder.stat().st_mode & 0o077, 0, folder)
        self.assertEqual(deployments.latest_for_release("mealie", "r1", self.paths), "b2")
        removed = deployments.prune("mealie", keep={"b1"}, paths=self.paths)
        self.assertEqual(removed, [])
        self.assertEqual(sorted(deployments.prune("mealie", keep=set(), paths=self.paths)), ["b1"])


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = RuntimePaths(Path(self.temp.name))
        self.paths.state.mkdir(parents=True)

    def saved(self, service_id: str, days_ago: float = 0) -> str:
        when = (datetime.now(UTC) - timedelta(days=days_ago)).isoformat(timespec="seconds")
        records.put("backup-apps", service_id, {"snapshot_id": "s" * 64, "completed_at": when}, self.paths)
        return when

    def checked(self, *, data: bool = False, ok: bool = True) -> None:
        now = (datetime.now(UTC) + timedelta(seconds=1)).isoformat(timespec="seconds")
        value = {"ok": ok, "structure_checked_at": now, **({"data_checked_at": now} if data else {})}
        records.put("backup", "repository", value, self.paths)

    def test_each_app_reports_only_its_own_evidence(self):
        self.saved("mealie")
        self.checked()
        self.assertEqual(backups.protection("mealie", self.paths)["state"], "checked")
        self.assertEqual(backups.protection("paperless", self.paths)["state"], "missing")

    def test_a_backup_saved_after_the_last_check_is_unchecked(self):
        self.checked()
        records.put(
            "backup-apps",
            "mealie",
            {"snapshot_id": "s" * 64, "completed_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
            self.paths,
        )
        self.assertEqual(backups.protection("mealie", self.paths)["state"], "unchecked")

    def test_old_backups_become_stale_and_data_checks_are_reported(self):
        self.saved("mealie", days_ago=backups.STALE_DAYS + 1)
        self.checked(data=True)
        result = backups.protection("mealie", self.paths)
        self.assertEqual((result["state"], result["verification"]), ("stale", "data"))
        self.assertFalse(result["off_device"])

    def test_a_failed_check_is_not_verification(self):
        self.saved("mealie")
        self.checked(ok=False)
        self.assertEqual(backups.protection("mealie", self.paths)["verification"], "none")

    def test_a_restore_that_worked_is_remembered(self):
        self.saved("mealie")
        backups.record_restore_tested("mealie", self.paths)
        self.assertTrue(backups.protection("mealie", self.paths)["restore_tested_at"])

    def test_an_existing_repository_is_never_given_a_new_password(self):
        (self.paths.backups / "kopia").mkdir(parents=True)
        (self.paths.backups / "kopia" / backups.REPOSITORY_MARKER).write_text("kopia", encoding="utf-8")
        with self.assertRaisesRegex(backups.BackupError, "password for it is missing"):
            backups.repository_password(self.paths)


if __name__ == "__main__":
    unittest.main()
