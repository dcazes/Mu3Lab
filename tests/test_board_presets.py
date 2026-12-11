"""Ready-made boards fill themselves from installed apps until changed, and stay away once removed."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.home import home_board
from ctl.host.runtime import RuntimePaths
from ctl.store import records

GET, PUT, DELETE = records.get, records.put, records.delete


def _offered(category: str, app: str, *names: str) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(app=SimpleNamespace(id=app, manifest=SimpleNamespace(category=category)), kind=name)
        for name in names
    ]


class PresetTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        # Own kinds stand in for app widgets, so the board checker knows them.
        self.offered = _offered("media", "films", "clock", "weather", "rss") + _offered("finance", "money", "convert")
        patches = [
            patch("ctl.home.home_board.records.get", lambda scope, name, paths=None: GET(scope, name, self.paths)),
            patch(
                "ctl.home.home_board.records.put",
                lambda scope, name, value, paths=None: PUT(scope, name, value, self.paths),
            ),
            patch(
                "ctl.home.home_board.records.delete", lambda scope, name, paths=None: DELETE(scope, name, self.paths)
            ),
            patch("ctl.home.home_board._home_id", return_value="home"),
            patch("ctl.home.home_board.app_widgets.offered", lambda **_kw: self.offered),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def names(self, is_admin: bool = False) -> list[str]:
        return [tab["name"] for tab in home_board.load("u", is_admin=is_admin).tabs]

    def test_ready_made_boards_appear_once_they_have_widgets(self) -> None:
        self.assertEqual(self.names(), ["Home", "Media", "Money", "Automations"])
        media = home_board.load("u", is_admin=False, tab="preset-media")
        # Two widgets per app at most, so a board stays easy to read.
        self.assertEqual([w["kind"] for w in media.widgets], ["clock", "weather"])
        self.assertFalse(media.customized)
        self.assertEqual(
            [w["kind"] for w in home_board.load("u", is_admin=False, tab="preset-money").widgets], ["stocks", "convert"]
        )
        self.offered = []
        self.assertEqual(self.names(), ["Home", "Automations"])

    def test_a_ready_made_board_fills_itself_until_changed(self) -> None:
        home_board.show("u", "preset-media")
        self.offered += _offered("media", "music", "bookmarks")
        self.assertIn(
            "bookmarks", [w["kind"] for w in home_board.load("u", is_admin=False, tab="preset-media").widgets]
        )
        home_board.save("u", [{"id": "a", "kind": "clock"}], is_admin=False, tab="preset-media")
        self.offered += _offered("media", "books", "movers")
        changed = home_board.load("u", is_admin=False, tab="preset-media")
        self.assertEqual([w["kind"] for w in changed.widgets], ["clock"])
        self.assertTrue(changed.customized)
        home_board.reset("u", "preset-media")
        self.assertIn("movers", [w["kind"] for w in home_board.load("u", is_admin=False, tab="preset-media").widgets])

    def test_a_removed_ready_made_board_stays_away_until_added_back(self) -> None:
        tabs, addable = home_board.save_tabs(
            "u", [{"id": "home", "name": "Home"}, {"id": "preset-money", "name": "Bills"}]
        )
        self.assertEqual([tab["name"] for tab in tabs], ["Home", "Bills"])
        self.assertEqual([item["id"] for item in addable], ["media", "automations"])
        self.assertEqual(self.names(), ["Home", "Bills"])
        tabs, addable = home_board.save_tabs(
            "u", [{"id": "home", "name": "Home"}, {"id": "", "name": "Media", "preset": "media"}]
        )
        self.assertEqual([tab["preset"] for tab in tabs], ["", "media"])
        self.assertEqual([item["id"] for item in addable], ["money", "automations"])

    def test_the_system_board_is_for_administrators(self) -> None:
        self.offered += _offered("system", "keys", "clock")
        self.assertNotIn("System", self.names())
        self.assertIn("System", self.names(is_admin=True))

    def test_someone_who_kept_only_an_admin_board_still_has_a_board(self) -> None:
        self.offered += _offered("system", "keys", "clock")
        home_board.save_tabs("u", [{"id": "preset-system", "name": "System"}], is_admin=True)
        self.assertEqual(self.names(is_admin=False)[0], "Home")

    def test_the_household_board_keeps_its_name(self) -> None:
        home_board.save("admin", [{"id": "a", "kind": "clock"}], is_admin=True)
        home_board.save_tabs("admin", [{"id": "home", "name": "Our home"}], is_admin=True)
        home_board.share_household("admin")
        self.assertEqual(self.names()[0], "Our home")


class WidgetLookTests(unittest.TestCase):
    def test_a_widget_keeps_a_known_tint_and_style_only(self) -> None:
        board = home_board.clean(
            [
                {"id": "a", "kind": "clock", "tint": "teal", "style": "plain"},
                {"id": "b", "kind": "clock", "tint": "chartreuse", "style": "glowing"},
            ],
            is_admin=False,
        )
        self.assertEqual([(item["tint"], item["style"]) for item in board], [("teal", "plain"), ("", "")])

    def test_app_icons_have_three_styles(self) -> None:
        from ctl.home import appearance

        self.assertEqual(appearance.checked({"icons": "mono"})["icons"], "mono")
        self.assertEqual(appearance.checked({"icons": "neon"})["icons"], "tiles")

    def test_cards_and_see_through_on_any_theme(self) -> None:
        from ctl.home import appearance

        chosen = appearance.checked({"cards": "frosted", "see_through": 35})
        self.assertEqual((chosen["cards"], chosen["see_through"]), ("frosted", 35))
        odd = appearance.checked({"cards": "glass", "see_through": 400})
        self.assertEqual((odd["cards"], odd["see_through"]), ("theme", 60))
        self.assertEqual(appearance.checked({"see_through": "lots"})["see_through"], 0)


if __name__ == "__main__":
    unittest.main()
