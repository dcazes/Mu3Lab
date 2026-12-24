"""Leaving a media library out of the backups: a choice, for libraries on home and on another machine."""

from __future__ import annotations

import json
from unittest.mock import patch

from ctl.backup import backup_service, media_choice, remote
from ctl.drives import libraries
from tests.test_remote_backups import RemoteCase


class MediaChoiceTests(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        for app in ("jellyfin", "audiobookshelf"):
            (self.paths.projects / app).mkdir()
            (self.paths.projects / app / "docker-compose.yml").write_text("services: {}\n")
        for name in ("movies", "audiobooks"):
            (self.paths.media / name).mkdir(parents=True)
        patcher = patch.object(libraries, "sizes", return_value={"media-movies": 6})
        patcher.start()
        self.addCleanup(patcher.stop)

    def on_home(self) -> list[str]:
        found = backup_service.sources(self.paths.root, self.paths).get("media", [])
        return [name for name, _path in found]

    def on_power_pc(self) -> dict:
        with patch.object(remote, "_listing", return_value=set()):
            return remote._sources(self.machine(), self.paths.root, self.paths, lambda _line: None)

    def test_everything_is_backed_up_until_someone_leaves_it_out(self) -> None:
        self.assertEqual(self.on_home(), ["audiobooks", "movies"])
        media_choice.choose("movies", False, self.paths)
        self.assertEqual(self.on_home(), ["audiobooks"])
        rows = {row["name"]: row for row in media_choice.listed(self.paths)}
        self.assertEqual((rows["movies"]["backed_up"], rows["movies"]["bytes"]), (False, 6))
        self.assertTrue(rows["audiobooks"]["backed_up"])
        media_choice.choose("movies", True, self.paths)
        self.assertEqual(self.on_home(), ["audiobooks", "movies"])

    def test_it_holds_on_another_machine_too(self) -> None:
        (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({"media-movies": {"machine": "power-pc"}}))
        self.assertEqual([name for name, _path in self.on_power_pc()["media"]], ["movies"])
        media_choice.choose("movies", False, self.paths)
        self.assertNotIn("media", self.on_power_pc())

    def test_only_a_library_an_app_has_can_be_chosen(self) -> None:
        with self.assertRaises(LookupError):
            media_choice.choose("../state", False, self.paths)
