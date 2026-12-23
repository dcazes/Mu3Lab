"""Each person's Home board is checked before it is saved, so what is read back can always be drawn."""

from __future__ import annotations

import ipaddress
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl.home import camera, thermostat
from ctl.home.home_board import BoardError, _upgrade, arranged, clean, look_of, placement_of
from ctl.host.runtime import RuntimePaths
from ctl.store.secrets import SecretStore


class BoardTests(unittest.TestCase):
    def test_a_ready_made_page_has_full_even_rows_under_each_computers_heading(self):
        def widgets(count: int) -> list[dict]:
            return [{"id": f"c{index}", "kind": "calendar"} for index in range(count)]

        def shape(sections) -> list[tuple]:
            return [(w["kind"], w["x"], w["y"], w["w"], w["h"]) for w in arranged(sections, is_admin=False)]

        self.assertEqual(shape([("", widgets(1))]), [("calendar", 0, 0, 6, 4)])
        self.assertEqual(
            [spot[1:4] for spot in shape([("", widgets(4))])], [(0, 0, 3), (3, 0, 3), (6, 0, 3), (9, 0, 3)]
        )
        self.assertEqual([spot[3] for spot in shape([("", widgets(5))])], [4, 4, 4, 6, 6])
        self.assertEqual([spot[2] for spot in shape([("", widgets(7))])], [0, 0, 0, 0, 4, 4, 4])
        both = arranged([("pc", widgets(1)), ("mini", []), ("nas", [{"id": "n", "kind": "rss"}])], is_admin=False)
        # A computer with nothing on the page has no heading.
        self.assertEqual(
            [(w["kind"], w["y"]) for w in both], [("computer", 0), ("calendar", 1), ("computer", 5), ("rss", 6)]
        )
        self.assertEqual(
            [w["settings"] for w in both if w["kind"] == "computer"], [{"machine": "pc"}, {"machine": "nas"}]
        )

    def test_a_phone_keeps_its_own_order_and_widths(self):
        first, second = clean(
            [
                {"id": "a", "kind": "weather", "phone_order": 3, "phone_half": True},
                {"id": "b", "kind": "weather", "phone_order": "first", "phone_half": "yes"},
            ],
            is_admin=False,
        )
        self.assertEqual((first["phone_order"], first["phone_half"]), (3, True))
        self.assertEqual((second["phone_order"], second["phone_half"]), (None, None))

    def test_unknown_kinds_go_and_sizes_stay_within_each_kinds_limits(self):
        board = clean(
            [
                {"id": "a", "kind": "camera-of-the-future", "w": 2, "h": 2},
                {"id": "b", "kind": "ask", "w": 9, "h": 1},
                {"id": "c", "kind": "weather", "w": "wide", "h": None},
            ],
            is_admin=False,
        )
        # Ask is at least 2 rows tall; a size that is not a number becomes the kind's starting size.
        self.assertEqual([(w["kind"], w["w"], w["h"]) for w in board], [("ask", 9, 2), ("weather", 4, 4)])

    def test_widgets_never_overlap_and_unplaced_ones_take_the_first_free_space(self):
        board = clean(
            [
                {"id": "a", "kind": "weather", "x": 0, "y": 0, "w": 6, "h": 2},
                {"id": "b", "kind": "weather", "x": 3, "y": 1, "w": 6, "h": 2},
                {"id": "c", "kind": "weather", "w": 6, "h": 2},
                {"id": "d", "kind": "weather", "x": 20, "y": 0, "w": 6, "h": 2},
            ],
            is_admin=False,
        )
        spots = {w["id"]: (w["x"], w["y"]) for w in board}
        # b overlapped a and c had no place: both go to the first free space, in order; d is pulled onto the board.
        self.assertEqual(spots, {"a": (0, 0), "d": (6, 0), "b": (0, 2), "c": (6, 2)})

    def test_a_board_from_before_positions_keeps_its_arrangement(self):
        legacy = [{"id": "w", "kind": "weather", "w": 2, "h": 1}, {"id": "a", "kind": "ask", "w": 2, "h": 2}]
        board = clean(_upgrade(legacy), is_admin=False)
        self.assertEqual([(w["x"], w["y"], w["w"], w["h"]) for w in board], [(0, 0, 6, 2), (6, 0, 6, 4)])

    def test_a_group_holds_widgets_on_its_own_grid_and_is_a_title_row_taller(self):
        board = clean(
            [
                {
                    "id": "g",
                    "kind": "group",
                    "x": 0,
                    "y": 0,
                    "w": 6,
                    "h": 2,
                    "settings": {"title": "  Media   shelf  "},
                    "children": [
                        {"id": "a", "kind": "weather", "x": 0, "y": 0, "w": 3, "h": 2},
                        # Too wide for its spot in the group, and overlapping a: moved below it.
                        {"id": "a", "kind": "weather", "x": 4, "y": 0, "w": 4, "h": 2},
                        {"id": "inner", "kind": "group", "x": 0, "y": 4, "w": 2, "h": 2},
                    ],
                },
                {"id": "b", "kind": "weather", "x": 0, "y": 0, "w": 6, "h": 2},
            ],
            is_admin=False,
        )
        group = board[0]
        self.assertEqual(group["settings"], {"title": "Media shelf", "colour": "", "collapsed": False})
        # Groups do not nest; ids stay unique across the whole board.
        children = group["children"]
        self.assertEqual([c["kind"] for c in children], ["weather", "weather"])
        self.assertEqual(len({group["id"], board[1]["id"], *(c["id"] for c in children)}), 4)
        self.assertEqual([(c["x"], c["y"], c["w"]) for c in children], [(0, 0, 3), (0, 2, 4)])
        # Its widgets reach row 4, plus the title row; the next widget goes below it.
        self.assertEqual(group["h"], 5)
        self.assertEqual((board[1]["x"], board[1]["y"]), (6, 0))

    def test_placement_and_hide_on_phone_have_safe_defaults(self):
        self.assertEqual(placement_of("gravity"), "gravity")
        self.assertEqual(placement_of("sideways"), "free")
        board = clean([{"id": "a", "kind": "ask", "hide_on_phone": "yes"}], is_admin=False)
        self.assertFalse(board[0]["hide_on_phone"])

    def test_settings_keep_only_what_each_kind_understands(self):
        board = clean(
            [
                {
                    "id": "s",
                    "kind": "stocks",
                    "settings": {"symbols": ["aapl", "AAPL", "rm -rf /", "vfv.to"], "colour": "red"},
                },
                {
                    "id": "w",
                    "kind": "weather",
                    "settings": {"units": "kelvin", "place": {"latitude": 99, "longitude": 0}},
                },
                {
                    "id": "p",
                    "kind": "weather",
                    "settings": {
                        "units": "fahrenheit",
                        "place": {"name": "Toronto", "latitude": 43.7, "longitude": -79.4},
                    },
                },
                {"id": "c", "kind": "calendar", "settings": {"days": 365, "view": "year"}},
            ],
            is_admin=False,
        )
        self.assertEqual(board[0]["settings"], {"symbols": ["AAPL", "VFV.TO"], "range": "1d"})
        # An impossible place is dropped, and unknown units fall back to Celsius.
        self.assertEqual(board[1]["settings"], {"units": "celsius", "days": 7})
        self.assertEqual(board[2]["settings"]["place"], {"name": "Toronto", "latitude": 43.7, "longitude": -79.4})
        self.assertEqual(board[3]["settings"], {"view": "upcoming", "week_start": "sunday"})

    def test_ids_are_made_unique_and_safe(self):
        board = clean(
            [{"id": "same", "kind": "stocks"}, {"id": "same", "kind": "stocks"}, {"id": "<script>", "kind": "ask"}],
            is_admin=False,
        )
        ids = [widget["id"] for widget in board]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[0], "same")
        self.assertTrue(ids[2].startswith("ask-"))

    def test_a_board_that_is_not_a_list_is_refused(self):
        with self.assertRaises(BoardError):
            clean({"widgets": []}, is_admin=False)

    def test_a_board_holds_any_number_of_widgets(self):
        board = clean([{"kind": "ask"}] * 60, is_admin=False)
        self.assertEqual(len(board), 60)
        self.assertEqual(len({(w["x"], w["y"]) for w in board}), 60)

    def test_the_camera_widget_is_for_administrators_only(self):
        widgets = [{"id": "c", "kind": "camera"}, {"id": "t", "kind": "thermostat"}]
        self.assertEqual([w["kind"] for w in clean(widgets, is_admin=False)], ["thermostat"])
        self.assertEqual([w["kind"] for w in clean(widgets, is_admin=True)], ["camera", "thermostat"])


class LookTests(unittest.TestCase):
    def test_a_board_saved_with_the_photo_apps_name_keeps_its_album_photo(self):
        # Before the album background had its own name it was called after Immich, the app with a slideshow.
        self.assertEqual(look_of({"background": "immich", "album": "a1b2"})["background"], "album")

    def test_other_unknown_backgrounds_fall_back_to_the_theme(self):
        self.assertEqual(look_of({"background": "nextcloud"})["background"], "theme")
        self.assertEqual(look_of({"background": "album"})["background"], "album")


class CameraSettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = SecretStore(RuntimePaths(Path(folder.name)))
        (Path(folder.name) / "state").mkdir()

    def test_the_password_is_kept_but_never_shown_and_a_blank_one_keeps_it(self):
        shown = camera.save({"host": "192.168.1.40", "username": "viewer", "password": "p@ss/word"}, self.store)
        self.assertTrue(shown["has_password"])
        self.assertNotIn("password", shown)
        camera.save({"host": "192.168.1.41", "username": "viewer", "password": ""}, self.store)
        self.assertEqual(camera.saved(self.store)["password"], "p@ss/word")
        # Characters that mean something in an address are escaped in the stream address.
        source = camera._source(camera.saved(self.store), "sd_path")
        self.assertEqual(source, "rtsp://viewer:p%40ss%2Fword@192.168.1.41:554/h264Preview_01_sub")

    def test_an_address_or_path_that_could_reach_elsewhere_is_refused(self):
        for values in (
            {"host": "cam.local/../x"},
            {"host": "192.168.1.40", "sd_path": "a b"},
            {"host": "192.168.1.40", "port": "rtsp"},
            {"host": ""},
        ):
            with self.subTest(values=values), self.assertRaises(camera.CameraError):
                camera.save(values, self.store)


class CameraSweepTests(unittest.TestCase):
    """The network is asked a few addresses at a time, and the search stops once the camera answers."""

    def test_the_sweep_goes_in_small_batches_and_stops_at_the_camera(self):
        sent: list[str] = []
        table: dict[str, str] = {}

        class Probe:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def setblocking(self, _flag):
                pass

            def sendto(self, _data, address):
                sent.append(address[0])
                if address[0] == "10.0.0.40":
                    table["10.0.0.40"] = "aa:bb:cc:dd:ee:ff"

        with (
            patch("ctl.home.camera.socket.socket", return_value=Probe()),
            patch("ctl.home.camera._neighbours", side_effect=lambda: dict(table)),
            patch("ctl.home.camera.time.sleep") as sleep,
        ):
            found = camera._sweep(ipaddress.IPv4Network("10.0.0.0/24"), want="aa:bb:cc:dd:ee:ff")
        self.assertEqual(found, {"10.0.0.40": "aa:bb:cc:dd:ee:ff"})
        self.assertEqual(len(sent), 3 * camera.SWEEP_BATCH)  # stopped after the batch holding .40
        self.assertEqual(sleep.call_count, 3)


class ThermostatCodeTests(unittest.TestCase):
    def test_a_homekit_code_is_eight_digits_in_any_spacing(self):
        self.assertEqual(thermostat._code("12345678"), "123-45-678")
        self.assertEqual(thermostat._code("123 45 678"), "123-45-678")
        with self.assertRaises(thermostat.ThermostatError):
            thermostat._code("1234-567")

    def test_nothing_paired_reads_as_not_paired(self):
        with tempfile.TemporaryDirectory() as folder:
            store = SecretStore(RuntimePaths(Path(folder)))
            self.assertIsNone(thermostat.paired(store))


if __name__ == "__main__":
    unittest.main()
