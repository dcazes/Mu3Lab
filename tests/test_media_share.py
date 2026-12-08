"""Media libraries on another machine, in Nextcloud on home: the machine's share, and Nextcloud's SFTP folders."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.drives import libraries, storage
from ctl.machines import media_share
from ctl.store.secrets import SecretStore
from tests.test_remote_backups import RemoteCase

SHOWS = libraries.Library("media-shows", "Shows", Path("/srv/mu3lab/media/shows"), ("jellyfin", "sonarr"))


class ShareCase(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        libraries.save({"media-shows": {"machine": "power-pc"}}, self.paths)
        for target, name, value in (
            (libraries, "catalog", [SHOWS]),
            (media_share, "_hash", "$6$salt$hash"),
            (media_share, "_running", False),
        ):
            started = patch.object(target, name, return_value=value)
            started.start()
            self.addCleanup(started.stop)


class ShareTests(ShareCase):
    def test_a_machine_holding_libraries_runs_its_share_with_the_hash_only(self) -> None:
        sent: dict = {}
        with (
            patch.object(media_share.agent_client, "sync_folder"),
            patch.object(
                media_share.actions, "compose_up", lambda folder, _log, **options: sent.update(options) or (0, "")
            ),
        ):
            self.assertEqual(media_share.deploy(self.machine(), lambda _line: None, self.paths), "up")
        folder = self.paths.projects / "media-share-power-pc"
        self.assertIn("/srv/mu3lab/media/shows:/home/mu3lab/shows", (folder / media_share.OVERRIDE).read_text())
        secret = SecretStore(self.paths).get("machine:power-pc", "media_share_password")
        self.assertEqual(sent["env"]["MU3LAB_SHARE_USER"], "mu3lab:$6$salt$hash:e:33:33")
        self.assertNotIn(secret, str(sent) + (folder / media_share.OVERRIDE).read_text())
        self.assertEqual(sent["env"]["MU3LAB_TAILNET_IP"], "100.64.0.7")

    def test_a_machine_without_libraries_has_none(self) -> None:
        libraries.save({}, self.paths)
        self.assertEqual(media_share.deploy(self.machine(), lambda _line: None, self.paths), "unchanged")


class NextcloudTests(ShareCase):
    def test_a_library_on_another_machine_is_an_sftp_folder_and_its_view_is_read_only(self) -> None:
        people = [{"username": "dak", "role": "admin", "active": True}]
        with patch("ctl.drives.storage._nextcloud", lambda: SimpleNamespace(id="nextcloud")):
            spec = [entry for entry in storage.nextcloud_spec(people, self.paths) if entry["title"] == "Shows"]
        self.assertEqual([entry["dir"] for entry in spec][:1], ["sftp://100.64.0.7:7736/shows"])
        for entry in spec:
            self.assertEqual(entry["sftp"]["root"], "/shows")
            self.assertEqual(entry["sftp"]["readonly"], entry["dir"].endswith("#ro"))
            self.assertEqual(entry["sftp"]["password"], media_share.password("power-pc", self.paths))
