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


def _offered(category: str, app: str, *names: str, pages: tuple[str, ...] | None = None) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            app=SimpleNamespace(id=app, manifest=SimpleNamespace(category=category)),
            spec=SimpleNamespace(pages=pages),
            kind=name,
            admin_only=False,
        )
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
            patch("ctl.home.home_board._thermostat", return_value=[]),
            patch("ctl.home.home_board._computers", lambda: self.computers),
        ]
        self.computers: tuple[list[str], dict[str, str]] = (["home"], {})
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def names(self, is_admin: bool = False) -> list[str]:
        return [tab["name"] for tab in home_board.load("u", is_admin=is_admin).tabs]

    def kinds(self, tab: str = "", is_admin: bool = False) -> list[str]:
        return [widget["kind"] for widget in home_board.load("u", is_admin=is_admin, tab=tab).widgets]

    def test_ready_made_boards_appear_once_they_have_widgets(self) -> None:
        self.assertEqual(self.names(), ["Today", "Household", "Media"])
        # Two widgets per app at most, so a board stays easy to read.
        self.assertEqual(self.kinds("preset-media"), ["clock", "weather"])
        self.assertFalse(home_board.load("u", is_admin=False, tab="preset-media").customized)
        self.assertEqual(self.kinds("preset-household"), ["convert"])
        self.assertEqual(self.kinds(), ["weather", "calendar", "ask", "apps"])
        self.offered = []
        self.assertEqual(self.names(), ["Today"])

    def test_a_widget_can_say_which_pages_it_is_on(self) -> None:
        self.offered = _offered("media", "photos", "rss", pages=("today", "household"))
        self.assertEqual(self.names(), ["Today", "Household"])
        self.assertEqual(self.kinds(), ["weather", "calendar", "rss", "ask", "apps"])

    def test_widgets_are_grouped_by_the_computer_their_app_runs_on(self) -> None:
        self.computers = (["home", "pc"], {"films": "pc"})
        self.assertEqual(self.kinds("preset-media"), ["computer", "clock", "weather"])
        self.offered = _offered("media", "films", "clock") + _offered("media", "music", "rss")
        media = home_board.load("u", is_admin=False, tab="preset-media").widgets
        self.assertEqual([w["kind"] for w in media], ["computer", "rss", "computer", "clock"])
        self.assertEqual([w["settings"]["machine"] for w in media if w["kind"] == "computer"], ["home", "pc"])
        # Mu3Lab's own widgets go with the app they work through, such as the calendar's.
        calendar = home_board._app_behind("calendar")
        self.computers = (["home", "pc"], {calendar: "pc"})
        self.assertEqual(self.kinds(), ["computer", "weather", "ask", "apps", "computer", "calendar"])
        # Nothing on this page runs on the other computer, so there is nothing to tell apart.
        self.computers = (["home", "pc"], {})
        self.assertEqual(self.kinds("preset-media"), ["clock", "rss"])

    def test_automations_are_on_today_once_one_is_switched_on(self) -> None:
        self.assertNotIn("automations", self.kinds())
        PUT("automations", "u", {"on": {"bills": {"on": True}}}, self.paths)
        self.assertIn("automations", self.kinds())

    def test_a_ready_made_board_fills_itself_until_changed(self) -> None:
        home_board.show("u", "preset-media")
        self.offered += _offered("media", "music", "bookmarks")
        self.assertIn("bookmarks", self.kinds("preset-media"))
        home_board.save("u", [{"id": "a", "kind": "clock"}], is_admin=False, tab="preset-media")
        self.offered += _offered("media", "books", "movers")
        changed = home_board.load("u", is_admin=False, tab="preset-media")
        self.assertEqual([w["kind"] for w in changed.widgets], ["clock"])
        self.assertTrue(changed.customized)
        # It was arranged from today's layout, so there is no newer one to offer.
        self.assertFalse(changed.new_layout)
        home_board.reset("u", "preset-media")
        self.assertIn("movers", self.kinds("preset-media"))

    def test_boards_from_before_are_kept_when_changed_and_go_when_not(self) -> None:
        PUT(
            "home_board",
            "u",
            {
                "tabs": [
                    {"id": "home", "name": "Home", "columns": 12, "widgets": [{"id": "a", "kind": "clock"}]},
                    {"id": "preset-money", "name": "Money", "preset": "money", "auto": True},
                    {"id": "preset-focus", "name": "Focus", "preset": "focus", "widgets": [{"id": "b", "kind": "rss"}]},
                    {"id": "preset-system", "name": "System", "preset": "system", "auto": True},
                ]
            },
            self.paths,
        )
        self.offered += _offered("system", "keys", "clock")
        board = home_board.load("u", is_admin=True)
        self.assertEqual([tab["name"] for tab in board.tabs], ["Home", "Focus", "Computers", "Household", "Media"])
        self.assertEqual([tab["preset"] for tab in board.tabs][:3], ["", "", "system"])
        self.assertTrue(board.new_layout)
        self.assertFalse(home_board.load("u", is_admin=True, tab="preset-focus").new_layout)

    def test_the_new_layout_is_offered_once(self) -> None:
        old = {"tabs": [{"id": "home", "name": "Home", "columns": 12, "widgets": [{"id": "a", "kind": "clock"}]}]}
        PUT("home_board", "u", old, self.paths)
        home_board.answer_layout("u", "home", use=False, is_admin=False)
        self.assertEqual((self.kinds(), home_board.load("u", is_admin=False).new_layout), (["clock"], False))
        PUT("home_board", "u", old, self.paths)
        home_board.answer_layout("u", "home", use=True, is_admin=False)
        self.assertEqual(self.names()[0], "Today")
        self.assertEqual(self.kinds(), ["weather", "calendar", "ask", "apps"])
        # Undo puts their own board back, and it is not offered again.
        home_board.save("u", [{"id": "a", "kind": "clock"}], is_admin=False, tab="home")
        self.assertEqual((self.kinds(), home_board.load("u", is_admin=False).new_layout), (["clock"], False))

    def test_a_removed_ready_made_board_stays_away_until_added_back(self) -> None:
        tabs, addable = home_board.save_tabs(
            "u", [{"id": "home", "name": "Today"}, {"id": "preset-household", "name": "Bills"}]
        )
        self.assertEqual([tab["name"] for tab in tabs], ["Today", "Bills"])
        self.assertEqual([item["id"] for item in addable], ["media"])
        self.assertEqual(self.names(), ["Today", "Bills"])
        tabs, addable = home_board.save_tabs(
            "u", [{"id": "home", "name": "Today"}, {"id": "", "name": "Media", "preset": "media"}]
        )
        self.assertEqual([tab["preset"] for tab in tabs], ["", "media"])
        self.assertEqual([item["id"] for item in addable], ["household"])

    def test_the_computers_board_is_for_administrators(self) -> None:
        self.offered += _offered("system", "keys", "clock")
        self.assertNotIn("Computers", self.names())
        self.assertIn("Computers", self.names(is_admin=True))
        self.computers = (["home", "pc"], {})
        self.assertEqual(
            self.kinds("preset-system", is_admin=True),
            ["computer", "resources", "app-switches", "clock", "computer", "resources"],
        )

    def test_someone_who_kept_only_an_admin_board_still_has_a_board(self) -> None:
        self.offered += _offered("system", "keys", "clock")
        home_board.save_tabs("u", [{"id": "preset-system", "name": "Computers"}], is_admin=True)
        self.assertEqual(self.names(is_admin=False)[0], "Today")

    def test_today_can_be_added_beside_another_first_board(self) -> None:
        def addable() -> list[str]:
            return [item["id"] for item in home_board.load("u", is_admin=False).addable]

        self.assertEqual(addable(), [])
        home_board.save("u", [{"id": "a", "kind": "clock"}], is_admin=False, tab="home")
        self.assertEqual(addable(), ["today"])
        home_board.save_tabs("u", [{"id": "home", "name": "Mine"}, {"id": "", "name": "Today", "preset": "today"}])
        self.assertEqual(self.names()[:2], ["Mine", "Today"])
        self.assertEqual(self.kinds("preset-today"), ["weather", "calendar", "ask", "apps"])
        self.assertNotIn("today", addable())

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
